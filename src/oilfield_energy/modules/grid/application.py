"""Resolve the declared network mode and evaluate solver readiness."""

from collections.abc import Mapping
from math import isclose
from types import MappingProxyType

from .contracts import (
    NetworkBranchKind,
    NetworkModelError,
    NetworkModelV2,
    NetworkPhaseModel,
    NetworkReadiness,
    NetworkSwitch,
    ResolvedBranch,
    ResolvedNetwork,
    SeriesBranch,
)


def assess_network_model(
    model: NetworkModelV2,
    operating_mode_id: str | None = None,
    *,
    contingency_id: str | None = None,
    require_field_approval: bool = False,
) -> NetworkReadiness:
    """解析运行方式，并评估当前平衡正序径向求解器能否安全使用。"""
    blockers: list[str] = []
    warnings: list[str] = []

    bus_ids = [item.bus_id for item in model.buses]
    branch_ids = [item.branch_id for item in model.branches]
    switch_ids = [item.switch_id for item in model.switches]
    shunt_ids = [item.shunt_id for item in model.shunts]
    mode_ids = [item.mode_id for item in model.operating_modes]
    contingency_ids = [item.contingency_id for item in model.contingencies]
    for values, label in (
        (bus_ids, "BUS"),
        (branch_ids, "BRANCH"),
        (switch_ids, "SWITCH"),
        (shunt_ids, "SHUNT"),
        (mode_ids, "OPERATING_MODE"),
        (contingency_ids, "CONTINGENCY"),
    ):
        if len(values) != len(set(values)):
            blockers.append(f"DUPLICATE_{label}_ID")

    bus_set = set(bus_ids)
    branch_by_id = {item.branch_id: item for item in model.branches}
    switch_by_id = {item.switch_id: item for item in model.switches}
    shunt_by_id = {item.shunt_id: item for item in model.shunts}
    if model.pcc_bus_id not in bus_set:
        blockers.append("PCC_BUS_NOT_FOUND")
    if model.default_operating_mode_id not in set(mode_ids):
        blockers.append("DEFAULT_OPERATING_MODE_NOT_FOUND")
    for branch in model.branches:
        if branch.from_bus_id not in bus_set or branch.to_bus_id not in bus_set:
            blockers.append(f"BRANCH_ENDPOINT_NOT_FOUND:{branch.branch_id}")
    for switch in model.switches:
        if switch.controlled_branch_id not in branch_by_id:
            blockers.append(f"SWITCH_BRANCH_NOT_FOUND:{switch.switch_id}")
    for shunt in model.shunts:
        if shunt.bus_id not in bus_set:
            blockers.append(f"SHUNT_BUS_NOT_FOUND:{shunt.shunt_id}")

    selected_mode_id = operating_mode_id or model.default_operating_mode_id
    mode = next(
        (item for item in model.operating_modes if item.mode_id == selected_mode_id),
        None,
    )
    if mode is None:
        blockers.append(f"OPERATING_MODE_NOT_FOUND:{selected_mode_id}")

    contingency = None
    if contingency_id is not None:
        contingency = next(
            (item for item in model.contingencies if item.contingency_id == contingency_id),
            None,
        )
        if contingency is None:
            blockers.append(f"CONTINGENCY_NOT_FOUND:{contingency_id}")
        elif not contingency.enabled:
            blockers.append(f"CONTINGENCY_DISABLED:{contingency_id}")
        else:
            for branch_id in contingency.outaged_branch_ids:
                if branch_id not in branch_by_id:
                    blockers.append(f"CONTINGENCY_BRANCH_NOT_FOUND:{branch_id}")

    if mode is not None:
        for item in mode.switch_states:
            if item.switch_id not in switch_by_id:
                blockers.append(f"MODE_SWITCH_NOT_FOUND:{item.switch_id}")
        for item in mode.branch_states:
            if item.branch_id not in branch_by_id:
                blockers.append(f"MODE_BRANCH_NOT_FOUND:{item.branch_id}")
        for item in mode.transformer_taps:
            branch = branch_by_id.get(item.branch_id)
            if branch is None:
                blockers.append(f"MODE_TAP_BRANCH_NOT_FOUND:{item.branch_id}")
            elif branch.kind is not NetworkBranchKind.TRANSFORMER:
                blockers.append(f"MODE_TAP_ON_NON_TRANSFORMER:{item.branch_id}")
            elif branch.tap_changer is None:
                blockers.append(f"MODE_TAP_CHANGER_NOT_FOUND:{item.branch_id}")
            else:
                try:
                    branch.tap_ratio(item.position)
                except NetworkModelError:
                    blockers.append(f"MODE_TAP_OUT_OF_RANGE:{item.branch_id}")
        for item in mode.shunt_operating_points:
            shunt = shunt_by_id.get(item.shunt_id)
            if shunt is None:
                blockers.append(f"MODE_SHUNT_NOT_FOUND:{item.shunt_id}")
            else:
                try:
                    shunt.reactive_power_mvar(item.steps)
                except NetworkModelError:
                    blockers.append(f"MODE_SHUNT_STEP_OUT_OF_RANGE:{item.shunt_id}")

    structurally_valid = not blockers
    if not structurally_valid or mode is None:
        return NetworkReadiness(
            structurally_valid=False,
            radial_connected=False,
            current_solver_compatible=False,
            field_approved=False,
            blockers=tuple(dict.fromkeys(blockers)),
            warnings=tuple(warnings),
        )

    switch_overrides = {item.switch_id: item.closed for item in mode.switch_states}
    branch_overrides = {item.branch_id: item.in_service for item in mode.branch_states}
    tap_overrides = {item.branch_id: item.position for item in mode.transformer_taps}
    shunt_overrides = {item.shunt_id: item for item in mode.shunt_operating_points}
    outaged: set[str] = set(contingency.outaged_branch_ids) if contingency is not None else set()
    switches_by_branch: dict[str, list[NetworkSwitch]] = {}
    for switch in model.switches:
        switches_by_branch.setdefault(switch.controlled_branch_id, []).append(switch)

    active: list[SeriesBranch] = []
    for branch in model.branches:
        enabled = branch_overrides.get(branch.branch_id, branch.normally_in_service)
        for switch in switches_by_branch.get(branch.branch_id, []):
            enabled = enabled and switch_overrides.get(switch.switch_id, switch.normally_closed)
        if branch.branch_id in outaged:
            enabled = False
        if enabled:
            active.append(branch)

    adjacency: dict[str, list[tuple[str, SeriesBranch]]] = {bus_id: [] for bus_id in bus_ids}
    for branch in active:
        adjacency[branch.from_bus_id].append((branch.to_bus_id, branch))
        adjacency[branch.to_bus_id].append((branch.from_bus_id, branch))

    visited: set[str] = set()
    oriented: list[ResolvedBranch] = []
    if model.pcc_bus_id in adjacency:
        visited.add(model.pcc_bus_id)
        queue = [model.pcc_bus_id]
        while queue:
            parent = queue.pop(0)
            for child, branch in adjacency[parent]:
                if child in visited:
                    continue
                visited.add(child)
                queue.append(child)
                position = tap_overrides.get(branch.branch_id)
                declared_ratio = branch.tap_ratio(position)
                declared_forward = parent == branch.from_bus_id
                oriented.append(
                    ResolvedBranch(
                        branch_id=branch.branch_id,
                        parent=parent,
                        child=child,
                        kind=branch.kind,
                        # 台账阻抗位于理想变压器的 to 侧。反向供电时，
                        # a'=1/a 且 z'=a²z，才保持同一个两端口导纳矩阵。
                        r_pu=branch.r_pu * (1.0 if declared_forward else declared_ratio**2),
                        x_pu=branch.x_pu * (1.0 if declared_forward else declared_ratio**2),
                        s_max_mva=branch.s_max_mva,
                        tap_ratio=(declared_ratio if declared_forward else 1.0 / declared_ratio),
                        phase_shift_degrees=(
                            branch.phase_shift_degrees
                            if declared_forward
                            else -branch.phase_shift_degrees
                        ),
                    )
                )

    radial_connected = True
    if visited != bus_set:
        blockers.append("TOPOLOGY_ISLANDED")
        radial_connected = False
    if len(active) != max(0, len(bus_ids) - 1):
        blockers.append("TOPOLOGY_NOT_RADIAL")
        radial_connected = False

    shunt_q_by_bus = {bus_id: 0.0 for bus_id in bus_ids}
    for shunt in model.shunts:
        setting = shunt_overrides.get(shunt.shunt_id)
        in_service = shunt.normally_in_service if setting is None else setting.in_service
        steps = shunt.default_steps if setting is None else setting.steps
        if in_service:
            shunt_q_by_bus[shunt.bus_id] += shunt.reactive_power_mvar(steps)

    current_solver_compatible = radial_connected
    if model.phase_model is not NetworkPhaseModel.BALANCED_POSITIVE_SEQUENCE:
        blockers.append("THREE_PHASE_MODEL_NOT_IMPLEMENTED")
        current_solver_compatible = False
    if any(not isclose(item.phase_shift_degrees, 0.0, abs_tol=1e-12) for item in oriented):
        blockers.append("PHASE_SHIFT_NOT_IMPLEMENTED")
        current_solver_compatible = False
    field_approved = (
        model.provenance.approved_for_field_use
        and not model.provenance.synthetic
        and all(bus.nominal_voltage_kv is not None for bus in model.buses)
        and all(bool(branch.provenance.strip()) for branch in model.branches)
    )
    if require_field_approval:
        if model.provenance.synthetic:
            blockers.append("SYNTHETIC_NETWORK_NOT_ALLOWED_FOR_FIELD_CASE")
        if not model.provenance.approved_for_field_use:
            blockers.append("NETWORK_DATASET_NOT_APPROVED")
        if any(bus.nominal_voltage_kv is None for bus in model.buses):
            blockers.append("BUS_NOMINAL_VOLTAGE_MISSING")
        if any(not branch.provenance.strip() for branch in model.branches):
            blockers.append("BRANCH_PROVENANCE_MISSING")

    resolved = None
    if radial_connected:
        resolved = ResolvedNetwork(
            network_id=model.network_id,
            base_mva=model.base_mva,
            pcc_bus_id=model.pcc_bus_id,
            operating_mode_id=selected_mode_id,
            contingency_id=contingency_id,
            phase_model=model.phase_model,
            buses=model.buses,
            branches=tuple(oriented),
            shunt_q_nominal_mvar_by_bus=shunt_q_by_bus,
        )
    return NetworkReadiness(
        structurally_valid=structurally_valid,
        radial_connected=radial_connected,
        current_solver_compatible=current_solver_compatible,
        field_approved=field_approved,
        blockers=tuple(dict.fromkeys(blockers)),
        warnings=tuple(warnings),
        resolved_network=resolved,
        active_branch_ids=tuple(branch.branch_id for branch in active),
        reachable_bus_ids=tuple(bus for bus in bus_ids if bus in visited),
        disconnected_bus_ids=tuple(bus for bus in bus_ids if bus not in visited),
    )


def assess_n_minus_one(
    model: NetworkModelV2,
    operating_mode_id: str | None = None,
) -> Mapping[str, NetworkReadiness]:
    """逐一解析已登记的单支路故障；不把孤岛场景伪装成可行。"""
    result = {
        item.contingency_id: assess_network_model(
            model,
            operating_mode_id,
            contingency_id=item.contingency_id,
            require_field_approval=False,
        )
        for item in model.contingencies
        if item.enabled and item.order == 1
    }
    return MappingProxyType(result)

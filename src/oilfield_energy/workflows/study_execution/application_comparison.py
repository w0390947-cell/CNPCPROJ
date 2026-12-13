"""Compare two AC operating points with the same network and all other controls held."""

from collections.abc import Sequence
from dataclasses import asdict, replace
from math import hypot, isfinite
from typing import cast

from ...modules.grid.api import assess_network_model
from ...modules.grid.contracts import NetworkModelV2
from ...modules.power_flow.api import evaluate_operating_point
from ...modules.power_flow.contracts import (
    BranchFlowResult,
    BusFlowResult,
    NetworkOperatingPoint,
    PointFlowResult,
    ScenarioStatus,
)
from .contracts_comparison import (
    ComparisonRequest,
    DevicePerturbation,
    FixedStateSnapshot,
    require_finite_number,
)


def build_operating_point(
    snapshot: FixedStateSnapshot, model: NetworkModelV2
) -> NetworkOperatingPoint:
    """Every bus requires a gross load row, including explicit zero-load buses."""
    bus_ids = {b.bus_id for b in model.buses}
    if {load.bus_id for load in snapshot.loads} != bus_ids:
        raise ValueError("LOAD_BUS_MAPPING_MISMATCH: provide one gross load row per network bus")
    p = {load.bus_id: load.p_mw for load in snapshot.loads}
    q = {load.bus_id: load.q_mvar for load in snapshot.loads}
    for device in snapshot.devices:
        if device.bus_id not in bus_ids:
            raise ValueError(f"DEVICE_BUS_UNKNOWN:{device.resource_id}:{device.bus_id}")
        p[device.bus_id] -= device.p_mw
        q[device.bus_id] -= device.q_mvar
    for bus_id in bus_ids:
        require_finite_number(p[bus_id], f"net P at {bus_id}")
        require_finite_number(q[bus_id], f"net Q at {bus_id}")
    return NetworkOperatingPoint(
        snapshot.snapshot_id, snapshot.source, p, q, snapshot.quality_valid, snapshot.coherent
    )


def perturb_snapshot(
    snapshot: FixedStateSnapshot, change: DevicePerturbation
) -> FixedStateSnapshot:
    matches = [d for d in snapshot.devices if d.resource_id == change.resource_id]
    if len(matches) != 1:
        raise ValueError(f"DEVICE_NOT_FOUND:{change.resource_id}")
    target = matches[0]
    if not target.in_service:
        raise ValueError(f"DEVICE_OUT_OF_SERVICE:{change.resource_id}")
    changed = replace(target, **{change.quantity: getattr(target, change.quantity) + change.delta})
    return replace(
        snapshot,
        snapshot_id=snapshot.snapshot_id + ":perturbed",
        source=f"counterfactual perturbation of {snapshot.snapshot_id}; baseline source: {snapshot.source}",
        devices=tuple(
            changed if d.resource_id == target.resource_id else d for d in snapshot.devices
        ),
    )


def device_capability_violations(
    snapshot: FixedStateSnapshot,
    tolerance: float,
) -> list[dict[str, str | float]]:
    """Report limits at the snapshot's own P; never clip its P/Q injections.

    The resources contract owns the curve intersection. Static limits can only
    tighten it. Missing declarations are handled by the caller's evidence gate.
    """
    if not isfinite(tolerance) or tolerance < 0:
        raise ValueError("device capability tolerance must be finite and nonnegative")
    rows: list[dict[str, str | float]] = []
    for d in snapshot.devices:
        wind = d.wind_reactive_capability
        minimum_p = d.p_min_mw
        apparent = d.s_max_mva
        if wind is not None:
            minimum_p = max(0.0, minimum_p) if minimum_p is not None else 0.0
            apparent = min(apparent, wind.s_max_mva) if apparent is not None else wind.s_max_mva
        for name, actual, bound, lower in (
            ("P_MIN", d.p_mw, minimum_p, True),
            ("P_MAX", d.p_mw, d.p_max_mw, False),
            ("Q_MIN", d.q_mvar, d.q_min_mvar, True),
            ("Q_MAX", d.q_mvar, d.q_max_mvar, False),
            ("S_MAX", hypot(d.p_mw, d.q_mvar), apparent, False),
        ):
            if bound is not None and (
                actual < bound - tolerance if lower else actual > bound + tolerance
            ):
                rows.append(dict(resource_id=d.resource_id, code=name, actual=actual, limit=bound))
        if wind is not None:
            # Negative P is already an explicit P_MIN violation above. Only the
            # argument to the nonnegative wind curve is bounded, not the state.
            limit = wind.limit_at(max(0.0, d.p_mw))
            if abs(d.q_mvar) > limit + tolerance:
                rows.append(
                    dict(
                        resource_id=d.resource_id,
                        code="WIND_Q_CAPABILITY",
                        actual=abs(d.q_mvar),
                        limit=limit,
                    )
                )
    return rows


def _difference_rows(
    before: Sequence[BusFlowResult | BranchFlowResult],
    after: Sequence[BusFlowResult | BranchFlowResult],
    identity: str,
    quantities: tuple[str, ...],
) -> list[dict[str, str | float | None]]:
    lookup = {cast(str, getattr(item, identity)): item for item in after}
    rows: list[dict[str, str | float | None]] = []
    for item in before:
        item_id = cast(str, getattr(item, identity))
        other = lookup[item_id]
        row: dict[str, str | float | None] = {identity: item_id}
        if isinstance(item, BranchFlowResult):
            row.update(
                parent_bus_id=item.parent_bus_id, child_bus_id=item.child_bus_id, kind=item.kind
            )
        for key in quantities:
            first = cast(float | None, getattr(item, key))
            second = cast(float | None, getattr(other, key))
            row.update(
                {
                    f"before_{key}": first,
                    f"after_{key}": second,
                    f"delta_{key}": second - first
                    if first is not None and second is not None
                    else None,
                }
            )
        rows.append(row)
    return rows


def compare_fixed_states(request: ComparisonRequest) -> dict[str, object]:
    """Return evidence even for violations; differences only exist for two converged solves."""
    snapshot, model = request.snapshot, request.network
    report: dict[str, object] = dict(
        scope="single_device_fixed_state_ac_comparison",
        field_acceptance_certified=False,
        input_schema_version=request.schema_version,
        device_capability_version="device-capability-v2",
        network_id=model.network_id,
        dataset_version=model.provenance.dataset_version,
        network_source=model.provenance.source,
        synthetic=model.provenance.synthetic,
        operating_mode_id=request.operating_mode_id,
        baseline_snapshot_id=snapshot.snapshot_id,
        snapshot_at=snapshot.at,
        snapshot_source=snapshot.source,
        perturbation=asdict(request.perturbation),
        redispatch_performed=False,
        status="invalid_input",
        reasons=[],
        changed_snapshot=None,
        after_state_kind="counterfactual",
        operating_points=[],
        before=None,
        after=None,
        differences=None,
        device_violations={},
        held_quantity="q_mvar" if request.perturbation.quantity == "p_mw" else "p_mw",
        load_basis=snapshot.load_basis,
        slack_voltage_pu=snapshot.slack_voltage_pu,
        capability_bounds_complete=all(d.capability_complete for d in snapshot.devices),
    )
    readiness = assess_network_model(
        model, request.operating_mode_id, require_field_approval=request.require_field_approval
    )
    report["network_readiness"] = dict(
        blockers=list(readiness.blockers),
        warnings=list(readiness.warnings),
        disconnected_bus_ids=list(readiness.disconnected_bus_ids),
    )
    if not readiness.structurally_valid:
        report["reasons"] = list(readiness.blockers)
        return report
    if readiness.disconnected_bus_ids:
        report.update(status="islanded", reasons=list(readiness.blockers))
        return report
    if not readiness.ready_for_current_solver:
        report.update(status="unsupported", reasons=list(readiness.blockers))
        return report
    if request.require_field_approval and not readiness.ready_for_field_case:
        report["reasons"] = list(readiness.blockers)
        return report
    missing_kv = [b.bus_id for b in model.buses if b.nominal_voltage_kv is None]
    if missing_kv:
        report["reasons"] = ["MISSING_NOMINAL_VOLTAGE:" + b for b in missing_kv]
        return report
    try:
        before_point = build_operating_point(snapshot, model)
        changed = perturb_snapshot(snapshot, request.perturbation)
        after_point = build_operating_point(changed, model)
    except ValueError as exc:
        report["reasons"] = [str(exc)]
        return report
    report["changed_snapshot"] = asdict(changed)
    report["operating_points"] = [
        dict(
            point_id=p.point_id,
            source=p.source,
            quality_valid=p.quality_valid,
            coherent=p.coherent,
            p_demand_mw_by_bus=dict(p.p_demand_mw_by_bus),
            q_demand_mvar_by_bus=dict(p.q_demand_mvar_by_bus),
        )
        for p in (before_point, after_point)
    ]
    network = readiness.require_current_solver_ready()
    before, after = (
        evaluate_operating_point(
            network, p, request.limits, slack_voltage_pu=snapshot.slack_voltage_pu
        )
        for p in (before_point, after_point)
    )
    report.update(before=asdict(before), after=asdict(after))
    violations = {
        "before": device_capability_violations(snapshot, request.limits.comparison_tolerance),
        "after": device_capability_violations(changed, request.limits.comparison_tolerance),
    }
    report["device_violations"] = violations
    for failure in (ScenarioStatus.INVALID_INPUT, ScenarioStatus.NOT_CONVERGED):
        if before.status is failure or after.status is failure:
            report.update(status=failure.value, reasons=list(before.reasons + after.reasons))
            return report
    violated = (
        before.status is ScenarioStatus.VIOLATION
        or after.status is ScenarioStatus.VIOLATION
        or any(violations.values())
    )
    report["status"] = "violation" if violated else "secure"
    report["differences"] = dict(
        buses=_difference_rows(
            before.buses, after.buses, "bus_id", ("voltage_pu", "voltage_kv", "fixed_shunt_q_mvar")
        ),
        branches=_difference_rows(
            before.branches,
            after.branches,
            "branch_id",
            (
                "sending_p_mw",
                "sending_q_mvar",
                "receiving_p_mw",
                "receiving_q_mvar",
                "sending_current_a",
                "receiving_current_a",
                "loading_pu",
                "active_loss_mw",
                "reactive_loss_mvar",
            ),
        ),
        system=[
            dict(
                quantity=key,
                before=getattr(before, key),
                after=getattr(after, key),
                delta=cast(float, getattr(after, key)) - cast(float, getattr(before, key)),
            )
            for key in (
                "pcc_import_mw",
                "pcc_reactive_mvar",
                "power_factor",
                "loss_mw",
                "reactive_loss_mvar",
            )
        ],
    )

    def direction(result: PointFlowResult) -> str:
        p = cast(float, result.pcc_import_mw)
        eps = request.limits.comparison_tolerance
        return "import" if p > eps else "export" if p < -eps else "zero_exchange"

    report["pcc_direction"] = dict(before=direction(before), after=direction(after))
    return report

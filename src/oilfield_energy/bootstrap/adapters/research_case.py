"""Project an immutable research recipe through the existing study and grid adapters."""

import json
from collections.abc import Mapping
from dataclasses import dataclass, fields, replace
from datetime import datetime
from math import hypot
from typing import cast

import numpy as np
from numpy.typing import NDArray
from pydantic import TypeAdapter

from oilfield_energy.modules.grid.api import (
    assess_network_model,
    validate_legacy_network_alignment,
)
from oilfield_energy.modules.grid.contracts import NetworkModelV2, ResolvedNetwork
from oilfield_energy.modules.power_flow.api import backward_forward_sweep_resolved
from oilfield_energy.modules.studies.api import day_ahead_forecast
from oilfield_energy.modules.studies.contracts import (
    DisturbanceSettings,
    RegionalStudySpec,
    SecondInputPolicy,
    StudySpec,
)
from oilfield_energy.workflows.research_case.api import (
    forecast_values,
    freeze,
    frozen_source,
    member_cases,
    tariff_values,
)
from oilfield_energy.workflows.research_case.contracts import ResearchCase
from oilfield_energy.workflows.research_case.contracts_hour import (
    HourFlow,
    HourStudyInput,
)
from oilfield_energy.workflows.simulation.contracts_numerical import ProjectCase
from oilfield_energy.workflows.single_execution.contracts import SingleBoundaryRequest

from .project_dataset import load_dataset
from .runtime_versions import research_runtime
from .simulation_case import make_case
from .source_snapshot import source_digest


@dataclass(frozen=True)
class ResearchProjectCase(ProjectCase):
    declared_start: str = ""

    @property
    def profile_start(self) -> datetime:
        return datetime.fromisoformat(self.declared_start)


def read_frozen_recipe(envelope: Mapping[str, object]) -> tuple[ResearchCase, str]:
    if envelope["research_version"] != 1:
        raise ValueError("未知的研发输入版本")
    recipe = ResearchCase.model_validate_json(json.dumps(envelope["case"]))
    revision = cast(str, envelope["revision"])
    frozen_source(recipe, revision)
    if source_digest() != envelope["code_sha256"]:
        raise ValueError("排队期间算法代码已更新，请基于同一算例重新提交")
    if envelope.get("runtime_versions") and envelope["runtime_versions"] != research_runtime():
        raise ValueError("排队期间数值运行环境已更新，请基于同一算例重新提交")
    return recipe, revision


def load_frozen_input(envelope: Mapping[str, object]) -> ProjectCase:
    # Stored historical jobs retain the exact content identity they originally used.
    recipe, revision = read_frozen_recipe(envelope)
    return replace(compile_case(recipe), dataset_sha256=revision)


def template(region: str, cluster: bool) -> ResearchCase:
    dataset, digest = load_dataset()
    regions = tuple(
        r.model_copy(update={"intervals": 4})
        for r in dataset.regions
        if cluster or r.region_id == region
    )
    return ResearchCase(
        version="research-case-v1",
        title="三区域研究" if cluster else f"{region} 研究",
        template_sha256=digest,
        regions=regions,
        cluster_import_limit_mw=dataset.cluster_import_limit_mw,
    )


def default_cases() -> tuple[ResearchCase, ...]:
    dataset, digest = load_dataset()
    regions = tuple(region.model_copy(update={"intervals": 96}) for region in dataset.regions)
    cases: list[tuple[str, tuple[StudySpec, ...]]] = [
        (f"{region.region_id} 单微网算例", (region,)) for region in regions
    ]
    cluster_name = "、".join(region.region_id for region in regions)
    cases.append((f"{cluster_name} 集群算例", regions))
    return tuple(
        ResearchCase(
            version="research-case-v1",
            title=title,
            template_sha256=digest,
            regions=members,
            cluster_import_limit_mw=dataset.cluster_import_limit_mw,
        )
        for title, members in cases
    )


def regional_case(recipe: ResearchCase, spec: RegionalStudySpec) -> ProjectCase:
    if recipe.disabled_resources:
        active = spec.model_dump(mode="json")
        active["resources"] = [
            r for r in active["resources"] if r["resource_id"] not in recipe.disabled_resources
        ]
        spec = type(spec).model_validate_json(json.dumps(active))
    allowed = {f.name for f in fields(NetworkModelV2)} - {
        "operating_modes",
        "default_operating_mode_id",
    }
    if extra := set(spec.network) - allowed:
        raise ValueError(f"network: 不支持的接线字段 {sorted(extra)}")
    network = TypeAdapter(NetworkModelV2).validate_json(
        json.dumps(
            {
                **spec.network,
                "operating_modes": [{"mode_id": "normal", "description": "研究接线"}],
                "default_operating_mode_id": "normal",
            },
            allow_nan=False,
        ),
        strict=True,
    )
    if network.provenance.approved_for_field_use:
        raise ValueError("研究算例不得声明现场批准")
    profiles = day_ahead_forecast(spec)
    for quantity in ("load_p", "load_q", "wind_available", "pv_available"):
        replacements = {}
        for curve in recipe.curves:
            if curve.region != spec.region_id or curve.quantity != quantity:
                continue
            bus = curve.target
            maximum_mw = None
            if quantity in ("load_p", "load_q"):
                if bus not in {load.bus_id for load in spec.loads}:
                    raise ValueError(f"{curve.filename}: 负荷母线 {bus} 不存在")
            else:
                kind = "wind" if quantity == "wind_available" else "pv"
                resource = next(
                    (r for r in spec.resources if r.resource_id == curve.target and r.kind == kind),
                    None,
                )
                if resource is None:
                    raise ValueError(f"{curve.filename}: {kind} 设备 {curve.target} 不存在")
                maximum_mw = resource.p_max_mw
                bus = resource.bus_id
            replacements[bus] = forecast_values(curve, spec.intervals, maximum_mw=maximum_mw)
        if replacements:
            profiles = profiles.model_copy(
                update={
                    quantity: tuple(
                        row.model_copy(update={"values": replacements[row.bus_id]})
                        if row.bus_id in replacements
                        else row
                        for row in getattr(profiles, quantity)
                    )
                }
            )
    case = make_case(spec, network, profiles)
    validate_legacy_network_alignment(case.microgrids[0])
    return case


def compile_case(recipe: ResearchCase) -> ProjectCase:
    parts: list[ProjectCase] = []
    inputs = (
        ((s, s.regions[0]) for s in member_cases(recipe))
        if recipe.members
        else ((recipe, r) for r in recipe.regions)
    )
    for source, spec in inputs:
        try:
            if recipe.members and source.tariff is not None:
                tariff_values(source.tariff, spec.intervals)
            parts.append(regional_case(source, spec))
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(f"{spec.region_id}: {exc}") from exc
    digest, _ = freeze(recipe)
    combined = replace(
        parts[0],
        price_cny_per_mwh=np.array(tariff_values(recipe.tariff, len(parts[0].time_hours)))
        if recipe.tariff is not None
        else parts[0].price_cny_per_mwh,
        assumptions=replace(
            parts[0].assumptions,
            no_reverse_margin_mw=min(p.assumptions.no_reverse_margin_mw for p in parts),
        )
        if recipe.members
        else parts[0].assumptions,
        microgrids=[p.microgrids[0] for p in parts],
        dataset_id="custom-research-case"
        if recipe.version == "research-case-custom-v1"
        else "derived-research-case",
        dataset_revision=recipe.version,
        dataset_sha256=digest,
        profile_kind="research_forecast_hold",
        cluster_import_limit_mw=recipe.cluster_import_limit_mw,
    )
    return ResearchProjectCase(
        **{f.name: getattr(combined, f.name) for f in fields(ProjectCase)},
        declared_start=recipe.regions[0].start.isoformat(),
    )


def target_boundary(
    recipe: ResearchCase,
    region: str,
    target: tuple[float, float],
    disturbance: DisturbanceSettings | None = None,
) -> SingleBoundaryRequest:
    spec = next(r for r in recipe.regions if r.region_id == region)
    mg = regional_case(recipe, spec).microgrids[0]
    policy = SecondInputPolicy(**disturbance.model_dump()) if disturbance else SecondInputPolicy()

    def bounds(values: NDArray[np.generic]) -> dict[str, float]:
        low, high = float(min(values)), float(max(values))
        return {
            "low": low - abs(low) * policy.load_fraction,
            "high": high + abs(high) * policy.load_fraction,
        }

    return SingleBoundaryRequest.model_validate(
        {
            "source": "研发设定目标；全时域预测边界包含 "
            + policy.version
            + " 的负荷与风光相对扰动",
            "target_p_mw": target[0],
            "target_q_mvar": target[1],
            "loads": [
                {
                    "bus": b,
                    "p_mw": bounds(mg.load_p_mw[b]),
                    "q_mvar": bounds(mg.load_q_mvar[b]),
                }
                for b in mg.buses
            ],
            "generation": [
                {
                    "resource_id": r.resource_id,
                    "minimum_available_mw": (1 - policy.renewable_fraction)
                    * float(
                        min(
                            (mg.wind_available_mw if r.kind == "wind" else mg.pv_available_mw)[
                                r.bus_id
                            ]
                        )
                    ),
                }
                for r in spec.resources
                if r.resource_id not in recipe.disabled_resources
                if r.kind in ("wind", "pv")
            ],
        }
    )


def inspect_case(case: ProjectCase, period: int = 0) -> list[dict[str, object]]:
    """Fixed injections at one interval with wind/PV at availability and idle PCS/SVG."""
    if not 0 <= period < len(case.time_hours):
        raise ValueError("检查时段超出仿真范围")
    output: list[dict[str, object]] = []
    for mg in case.microgrids:
        net = validate_legacy_network_alignment(mg)
        quantities = {
            "load_p": mg.load_p_mw,
            "load_q": mg.load_q_mvar,
            "wind_available": mg.wind_available_mw,
            "pv_available": mg.pv_available_mw,
        }
        series = {
            key: {bus: values.tolist() for bus, values in rows.items()}
            for key, rows in quantities.items()
        }
        p = np.array([mg.load_p_mw[b][period] for b in mg.buses])
        for renewable in (mg.wind_available_mw, mg.pv_available_mw):
            for bus, values in renewable.items():
                p[mg.buses.index(bus)] -= values[period]
        q = np.array([mg.load_q_mvar[b][period] for b in mg.buses])
        flow = backward_forward_sweep_resolved(net, p, q)
        valid = bool(flow["physical_values_valid"])
        output.append(
            {
                "region": mg.name,
                "period": period,
                "buses": mg.buses,
                "branches": [b.branch_id for b in net.branches],
                "resources": [
                    {"id": r.resource_id, "bus": r.bus_id, "kind": r.kind}
                    for r in mg.resource_identities
                ],
                "series": series,
                "converged": valid,
                "reason": flow["stop_reason"],
                "pcc_p_mw": flow["pcc_p_mw"] if valid else None,
                "pcc_q_mvar": flow["pcc_q_mvar"] if valid else None,
                "loss_mw": flow["loss_mw"] if valid else None,
                "voltage_pu": dict(zip(mg.buses, flow["voltage_pu"], strict=True)) if valid else {},
                "loading_pu": dict(zip(flow["line_ids"], flow["line_loading_pu"], strict=True))
                if valid
                else {},
            }
        )
    return output


def resolve_hour_network(
    data: Mapping[str, object], *, allow_shunts: bool = False
) -> ResolvedNetwork:
    model = TypeAdapter(NetworkModelV2).validate_python(data)
    if model.provenance.approved_for_field_use or (model.shunts and not allow_shunts):
        raise ValueError("小时验证仅支持离线研究及无固定并联补偿的网络")
    network = assess_network_model(model).require_current_solver_ready()
    if any(branch.phase_shift_degrees != 0.0 for branch in network.branches):
        raise ValueError("小时验证不支持移相变压器")
    return network


def inspect_hour_flow(
    network: ResolvedNetwork,
    p_demand_mw: np.ndarray,
    q_demand_mvar: np.ndarray,
    study: HourStudyInput,
) -> HourFlow:
    flow = backward_forward_sweep_resolved(network, p_demand_mw, q_demand_mvar)
    if not flow["physical_values_valid"]:
        raise ValueError(f"仿真潮流未收敛（{flow['stop_reason']}）")
    voltage = flow["voltage_pu"]
    loading = flow["line_loading_pu"]
    pcc_p = flow["pcc_p_mw"]
    pcc_q = flow["pcc_q_mvar"]
    apparent = hypot(pcc_p, pcc_q)
    tolerance = 1e-5
    return HourFlow(
        pcc_p_mw=pcc_p,
        pcc_q_mvar=pcc_q,
        loss_mw=flow["loss_mw"],
        maximum_residual_pu=cast(float, flow["maximum_power_balance_residual_pu"]),
        voltage_pu=dict(zip((bus.bus_id for bus in network.buses), voltage, strict=True)),
        loading_pu=dict(zip(flow["line_ids"], loading, strict=True)),
        constraints_passed=bool(
            np.all(voltage >= study.min_voltage_pu - tolerance)
            and np.all(voltage <= study.max_voltage_pu + tolerance)
            and np.all(loading <= 1 + tolerance)
            and -tolerance <= pcc_p <= study.pcc_max_mw + tolerance
            and pcc_p + tolerance >= study.min_power_factor * apparent
        ),
    )

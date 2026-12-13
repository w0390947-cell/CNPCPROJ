"""Project sealed study inputs into the shared numerical case contract."""

from collections.abc import Iterable
from datetime import datetime, timedelta

import numpy as np

from oilfield_energy.modules.control.contracts import PlantInputs
from oilfield_energy.modules.grid.api import validate_legacy_network_alignment
from oilfield_energy.modules.grid.contracts import NetworkModelV2
from oilfield_energy.modules.resources.contracts import ResourceIdentity
from oilfield_energy.modules.studies.contracts import (
    ClusterInputBranch,
    ClusterInputRegion,
    ClusterRunInputs,
    RegionalStudySpec,
)
from oilfield_energy.workflows.simulation.contracts_numerical import (
    Line,
    MicrogridData,
    ModelAssumptions,
    ProjectCase,
    Storage,
)


def profile_clock_hours(start: datetime, first: int, stop: int) -> tuple[float, ...]:
    stamps = (start + timedelta(minutes=i * 15) for i in range(first, stop))
    return tuple(stamp.hour + stamp.minute / 60 for stamp in stamps)


def default_purchase_prices(hours: Iterable[float]) -> tuple[float, ...]:
    return tuple(280.0 if h < 7 else 1180.0 if 17 <= h < 22 else 720.0 for h in hours)


def make_case(
    spec: RegionalStudySpec,
    network: NetworkModelV2,
    profiles: PlantInputs,
    *,
    start: int = 0,
    stop: int | None = None,
    initial_energy: float | None = None,
) -> ProjectCase:
    stop = profiles.steps if stop is None else stop
    if profiles.step_minutes != 15 or not 0 <= start < stop <= profiles.steps:
        raise ValueError("optimization requires a valid 15-minute profile window")
    storage = next(r for r in spec.resources if r.kind == "storage")
    svg = next(r for r in spec.resources if r.kind == "svg")

    def arrays(name: str) -> dict[str, np.ndarray]:
        return {s.bus_id: np.array(s.values[start:stop]) for s in getattr(profiles, name)}

    def capacity(kind: str, apparent: bool = False) -> dict[str, float]:
        return {
            r.bus_id: r.s_max_mva if apparent else r.p_max_mw
            for r in spec.resources
            if r.kind == kind
        }

    mg = MicrogridData(
        name=spec.region_id,
        buses=list(spec.bus_ids),
        lines=[
            Line(b.branch_id, b.from_bus_id, b.to_bus_id, b.r_pu, b.x_pu, b.s_max_mva)
            for b in network.branches
        ],
        pcc_bus=network.pcc_bus_id,
        base_mva=network.base_mva,
        maximum_load_mw=sum(load.peak_mw for load in spec.loads),
        p_grid_max_mw=spec.pcc_max_mw,
        p_grid_min_mw=spec.pcc_min_mw,
        voltage_min_pu=spec.voltage_min_pu,
        voltage_max_pu=spec.voltage_max_pu,
        load_p_mw=arrays("load_p"),
        load_q_mvar=arrays("load_q"),
        wind_available_mw=arrays("wind_available"),
        wind_capacity_mw=capacity("wind"),
        wind_capacity_mva=capacity("wind", True),
        pv_available_mw=arrays("pv_available"),
        pv_capacity_mw=capacity("pv"),
        pv_capacity_mva=capacity("pv", True),
        storage=Storage(
            storage.bus_id,
            storage.p_max_mw,
            spec.storage.energy_mwh,
            spec.storage.minimum_mwh,
            spec.storage.initial_mwh if initial_energy is None else initial_energy,
            spec.storage.eta_charge,
            spec.storage.eta_discharge,
            storage.s_max_mva,
        ),
        svg_bus=svg.bus_id,
        svg_q_min_mvar=-svg.q_max_mvar,
        svg_q_max_mvar=svg.q_max_mvar,
        svg_s_max_mva=svg.s_max_mva,
        resource_identities=tuple(
            ResourceIdentity(r.resource_id, r.bus_id, r.kind) for r in spec.resources
        ),
        wind_q_abs_over_p_max={
            # v1 replay preserves its original synthetic restriction.
            r.bus_id: spec.wind_reactive_policy.ratio
            if spec.wind_reactive_policy is not None
            else min(0.328, r.q_max_mvar / r.p_max_mw)
            for r in spec.resources
            if r.kind == "wind"
        },
        wind_q_abs_max_mvar={r.bus_id: r.q_max_mvar for r in spec.resources if r.kind == "wind"}
        if spec.wind_reactive_policy is not None
        else None,
        wind_reactive_policy=spec.wind_reactive_policy.value
        if spec.wind_reactive_policy is not None
        else None,
        wind_capacity_provenance={
            r.bus_id: r.capacity_provenance or "" for r in spec.resources if r.kind == "wind"
        }
        if spec.wind_reactive_policy is not None
        else None,
        pv_reactive_enabled={r.bus_id: False for r in spec.resources if r.kind == "pv"},
        storage_reactive_enabled=False,
        network_model_v2=network,
        network_operating_mode_id="normal",
    )
    hours = np.array(profile_clock_hours(profiles.start, start, stop))
    price = np.array(default_purchase_prices(hours))
    return ProjectCase(
        hours,
        price,
        [mg],
        ModelAssumptions(dt_hours=0.25, pf_min=spec.pf_min, no_reverse_margin_mw=spec.pcc_min_mw),
        spec.pcc_max_mw,
    )


def capture_cluster_input_region(grid: MicrogridData) -> ClusterInputRegion:
    network = validate_legacy_network_alignment(grid)
    storage = grid.storage
    return ClusterInputRegion(
        name=grid.name,
        buses=tuple(grid.buses),
        branches=tuple(
            ClusterInputBranch(
                name=branch.name,
                parent=branch.parent,
                child=branch.child,
                r_pu=branch.r_pu,
                x_pu=branch.x_pu,
                s_max_mva=branch.s_max_mva,
                tap_ratio=branch.tap_ratio,
            )
            for branch in network.branches
        ),
        initial_energy_mwh=storage.e_initial_mwh,
        minimum_energy_mwh=storage.e_min_mwh,
        maximum_energy_mwh=storage.e_max_mwh,
        storage_power_mw=storage.p_max_mw,
        eta_charge=storage.eta_charge,
        eta_discharge=storage.eta_discharge,
        **{
            key: {bus: tuple(map(float, series)) for bus, series in getattr(grid, key).items()}
            for key in ("load_p_mw", "load_q_mvar", "wind_available_mw", "pv_available_mw")
        },
        initial_p_mw=grid.initial_resource_p_mw,
        initial_q_mvar=grid.initial_resource_q_mvar,
    )


def capture_cluster_inputs(case: ProjectCase) -> ClusterRunInputs:
    interval = case.assumptions.dt_hours * 60
    return ClusterRunInputs(
        start=case.profile_start,
        dataset_sha256=case.dataset_sha256,
        duration_minutes=len(case.time_hours) * interval,
        interval_minutes=interval,
        price_cny_per_mwh=tuple(map(float, case.price_cny_per_mwh)),
        cluster_limit_mw=case.cluster_import_limit_mw,
        planning_pf_min=case.assumptions.pf_min,
        regions=tuple(capture_cluster_input_region(grid) for grid in case.microgrids),
    )

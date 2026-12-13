"""Numerical and legacy-data ports for the sole formal single-microgrid workflow."""

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timezone
from typing import cast

import numpy as np
from numpy.typing import ArrayLike, NDArray
from pydantic import JsonValue

from oilfield_energy.kernel.observability import ExecutionObserver
from oilfield_energy.modules.control.contracts import (
    BusSeries,
    DeviceCheckpoint,
    PlantInputs,
)
from oilfield_energy.modules.dispatch.api import (
    pq_witness_violation,
    replay_pq_storage,
    single_planning_power_factor,
    storage_window_target,
)
from oilfield_energy.modules.dispatch.contracts import (
    CostRates,
    OptimizationResult,
    PQPlanningWitness,
)
from oilfield_energy.modules.power_flow.api import certified_ac_loss_bounds
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.resources.contracts import (
    DeviceState,
    TubeCommand,
    TubeState,
)
from oilfield_energy.modules.studies.api import generate_external_cycle
from oilfield_energy.modules.studies.contracts import ExternalCycle, ScenarioEvent
from oilfield_energy.workflows.cluster_execution.contracts import (
    ExecutionPolicy,
    RollingProgress,
)
from oilfield_energy.workflows.simulation.contracts_numerical import ProjectCase
from oilfield_energy.workflows.single_execution.api import (
    RollingPlanner,
    build_unified_domain,
    find_invariant_standby,
    initial_network_box,
    run_unified_feedback,
    select_finite_backup,
)
from oilfield_energy.workflows.single_execution.contracts import (
    BoundedBusLoad,
    FirmGeneration,
    SingleBoundaryRequest,
    SingleEconomicProposal,
    SingleExecution,
    SingleForecastEnvelope,
    SingleInitialization,
    SingleInitialNetwork,
    SingleInitialPreview,
    SingleInputCapture,
    SingleResearchPolicy,
    TerminalEnergyTask,
    UnifiedDomain,
)

from .cluster_execution import (
    RegionalPlanRequest,
    execution_inputs,
    realize_regional_plan,
)
from .cluster_rolling import forecast_grid, window_case
from .project_dataset import build_synthetic_case
from .single_model import assemble_single_physical_model, single_branch_identities
from .single_planning import prepare_joint_pq, prepare_single_case
from .single_provenance import capture_single_inputs


def _checkpoint(domain: UnifiedDomain, state: TubeState, step: int) -> DeviceCheckpoint:
    i = next(i for i, r in enumerate(domain.devices.resources) if r.kind == "storage")
    return DeviceCheckpoint(
        minute=step,
        storage_energy_mwh=state.energy_mwh,
        storage_power_mw=state.p_mw[i],
        active_power_mw={
            r.resource_id: p for r, p in zip(domain.devices.resources, state.p_mw, strict=True)
        },
        reactive_power_mvar={
            r.resource_id: q for r, q in zip(domain.devices.resources, state.q_mvar, strict=True)
        },
    )


def _start_observation(domain: UnifiedDomain, cycle: ExternalCycle) -> SingleForecastEnvelope:
    sample = cycle.samples[0]
    return SingleForecastEnvelope(
        loads=tuple(
            BoundedBusLoad(
                bus=bus,
                p_mw=PowerInterval(low=p, high=p),
                q_mvar=PowerInterval(low=q, high=q),
            )
            for bus, p, q in zip(
                domain.network.buses, sample.load_p_mw, sample.load_q_mvar, strict=True
            )
        ),
        generation=tuple(
            FirmGeneration(resource_id=r.resource_id, minimum_available_mw=a)
            for r, a in zip(domain.devices.resources, sample.available_mw, strict=True)
            if r.kind in ("wind", "pv")
        ),
    )


class SingleNumericalPorts:
    def __init__(
        self,
        case: ProjectCase,
        reference: OptimizationResult,
        region: str,
        domain: UnifiedDomain,
        plant: PlantInputs,
        policy: ExecutionPolicy,
        storage_enabled: bool,
        seconds: float,
        reference_minutes: float,
        declared: SingleBoundaryRequest | None,
        trace: ExecutionObserver | None = None,
    ) -> None:
        self.case, self.reference, self.region, self.domain, self.plant = (
            case,
            reference,
            region,
            domain,
            plant,
        )
        self.policy, self.storage_enabled, self.seconds = (
            policy,
            storage_enabled,
            seconds,
        )
        self.reference_minutes, self.declared = reference_minutes, declared
        self.trace = trace

    def external(self, step: int) -> ExternalCycle:
        return generate_external_cycle(
            self.plant,
            self.domain.devices,
            self.domain.network.buses,
            step,
            policy=self.policy.second_inputs,
        )

    def observe(self, step: int) -> SingleForecastEnvelope:
        return _start_observation(self.domain, self.external(step))

    def propose(self, step: int, state: DeviceState, stop: int) -> SingleEconomicProposal:
        if not isinstance(state, TubeState):
            raise ValueError("the single-storage planner requires a single storage state")
        interval = round(self.case.assumptions.dt_hours * 60)
        reactive = self.policy.reactive_planning
        if reactive is None:
            raise ValueError("joint P/Q planning requires an explicit transition policy")
        energy = np.asarray(
            self.reference.microgrids[self.region]["storage_energy_mwh"], dtype=float
        )
        terminal = (
            float(np.interp(stop, np.arange(len(energy)) * self.reference_minutes, energy))
            if self.storage_enabled
            else state.energy_mwh
        )
        storage = self.case.microgrids[0].storage
        if (
            not storage.e_min_mwh - self.policy.numerical_tolerance
            <= terminal
            <= storage.e_max_mwh + self.policy.numerical_tolerance
        ):
            raise ValueError("reference terminal energy exceeds physical bounds")
        terminal = min(storage.e_max_mwh, max(storage.e_min_mwh, terminal))
        window = window_case(
            self.case,
            step // interval,
            stop // interval,
            {self.region: state.energy_mwh},
            {self.region: terminal},
        )
        task = self.domain.energy_task
        if task is not None and self.storage_enabled:
            window = replace(
                window,
                storage_window_targets={
                    self.region: storage_window_target(
                        minimum_mwh=storage.e_min_mwh,
                        maximum_mwh=storage.e_max_mwh,
                        task_minimum_mwh=task.energy_mwh.low,
                        task_maximum_mwh=task.energy_mwh.high,
                        remaining_hours=max(0, task.deadline_step - stop) / 60,
                        charge_limit_mw=storage.p_max_mw,
                        discharge_limit_mw=storage.p_max_mw,
                        eta_charge=storage.eta_charge,
                        eta_discharge=storage.eta_discharge,
                        reference_mwh=terminal,
                        reference_cost_cny_per_mwh=self.domain.research.energy_reference_cost_cny_per_mwh,
                    )
                },
            )
        mg = window.microgrids[0]
        generation = [
            {
                x.resource_id: x.minimum_available_mw
                for x in self.domain.forecasts[min(k, len(self.domain.forecasts) - 1)].generation
            }
            for k in range(step, stop, interval)
        ]
        mg = replace(
            mg,
            wind_available_mw={
                b: np.asarray([v[mg.resource_id("wind", b)] for v in generation])
                for b in mg.wind_capacity_mw
            },
            pv_available_mw={
                b: np.asarray([v[mg.resource_id("pv", b)] for v in generation])
                for b in mg.pv_capacity_mw
            },
        )
        base_pf_target = window.assumptions.pf_dispatch_target
        window = replace(
            window,
            microgrids=[mg],
            assumptions=replace(
                window.assumptions,
                pf_dispatch_target=max(
                    window.assumptions.pf_dispatch_target,
                    single_planning_power_factor(
                        window.assumptions.pf_min,
                        self.domain.research.planning_pf_tangent_fraction,
                    ),
                ),
            ),
        )
        window = prepare_single_case(
            window,
            self.region,
            storage_enabled=self.storage_enabled,
            policy=self.policy,
            checkpoint=_checkpoint(self.domain, state, step),
            joint_pq=prepare_joint_pq(
                self.domain,
                state,
                step=step,
                periods=len(window.time_hours),
                interval=interval,
                polygon_sides=window.assumptions.polygon_sides,
                policy=reactive,
            ),
        )
        p_target = (
            np.full(len(window.time_hours), self.declared.target_p_mw) if self.declared else None
        )
        q_target = (
            np.full(len(window.time_hours), self.declared.target_q_mvar) if self.declared else None
        )
        request = RegionalPlanRequest(
            window,
            self.region,
            p_target,
            q_target,
            self.storage_enabled,
            self.seconds,
            self.policy,
        )

        def realize(item: RegionalPlanRequest):
            if self.trace is None:
                return realize_regional_plan(item)
            return realize_regional_plan(item, trace=self.trace, trace_source="rolling")

        result, solved = realize(request)
        pf_targets = (window.assumptions.pf_dispatch_target,)
        # Extra proposal headroom is a preference, never an extra physical limit.
        # A failed tighter solve may retry the declared planning target; both
        # candidates still face the identical independent safety supervisor.
        if result.status != "passed" and base_pf_target < pf_targets[0]:
            window = replace(
                window,
                assumptions=replace(window.assumptions, pf_dispatch_target=base_pf_target),
            )
            result, solved = realize(replace(request, case=window))
            pf_targets = (*pf_targets, base_pf_target)
        command = None
        if result.status == "passed" and solved is not None:
            command = TubeCommand(
                p_mw=tuple(
                    result.resource_p_mw[r.resource_id][0] for r in self.domain.devices.resources
                ),
                q_mvar=tuple(
                    result.resource_q_mvar[r.resource_id][0] for r in self.domain.devices.resources
                ),
            )
        return SingleEconomicProposal(
            start_step=step,
            initial=state,
            command=command,
            target_p_mw=self.declared.target_p_mw
            if self.declared
            else (result.p_mw[0] if result.p_mw else 0),
            target_q_mvar=self.declared.target_q_mvar
            if self.declared
            else (result.q_mvar[0] if result.q_mvar else 0),
            result=result,
            planning_pf_targets=pf_targets,
            pq_witness=PQPlanningWitness.model_validate(
                solved.microgrids[self.region]["joint_pq_witness"]
            )
            if solved is not None and result.status == "passed"
            else None,
            target_origin="external" if self.declared else "economic",
        )


def describe_single_forecast(case: ProjectCase, step_minutes: int) -> PlantInputs:
    """Preserve the forecast grid used to construct the execution envelopes."""
    mg = case.microgrids[0]

    def series(rows: dict[str, NDArray[np.generic]]) -> tuple[BusSeries, ...]:
        return tuple(
            BusSeries(bus_id=b, values=tuple(float(v) for v in values))
            for b, values in rows.items()
        )

    return PlantInputs(
        start=case.profile_start or datetime(2026, 9, 1, tzinfo=timezone.utc),
        step_minutes=step_minutes,
        load_p=series(mg.load_p_mw),
        load_q=series(mg.load_q_mvar),
        wind_available=series(mg.wind_available_mw),
        pv_available=series(mg.pv_available_mw),
    )


def prepare_unified_single(
    case: ProjectCase,
    region: str,
    *,
    storage_enabled: bool,
    packaged_inputs: bool,
    events: list[ScenarioEvent],
    policy: ExecutionPolicy,
    boundary: SingleBoundaryRequest | None = None,
    research: SingleResearchPolicy | None = None,
):
    """Build the exact execution domain and declared initial state without solving."""
    research = research or SingleResearchPolicy(
        forecast_interpolation="linear" if packaged_inputs else "hold"
    )
    research = research.model_copy(
        update={
            "within_step_disturbance": "bounded_load_change",
            "recertify_forecast_excursions": True,
        }
    )
    source = build_synthetic_case(steps=96) if packaged_inputs else case
    if packaged_inputs and source.dataset_sha256 != case.dataset_sha256:
        raise ValueError("native forecast dataset identity differs from the reference study")
    intraday, plants = execution_inputs(source, packaged=packaged_inputs, events=events)
    intraday = replace(
        intraday,
        microgrids=[m for m in intraday.microgrids if m.name == region],
        reactive_plans={},
        storage_reserves={},
    )
    # Only the captured scenario publishes its original held load schedule.
    # Keep its original grid even if the optimizer uses a different update rate.
    published_baseline = (
        describe_single_forecast(intraday, round(intraday.assumptions.dt_hours * 60))
        if not packaged_inputs and boundary is None
        else None
    )
    intraday = forecast_grid(intraday, policy.update_minutes)
    mg = intraday.microgrids[0]

    forecast = describe_single_forecast(intraday, policy.update_minutes)
    network, devices = assemble_single_physical_model(
        mg, intraday, policy, storage_enabled=storage_enabled
    )
    assert policy.dynamic_tracking is not None
    total = round(len(case.time_hours) * case.assumptions.dt_hours * 60)
    domain = build_unified_domain(
        network,
        devices,
        forecast,
        research,
        total_steps=total,
        p_band_mw=policy.p_tracking_tolerance_mw,
        q_band_mvar=policy.q_tracking_tolerance_mvar,
        response_steps=policy.dynamic_tracking.maximum_response_minutes,
        declared=boundary,
        published_baseline=published_baseline,
        load_fraction=policy.second_inputs.load_fraction,
        energy_task=TerminalEnergyTask(
            task_id=f"{region}:terminal-storage-energy",
            deadline_step=total,
            energy_mwh=PowerInterval(
                low=max(
                    mg.storage.e_min_mwh,
                    mg.storage.terminal_energy_mwh - case.assumptions.terminal_energy_tolerance_mwh,
                ),
                high=min(
                    mg.storage.e_max_mwh,
                    mg.storage.terminal_energy_mwh + case.assumptions.terminal_energy_tolerance_mwh,
                ),
            ),
            source="Original case Storage.terminal_energy_mwh and terminal_energy_tolerance_mwh; absolute study end",
        )
        if storage_enabled
        else None,
        economic_prices_cny_per_mwh=tuple(
            float(
                intraday.price_cny_per_mwh[
                    min(k // policy.update_minutes, len(intraday.time_hours) - 1)
                ]
            )
            for k in range(total)
        ),
        economic_rates=CostRates(
            curtailment_cny_per_mwh=case.assumptions.curtailment_cost_cny_per_mwh,
            storage_throughput_cny_per_mwh=case.assumptions.storage_degradation_cny_per_mwh,
            loss_cny_per_mwh=case.assumptions.loss_value_cny_per_mwh,
        ),
    )
    initial = TubeState(
        p_mw=domain.terminal_command.p_mw,
        q_mvar=domain.terminal_command.q_mvar,
        energy_mwh=mg.storage.e_initial_mwh,
    )
    if boundary is not None and boundary.initial_state is not None:
        ids = tuple(r.resource_id for r in domain.devices.resources)
        if set(ids) != set(boundary.initial_resource_ids):
            raise ValueError("declared initial resource identities differ")
        axis = tuple(boundary.initial_resource_ids.index(r) for r in ids)
        initial = TubeState(
            p_mw=tuple(boundary.initial_state.p_mw[i] for i in axis),
            q_mvar=tuple(boundary.initial_state.q_mvar[i] for i in axis),
            energy_mwh=boundary.initial_state.energy_mwh,
        )
    return domain, initial, intraday, plants, total


def _initialization(boundary: SingleBoundaryRequest | None) -> SingleInitialization:
    return (
        "declared_actual_state"
        if boundary is not None and boundary.initial_state is not None
        else "declared_safe_state"
    )


def prepare_joint_reference(
    case: ProjectCase, region: str, *, storage_enabled: bool, policy: ExecutionPolicy
) -> ProjectCase:
    """Use the reference forecast and its declared safe start for the common model."""
    reactive = policy.reactive_planning
    if reactive is None:
        raise ValueError("joint P/Q planning requires an explicit transition policy")
    domain, initial, _, _, _ = prepare_unified_single(
        case,
        region,
        storage_enabled=storage_enabled,
        packaged_inputs=False,
        events=[],
        policy=policy,
    )
    interval = round(case.assumptions.dt_hours * 60)
    return prepare_single_case(
        case,
        region,
        storage_enabled=storage_enabled,
        policy=policy,
        checkpoint=_checkpoint(domain, initial, 0),
        joint_pq=prepare_joint_pq(
            domain,
            initial,
            step=0,
            periods=len(case.time_hours),
            interval=interval,
            polygon_sides=case.assumptions.polygon_sides,
            policy=reactive,
        ),
    )


def verify_joint_reference(
    case: ProjectCase,
    result: OptimizationResult,
    region: str,
) -> dict[str, str | float]:
    """Detach reference-plan evidence from the solver and replay its PCS integral."""
    inputs = case.joint_pq_plans.get(region)
    if inputs is None:
        return {}
    data = result.microgrids[region]
    witness = PQPlanningWitness.model_validate(data["joint_pq_witness"])
    residual = pq_witness_violation(witness)
    if witness.inputs != inputs or residual > 1e-6:
        raise ValueError("single-grid reference P/Q witness does not replay")
    (replay,) = replay_pq_storage(witness, tolerance_mwh=1e-6).values()
    if not np.allclose(
        replay.energy_mwh, cast(ArrayLike, data["storage_energy_mwh"]), atol=1e-6, rtol=0
    ):
        raise ValueError("single-grid reference PCS energy does not replay")
    return {"planning_model_version": inputs.version, "nominal_pq_residual": residual}


def _initial_network(
    intraday: ProjectCase,
    domain: UnifiedDomain,
    initial: TubeState,
    observation: SingleForecastEnvelope,
    start: datetime,
) -> SingleInitialNetwork:
    certificate, sending_power = initial_network_box(domain, point_box(initial), observation)
    try:
        active_loss, _ = certified_ac_loss_bounds(domain.network, certificate)
    except ValueError:
        active_loss = None
    return SingleInitialNetwork(
        start=start,
        observation=observation,
        branches=single_branch_identities(intraday.microgrids[0]),
        certificate=certificate,
        branch_sending_p_mw_bounds=sending_power,
        active_loss_mw=active_loss,
    )


def describe_single_initial(
    case: ProjectCase,
    region: str,
    *,
    storage_enabled: bool,
    events: list[ScenarioEvent],
    policy: ExecutionPolicy,
    boundary: SingleBoundaryRequest | None,
    research: SingleResearchPolicy | None,
) -> SingleInitialPreview:
    """Calculate the startup network using the same inputs as the execution worker."""
    if case.dataset_sha256 is None:
        raise ValueError("initial preview requires a frozen case revision")
    domain, initial, intraday, plants, _ = prepare_unified_single(
        case,
        region,
        storage_enabled=storage_enabled,
        packaged_inputs=False,
        events=events,
        policy=policy,
        boundary=boundary,
        research=research,
    )
    external = generate_external_cycle(
        plants[region], domain.devices, domain.network.buses, 0, policy=policy.second_inputs
    )
    start = describe_single_forecast(intraday, policy.update_minutes).start
    return SingleInitialPreview(
        revision=case.dataset_sha256,
        region=region,
        initialization=_initialization(boundary),
        initial=initial,
        network=domain.network,
        devices=domain.devices,
        initial_network=_initial_network(
            intraday, domain, initial, _start_observation(domain, external), start
        ),
    )


def run_unified_single(
    case: ProjectCase,
    reference: OptimizationResult,
    region: str,
    *,
    storage_enabled: bool,
    time_limit_seconds: float,
    packaged_inputs: bool,
    events: list[ScenarioEvent],
    policy: ExecutionPolicy,
    progress: Callable[[RollingProgress], None] | None = None,
    live: Callable[[dict[str, JsonValue]], None] | None = None,
    boundary: SingleBoundaryRequest | None = None,
    research: SingleResearchPolicy | None = None,
    input_capture: SingleInputCapture | None = None,
    trace: ExecutionObserver | None = None,
) -> SingleExecution:
    if input_capture is None:
        input_capture = capture_single_inputs(
            case,
            policy,
            {
                "region": region,
                "storage_enabled": storage_enabled,
                "time_limit_seconds": time_limit_seconds,
                "packaged_inputs": packaged_inputs,
                "events": [event.model_dump(mode="json") for event in events],
                "boundary": boundary.model_dump(mode="json") if boundary else None,
                "research": research.model_dump(mode="json") if research else None,
            },
            phase="before_execution",
        )
    domain, initial, intraday, plants, total = prepare_unified_single(
        case,
        region,
        storage_enabled=storage_enabled,
        packaged_inputs=packaged_inputs,
        events=events,
        policy=policy,
        boundary=boundary,
        research=research,
    )
    witness = reference.microgrids[region].get("joint_pq_witness")
    if witness is not None:
        domain = find_invariant_standby(domain, initial) or select_finite_backup(
            domain,
            initial,
            PQPlanningWitness.model_validate(witness),
            (),
        )
    ports = SingleNumericalPorts(
        intraday,
        reference,
        region,
        domain,
        plants[region],
        policy,
        storage_enabled,
        time_limit_seconds,
        case.assumptions.dt_hours * 60,
        boundary,
        trace=trace,
    )

    def report(completed: int) -> None:
        if progress is not None and completed % policy.update_minutes == 0:
            progress(
                RollingProgress(
                    current_window=(completed - 1) // policy.update_minutes + 1,
                    completed_windows=completed // policy.update_minutes,
                    total_windows=(total + policy.update_minutes - 1) // policy.update_minutes,
                    start_minute=(completed - 1) // policy.update_minutes * policy.update_minutes,
                    end_minute=completed,
                    total_minutes=total,
                    phase="completed",
                )
            )

    input_forecast = describe_single_forecast(intraday, policy.update_minutes)
    initialization = _initialization(boundary)
    initial_network = _initial_network(
        intraday, domain, initial, ports.observe(0), input_forecast.start
    )
    input_record = input_capture.with_execution(
        {
            "intraday_case": intraday,
            "plant_inputs": plants[region].model_dump(mode="json"),
            "domain": domain.model_dump(mode="json"),
            "initial_state": initial.model_dump(mode="json"),
            "total_steps": total,
            "update_steps": policy.update_minutes,
            "reference_storage_energy_mwh": np.asarray(
                reference.microgrids[region]["storage_energy_mwh"], dtype=float
            ).tolist(),
            "reference_step_minutes": case.assumptions.dt_hours * 60,
            "input_forecast": input_forecast.model_dump(mode="json"),
        },
    )

    def publish(event: dict[str, JsonValue]) -> None:
        if live:
            if event["kind"] == "initial":
                event = {
                    **event,
                    "input_forecast": input_forecast.model_dump(mode="json"),
                    "input_record": input_record.model_dump(mode="json"),
                    "initialization": initialization,
                    "initial_network": initial_network.model_dump(mode="json"),
                }
            live(event)

    execution = run_unified_feedback(
        domain,
        initial,
        total_steps=total,
        update_steps=policy.update_minutes,
        initial_target=(boundary.target_p_mw, boundary.target_q_mvar) if boundary else (0, 0),
        observe=lambda step: ports.observe(step) if step else initial_network.observation,
        external=ports.external,
        propose=RollingPlanner(policy.horizon_minutes, ports.propose),
        progress=report,
        live=publish if live else None,
        trace=trace,
    )
    last = execution.steps[-1].after if execution.steps else initial
    if not isinstance(last, TubeState):
        raise ValueError("single-storage execution returned a different storage state model")
    return SingleExecution(
        version="single-execution-v9",
        region=region,
        status="passed"
        if execution.status == "passed"
        and execution.tracking_status == "passed"
        and execution.target_admission_status == "passed"
        and execution.hard_task.guarantee in ("maintained", "not_required")
        and execution.hard_task.outcome in ("met", "not_required")
        else "violated"
        if execution.tracking_status == "violated"
        or execution.target_admission_status == "rejected"
        else "unknown",
        reason=execution.reason
        or execution.hard_task.reason
        or (
            "one or more requested targets were not certified"
            if any(not a.accepted for a in execution.target_admissions)
            else ""
        )
        or (
            "PCC tracking did not meet every retained deadline"
            if execution.tracking_status == "violated"
            else ""
        ),
        storage_enabled=storage_enabled,
        policy=policy,
        initialization=initialization,
        initial_state=_checkpoint(domain, initial, 0),
        initial_network=initial_network,
        last_completed_state=_checkpoint(domain, last, len(execution.steps)),
        total_minutes=total,
        completed_minutes=len(execution.steps),
        unified=execution,
        input_forecast=input_forecast,
        input_record=input_record,
    )

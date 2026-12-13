"""Assemble a frozen fleet profile at the standard single-grid execution boundary."""

from collections.abc import Callable
from dataclasses import asdict, replace
from datetime import datetime, timezone
from functools import lru_cache
from hashlib import sha256
from typing import Literal

from pydantic import JsonValue

from oilfield_energy.kernel.observability import ExecutionObserver
from oilfield_energy.modules.control.contracts import BusSeries, PlantInputs
from oilfield_energy.modules.dispatch.contracts import (
    JOINT_PQ_MODEL,
    AssessedIntervalPlanFailure,
    ComputationQualityPolicy,
    CostRates,
    IntervalNetworkReserve,
    IntervalPccTarget,
    OptimizationQuality,
    SingleEconomicObjective,
    UncertifiedIntervalPlan,
)
from oilfield_energy.modules.dispatch.highs import (
    solve_feeder_active_plan,
    solve_feeder_redispatch,
    solve_linear_dispatch,
    solve_segmented_renewable,
)
from oilfield_energy.modules.dispatch.scip import CONIC_START
from oilfield_energy.modules.power_flow.api import (
    certified_ac_loss_bounds,
    metered_receiving_branches,
)
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.resources.contracts import (
    DeviceState,
    MultiDeviceState,
    StartupAssessment,
)
from oilfield_energy.modules.studies.api import generate_external_cycle
from oilfield_energy.modules.studies.contracts import (
    DisturbanceSettings,
    ExternalCycle,
    SamplingStepSeconds,
    SecondInputPolicy,
)
from oilfield_energy.workflows.cluster_execution.contracts import ExecutionPolicy
from oilfield_energy.workflows.research_case.contracts_fleet import ProfileRenewable
from oilfield_energy.workflows.simulation.contracts_fleet_execution import (
    FleetExecution as FleetExecution,
)
from oilfield_energy.workflows.single_execution.api import (
    RollingPlanner,
    build_linear_finite_backup,
    find_invariant_standby,
    finite_purchase_renewable_policy,
    initial_network_box,
    prefer_economic_finite_backup,
    prefer_feeder_active_backup,
    run_unified_feedback,
    select_finite_backup,
)
from oilfield_energy.workflows.single_execution.contracts import (
    FleetCheckpoint,
    InitialBranch,
    SingleEconomicProposal,
    SingleExecution,
    SingleForecastEnvelope,
    SingleInitialNetwork,
    SingleInitialPreview,
    SingleInputRecord,
    UnifiedDomain,
)

from .fleet_energy_evidence import completed_storage_energy
from .fleet_environment import (
    bind_opening_availability,
    disturbance_ports,
    observed_single_envelope,
)
from .fleet_startup import StartupRegion, resolve_startup, startup_kind
from .runtime_versions import research_runtime
from .single_fleet_input import (
    FleetNetworkIdentity,
    FleetProfile,
    prepare_interval_profile,
)
from .single_planning import single_execution_policy
from .source_snapshot import source_digest
from .study_json import encode_study_json


def fleet_initial_network(
    profile: FleetProfile,
    network: FleetNetworkIdentity,
    domain: UnifiedDomain,
    state: DeviceState,
    observation: SingleForecastEnvelope | None = None,
    startup: StartupAssessment | None = None,
) -> SingleInitialNetwork:
    first = domain.forecasts[0] if observation is None else observation
    certificate, sending = initial_network_box(domain, point_box(state), first)
    loss = (
        certified_ac_loss_bounds(domain.network, certificate)[0] if certificate.certified else None
    )
    return SingleInitialNetwork(
        start=profile.study.start,
        startup=startup,
        observation=first,
        branches=tuple(
            InitialBranch(id=key, branch_kind="transformer" if kind == "transformer" else "line")
            for key, kind in zip(network.branch_ids, network.branch_kinds, strict=True)
        ),
        certificate=certificate,
        branch_sending_p_mw_bounds=sending,
        active_loss_mw=loss,
    )


def _uses_forecast_bounds(profile: FleetProfile, policy: SecondInputPolicy) -> bool:
    study = profile.study
    return (
        study.curve_interpolation == "linear"
        or policy.load_fraction > 0
        or (policy.renewable_fraction > 0 and bool(study.wind or study.pv))
    )


def _sample_actual(profile: FleetProfile, bounded: bool) -> bool:
    if bounded or profile.execution_events:
        return True
    study = profile.study
    # Scheduled steps need an opening network observation even without noise
    # or renewable devices.
    renewables = (*study.wind, *study.pv)
    curves = (study.p_load_mw, study.q_load_mvar, *(d.available_mw for d in renewables))
    return any(any(v != curve[0] for v in curve[1:]) for curve in curves)


def preview_fleet(
    profile: FleetProfile,
    *,
    region: str,
    storage_enabled: bool,
    external_policy: SecondInputPolicy | None = None,
    solver_seconds: float = ComputationQualityPolicy().solve_seconds[0],
) -> SingleInitialPreview:
    state, ports, network = prepare_interval_profile(
        profile.study, profile.region, storage_enabled=storage_enabled
    )
    policy = external_policy or SecondInputPolicy(load_fraction=0, renewable_fraction=0)
    bounded = _uses_forecast_bounds(profile, policy)
    observation = ports.domain.forecasts[0]
    if _sample_actual(profile, bounded):
        forecast = display_forecast(profile, ports.domain.network.buses)
        availability = {d.id: d.available_mw for d in ports.inputs.renewables}
        if bounded:
            ports, state = disturbance_ports(ports, state, policy)
        sample = generate_external_cycle(
            forecast,
            ports.domain.devices,
            ports.domain.network.buses,
            0,
            policy=policy,
            availability_by_id=availability,
            execution_events=profile.execution_events,
            hold_baseline=profile.study.curve_interpolation == "hold",
        ).samples[0]
        observation = observed_single_envelope(ports.domain, sample)
    domain = ports.domain
    (state,), (startup,) = resolve_startup(
        (StartupRegion(profile.study, domain, observation, state),),
        solver_seconds,
    )
    return SingleInitialPreview(
        revision=profile.revision,
        region=region,
        initialization=startup_kind(startup),
        initial=state,
        network=domain.network,
        devices=domain.devices,
        initial_network=fleet_initial_network(
            profile, network, domain, state, observation, startup
        ),
    )


def display_forecast(profile: FleetProfile, buses: tuple[str, ...]) -> PlantInputs:
    study = profile.study

    def load_series(rows: tuple[tuple[float, ...], ...]) -> tuple[BusSeries, ...]:
        return tuple(
            BusSeries(bus_id=bus, values=tuple(row[i] for row in rows))
            for i, bus in enumerate(buses)
        )

    def available_series(rows: tuple[ProfileRenewable, ...]) -> tuple[BusSeries, ...]:
        return tuple(
            BusSeries(
                bus_id=bus,
                values=tuple(
                    sum(d.available_mw[t] for d in rows if d.bus == bus)
                    for t in range(study.periods)
                ),
            )
            for bus in buses
            if any(d.bus == bus for d in rows)
        )

    return PlantInputs(
        start=study.start,
        step_minutes=study.step_minutes,
        load_p=load_series(study.p_load_mw),
        load_q=load_series(study.q_load_mvar),
        wind_available=available_series(study.wind),
        pv_available=available_series(study.pv),
    )


def _checkpoint(domain: UnifiedDomain, state: MultiDeviceState, minute: int) -> FleetCheckpoint:
    ids = tuple(r.resource_id for r in domain.devices.resources)
    return FleetCheckpoint(
        minute=minute,
        storage_energy_by_id_mwh=state.storage_energy_mwh,
        active_power_mw=dict(zip(ids, state.p_mw, strict=True)),
        reactive_power_mvar=dict(zip(ids, state.q_mvar, strict=True)),
    )


def _assumptions(
    profile: FleetProfile, domain: UnifiedDomain, policy: ExecutionPolicy
) -> dict[str, str]:
    dynamics = policy.dynamic_tracking
    assert dynamics is not None
    return {
        **profile.study.assumptions,
        "有功响应": f"风机与储能时间常数 {dynamics.time_constant_minutes:g} 分钟，光伏 {dynamics.pv_time_constant_minutes:g} 分钟。",
        "爬坡": f"{dynamics.p_ramp_mw_per_minute:g} MW/min 在风机中均分，在光伏中按装机容量分配，每套储能各用该限值。",
        "无功响应": f"研究时间常数 {dynamics.time_constant_minutes:g} 分钟，组合爬坡 {dynamics.q_ramp_mvar_per_minute:g} Mvar/min。各设备按冻结的无功限值调节。",
        "变流器容量": "按各设备声明的 MVA 限值约束有功与无功。风光和储能未声明视在容量时取额定有功数值。",
        "收敛分辨率": f"{domain.research.settling_resolution:g} MW/Mvar，储能有功为 1e-12 MW。",
        "启动": "实测或指定的初值逐项固定，其余出力按设备能力与并网限值计算。各值来源和校核结果随初态保存。",
        "计划交流校核": "每个调度时段保持计划设备出力，按各母线每分钟的有功和无功负荷预测范围校核。名义过渡轨迹另按分钟做交流校核，购电成本按标称负荷下每分钟首末点的交流受电功率积分估算。时段线损取各分钟损耗区间中点的均值。",
        "观测": (
            "负荷与风光可用功率的基准曲线按时段保持。"
            if domain.research.forecast_interpolation == "hold"
            else "负荷与风光可用功率的基准曲线在时段之间线性插值。"
        )
        + "负荷及风光扰动分别叠加在各自的基准曲线上。",
        "调度与跟踪": f"每 {policy.update_minutes} 分钟更新目标，响应期限 {domain.response_steps} 分钟，P/Q 跟踪带分别为 {domain.p_band_mw:g} MW 和 {domain.q_band_mvar:g} Mvar。名义规划采用 {JOINT_PQ_MODEL} 的分钟过渡和保持轨迹。",
        "储能电量": (
            (
                "按编排事件分别核对各台储能指定分钟末的电量。"
                if profile.storage_energy_events is not None
                else f"仅对已设置期末目标的储能按 {profile.study.terminal_energy_tolerance_mwh:g} MWh 容差核对。"
            )
            + "所有储能在整个仿真期间均受设备物理限值约束。"
        ),
    }


def execute_fleet(
    profile: FleetProfile,
    *,
    region: str,
    storage_enabled: bool,
    time_limit: float,
    sample_step_seconds: SamplingStepSeconds,
    stage: Callable[[str], None],
    progress: Callable[[int], None] | None,
    live: Callable[[dict[str, JsonValue]], None] | None,
    trace: ExecutionObserver | None,
    disturbance: DisturbanceSettings | None = None,
    quality_policy: ComputationQualityPolicy | None = None,
    request_snapshot: dict[str, JsonValue] | None = None,
    economic_objective: SingleEconomicObjective = "cost",
) -> FleetExecution:
    stage("preparing_case")
    labels = {item.id: item.name for item in profile.region.resources}
    recipe = profile.study.safe_start
    state, ports, network = prepare_interval_profile(
        profile.study,
        profile.region,
        time_limit=time_limit,
        storage_enabled=storage_enabled,
        energy_events=profile.storage_energy_events,
    )
    targets = ports.terminal_targets
    checkpoints: dict[int, dict[str, tuple[float, float]]] = {}
    for row in ports.inputs.storage_checkpoints:
        checkpoints.setdefault(row.minute, {})[row.storage_id] = (row.low_mwh, row.high_mwh)
    policy = single_execution_policy(
        quality_policy,
        sample_step_seconds=sample_step_seconds,
        disturbance=disturbance
        or (
            DisturbanceSettings()
            if recipe
            else DisturbanceSettings(load_fraction=0, renewable_fraction=0)
        ),
    ).model_copy(
        update={
            "single_execution_version": ports.domain.version,
            "update_minutes": profile.study.step_minutes,
            "horizon_minutes": (profile.study.rolling_horizon_intervals or profile.study.periods)
            * profile.study.step_minutes,
        }
    )
    bounded = _uses_forecast_bounds(profile, policy.second_inputs)
    sample_actual = _sample_actual(profile, bounded)
    availability = {d.id: d.available_mw for d in ports.inputs.renewables}
    if bounded:
        ports, state = disturbance_ports(ports, state, policy.second_inputs)
    domain = ports.domain.model_copy(update={"economic_objective": economic_objective})
    if economic_objective == "purchased_energy":
        study = profile.study
        if domain.research.forecast_interpolation == "linear":
            domain = domain.model_copy(update={
                "receiving_branches": metered_receiving_branches(
                    domain.network, network.branch_ids, study.daily_power_factor_lines,
                ),
            })
        domain = domain.model_copy(
            update={
                "research": domain.research.model_copy(
                    update={
                        "project_standby_exchange": True,
                        "preserve_idle_inventory": domain.research.forecast_interpolation == "linear",
                        "finite_backup_ac_bisections": 5,
                        "pace_finite_energy_return": True,
                        "finite_energy_return_schedule": "held_power",
                    }
                ),
                "economic_prices_cny_per_mwh": tuple(
                    price for price in study.purchase_price for _ in range(study.step_minutes)
                ),
                "economic_rates": CostRates(
                    curtailment_cny_per_mwh=0.0,
                    storage_throughput_cny_per_mwh=study.storage_throughput_cny_per_mwh,
                    loss_cny_per_mwh=0.0,
                ),
            }
        )
    rolling_feasibility_start = economic_objective == "purchased_energy"
    ports = replace(
        ports,
        domain=domain,
        transition=policy.reactive_planning,
        trace=trace,
        quality_policy=quality_policy,
        storage_modes={} if quality_policy or rolling_feasibility_start else None,
        rolling_feasibility_start=rolling_feasibility_start,
    )
    assumptions = _assumptions(profile, domain, policy)
    if profile.execution_events:
        assumptions["执行事件"] = (
            "从所设相对秒起改变实际输入，按结束秒恢复。原参考计划和声明预测边界不预先采用事件。"
        )
    forecast = display_forecast(profile, domain.network.buses)

    @lru_cache(maxsize=1)
    def external(step: int) -> ExternalCycle:
        return generate_external_cycle(
            forecast,
            domain.devices,
            domain.network.buses,
            step,
            policy=policy.second_inputs,
            availability_by_id=availability,
            execution_events=profile.execution_events,
            hold_baseline=domain.research.forecast_interpolation == "hold",
            record_closing_load=True,
        )

    def observe(step: int) -> SingleForecastEnvelope:
        if not sample_actual:
            return domain.forecasts[step]
        return observed_single_envelope(domain, external(step).samples[0])

    observation = observe(0)
    receiving_branches = (
        metered_receiving_branches(domain.network, network.branch_ids, profile.study.daily_power_factor_lines)
        if economic_objective == "purchased_energy" and profile.pcc_target is None
        and not profile.device_command_events and sample_actual and sample_step_seconds == 1
        and availability and domain.research.forecast_interpolation == "hold" and not profile.execution_events
        else ()
    )
    # Apply the same metering scope to the observed opening as to the finite
    # plan. Held forecasts still use their distinct two-sided switch proof.
    opening_domain = domain.model_copy(update={
        "receiving_branches": tuple(dict.fromkeys((*domain.receiving_branches, *receiving_branches))),
    })
    (state,), (startup,) = resolve_startup(
        (StartupRegion(profile.study, opening_domain, observation, state),), time_limit
    )
    if (
        startup.certified
        and sample_actual
        and policy.second_inputs.renewable_fraction > 0
        and profile.study.curve_interpolation == "hold"
        and profile.study.step_minutes > 1
        and not profile.execution_events
    ):
        ports = bind_opening_availability(
            ports, state, observation, policy.second_inputs, availability
        )
        domain = ports.domain
    standby = find_invariant_standby(domain, state) if startup.certified else None
    if standby is not None:
        domain = standby
        ports = replace(ports, domain=domain)
    initialization = startup_kind(startup)
    initial = fleet_initial_network(profile, network, domain, state, observation, startup)
    snapshot = encode_study_json(
        {
            "version": "single-input-snapshot-v1",
            "revision": profile.revision,
            "study": profile.study,
            "external_pcc_target": profile.pcc_target,
            "assumptions": assumptions,
            "execution_policy": policy,
            **({"request": request_snapshot} if request_snapshot is not None else {}),
            "planning_model_version": JOINT_PQ_MODEL,
            "primal_start": {
                "method": "fixed-storage-mode-conic-v1",
                **asdict(CONIC_START),
                "reference_objective": "feasibility",
                "rolling_objective": (
                    "feasibility"
                    if rolling_feasibility_start
                    else "dispatch"
                    if ports.storage_modes is not None
                    else None
                ),
            },
            **(
                {
                    "execution_events": [
                        event.model_dump(mode="json") for event in profile.execution_events
                    ]
                }
                if profile.execution_events
                else {}
            ),
            **(
                {
                    "storage_energy_events": [
                        event.model_dump(mode="json") for event in profile.energy_events()
                    ]
                }
                if profile.storage_energy_events is not None
                else {}
            ),
            "execution_inputs": {
                "domain": domain,
                "initial_state": state,
                "startup": startup,
            },
        }
    ).decode("utf-8")
    record = SingleInputRecord(
        recorded_at=datetime.now(timezone.utc).isoformat(),
        code_snapshot_phase="before_run",
        snapshot_scope="reference_and_execution",
        code_sha256=source_digest(),
        input_sha256=sha256(snapshot.encode("utf-8")).hexdigest(),
        input_snapshot_json=snapshot,
        dataset_sha256=profile.revision,
        execution_version=domain.version,
        runtime_versions=research_runtime(),
    )
    reference = None
    reference_network = ()
    planning_failure = ""
    reference_ac_assessed = False
    reference_quality: dict[str, tuple[OptimizationQuality, ...]] = {}
    rolling_quality: dict[int, OptimizationQuality] = {}
    if startup.certified:

        def remember_reserves(rows: tuple[IntervalNetworkReserve, ...]) -> None:
            nonlocal ports
            ports = replace(ports, certified_reserves=rows)

        stage("solving_optimized")
        try:
            reference, reference_network = ports.propose_with_network(
                0,
                state,
                source="reference",
                on_certified_reserves=remember_reserves,
            )
            reference_quality["optimized"] = reference.result.optimization_quality
        except UncertifiedIntervalPlan as error:
            planning_failure = str(error)
            reference_ac_assessed = error.ac_assessed
            if isinstance(error, AssessedIntervalPlanFailure):
                reference_quality["optimized"] = (error.quality,)
    stage("validating")

    if standby is None and reference is not None and reference.pq_witness is not None:
        domain = select_finite_backup(
            domain, state, reference.pq_witness, ports.inputs.storage_checkpoints
        )
    if (
        economic_objective == "purchased_energy"
        and startup.certified
        and profile.pcc_target is None
        and not profile.device_command_events
    ):
        if receiving_branches:
            try:
                domain = prefer_economic_finite_backup(
                    domain, state, solve_linear_dispatch,
                    receiving_branches=receiving_branches,
                    checkpoints_without_reference=ports.inputs.storage_checkpoints,
                )
            except ValueError as error:
                domain = domain.model_copy(update={"finite_backup": None})
                planning_failure = f"分线持续受电的有限购电计划未获证：{error}"
            else:
                try:
                    domain = prefer_feeder_active_backup(
                        domain, state, targets or profile.terminal_event_targets(),
                        solve_feeder_active_plan, solve_linear_dispatch,
                        solve_redispatch=solve_feeder_redispatch,
                    )
                except ValueError as error:
                    planning_failure = f"{planning_failure} 风光储联合备用未获证：{error}".strip()
        elif domain.finite_backup is not None:
            domain = prefer_economic_finite_backup(domain, state, solve_linear_dispatch)
        elif planning_failure:
            try:
                domain = build_linear_finite_backup(
                    domain,
                    state,
                    ports.inputs.storage_checkpoints,
                    solve_linear_dispatch,
                )
            except ValueError as error:
                planning_failure += f" 有限购电计划未获证：{error}"
    execution_ports = ports
    if profile.pcc_target is not None:
        execution_ports = replace(
            ports,
            inputs=replace(
                ports.inputs,
                pcc_target=IntervalPccTarget(
                    *profile.pcc_target, domain.p_band_mw, domain.q_band_mvar, periods=1
                ),
            ),
        )

    def propose(step: int, actual: DeviceState, end_minute: int) -> SingleEconomicProposal:
        if reference is None:
            raise ValueError(planning_failure or startup.reason)
        stop = end_minute // profile.study.step_minutes
        try:
            candidate = execution_ports.propose(step, actual, stop_period=stop)
        except AssessedIntervalPlanFailure as error:
            rolling_quality[step] = error.quality
            raise
        if candidate.result.optimization_quality:
            rolling_quality[step] = candidate.result.optimization_quality[-1]
        return candidate

    def publish(event: dict[str, JsonValue]) -> None:
        if live:
            if event["kind"] == "initial":
                event = {
                    **event,
                    "input_forecast": forecast.model_dump(mode="json"),
                    "input_record": record.model_dump(mode="json"),
                    "initial_network": initial.model_dump(mode="json"),
                    "initialization": initialization,
                    "profile_assumptions": dict[str, JsonValue](assumptions),
                    "resource_labels": dict[str, JsonValue](labels),
                    "storage_terminal_targets_mwh": dict[str, JsonValue](targets),
                }
            live(event)

    if profile.device_command_events:
        domain = domain.model_copy(
            update={
                "device_command_events": profile.device_command_events,
                "replan_on_command_release": True,
            }
        )
    initial_failure = startup.reason if not startup.certified else planning_failure
    if domain.finite_backup is not None and domain.finite_backup.source == "linear_ac_dispatch":
        initial_failure = ""
        domain = domain.model_copy(update={"record_pcc_commitments": True})
    renewable = (
        finite_purchase_renewable_policy(
            domain, forecast, availability, policy.second_inputs, solve_segmented_renewable,
        )
        if startup.certified and sample_actual and profile.pcc_target is None and not profile.execution_events
        else None
    )
    if renewable is not None:
        domain = domain.model_copy(update={"finite_purchase_dispatch": True})
    unified = run_unified_feedback(
        domain,
        state,
        total_steps=len(domain.forecasts),
        update_steps=profile.study.step_minutes,
        initial_failure=initial_failure,
        initial_target=profile.pcc_target
        or ((reference.target_p_mw, reference.target_q_mvar) if reference else (0.0, 0.0)),
        observe=observe,
        propose=RollingPlanner(
            policy.horizon_minutes,
            propose,
            latest_storage_deadline=max(checkpoints, default=0),
            reusable_reference=reference if profile.pcc_target is None else None,
        ),
        external=external if sample_actual else None,
        progress=progress,
        live=publish,
        trace=trace,
        sample_step_seconds=sample_step_seconds,
        external_pcc_target=profile.pcc_target,
        energy_checkpoints=checkpoints if domain.energy_task is None else None,
        reference_witness=reference.pq_witness if reference is not None else None,
        renewable_dispatch=renewable.dispatch if renewable is not None else None,
        renewable_revision=renewable.revise if renewable is not None else None,
    )
    last = unified.steps[-1].after if unified.steps else state
    if not isinstance(last, MultiDeviceState):
        raise ValueError("fleet execution returned a different storage state model")
    energy_tolerance = profile.study.terminal_energy_tolerance_mwh
    energy_met = all(
        abs(last.storage_energy_mwh[key] - value) <= energy_tolerance
        for key, value in targets.items()
    )
    event_outcomes: set[Literal["pending", "met", "missed"]] = set()
    if profile.storage_energy_events:
        completed_energy = completed_storage_energy(unified)
        event_outcomes = {event.assess(completed_energy)[1] for event in profile.energy_events()}
    passed = (
        event_outcomes <= {"met"}
        and unified.status == "passed"
        and unified.pcc_requirements_satisfied
        and energy_met
        and unified.hard_task.guarantee in ("maintained", "not_required")
        and unified.hard_task.outcome in ("met", "not_required")
    )
    violated = (
        "missed" in event_outcomes
        or unified.status == "assumption_violated"
        or unified.tracking_status == "violated"
        or unified.target_admission_status == "rejected"
        or unified.hard_task.outcome == "missed"
        or len(unified.steps) == len(domain.forecasts)
        and not energy_met
    )
    return FleetExecution(
        execution=SingleExecution(
            version="single-execution-v9",
            region=region,
            status="passed" if passed else "violated" if violated else "unknown",
            reason=unified.reason
            or unified.hard_task.reason
            or ("储能电量事件到期未达标。" if "missed" in event_outcomes else "")
            or (
                (
                    "储能分钟计划执行期间，外部 PCC 目标未获接纳证书。"
                    if unified.domain.storage_plan_scope and profile.pcc_target is not None
                    else "设备指令占用控制时段，剩余连续自动时段不足以建立 PCC 跟踪承诺。"
                    if not unified.expected_automatic_windows
                    else "滚动目标接纳证据不完整。"
                )
                if unified.target_admission_status == "not_assessed"
                else "存在未接纳的滚动目标。"
                if unified.target_admission_status == "rejected"
                else "周期末并网点跟踪超出声明误差带。"
                if unified.tracking_status == "violated"
                else ""
            ),
            storage_enabled=storage_enabled,
            policy=policy,
            initialization=initialization,
            initial_state=_checkpoint(domain, state, 0),
            last_completed_state=_checkpoint(domain, last, len(unified.steps)),
            initial_network=initial,
            total_minutes=len(domain.forecasts),
            completed_minutes=len(unified.steps),
            unified=unified,
            input_forecast=forecast,
            input_record=record,
            profile_assumptions=assumptions,
            resource_labels=labels,
            storage_terminal_targets_mwh=targets,
        ),
        reference=reference,
        network=network,
        reference_network=reference_network,
        reference_quality=reference_quality,
        rolling_quality=rolling_quality,
        reference_ac_assessed=reference_ac_assessed,
        reference_failure=planning_failure,
    )

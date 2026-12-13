"""Project joint fleet observations onto the existing cluster evidence contract."""

from collections.abc import Callable

from pydantic import JsonValue

from oilfield_energy.modules.power_flow.contracts import (
    ClusterPowerFactorPolicy,
    PowerInterval,
)
from oilfield_energy.modules.resources.contracts import DeviceState, MultiDeviceState
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import (
    FleetClusterFeedback,
    FleetClusterWindow,
    combined_status,
    verify_execution,
)
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterExecution,
    ClusterSafetyDomain,
    ClusterSafetyStep,
    ExecutionCheck,
    ExecutionPolicy,
    ExecutionStageName,
    RegionalExecution,
    RollingUpdate,
)
from oilfield_energy.workflows.research_case.contracts import SingleFleetProfile


def _middle(interval: PowerInterval) -> float:
    return (interval.low + interval.high) / 2


def fleet_execution_policy(
    domain: ClusterSafetyDomain, update_minutes: int, horizon: int, sampling: SecondInputPolicy,
    *, regional_offers: bool = False,
) -> ExecutionPolicy:
    method = "各区域独立 SCIP 报价，HiGHS 协调集群预算" if regional_offers else "联合分时段 SCIP 规划"
    return ExecutionPolicy(
        second_inputs=sampling,
        update_minutes=update_minutes,
        horizon_minutes=horizon,
        cluster_safety=domain.policy,
        cluster_power_factor=ClusterPowerFactorPolicy(domain.pf_target),
        source=f"{method}。按同一分钟的各区域负荷预测范围复核区域网络和集群并网点，计划成本按标称负荷计算。",
    )


def _pcc_sample(
    step: ClusterSafetyStep, index: int, window: FleetClusterWindow
) -> tuple[float, float, float | None, float | None] | None:
    if index >= len(step.simulation):
        return None
    network = step.simulation[index].network
    if not network:
        return None
    sample = network[-1]
    if sample.status != "certified" or sample.pcc_p_mw is None or sample.pcc_q_mvar is None:
        return None
    plan = window.regions[index] if window.regions and step.source == "economic" else None
    return (
        _middle(sample.pcc_p_mw),
        _middle(sample.pcc_q_mvar),
        plan.p_mw[0] if plan else None,
        plan.q_mvar[0] if plan else None,
    )


def _window_record(
    window: FleetClusterWindow,
    total: int,
    interval: int,
    horizon: int,
    economic_minutes: int,
    continuation: bool,
) -> RollingUpdate:
    start = window.start_minute
    end = min(total, start + interval)
    planned_end = (
        int(window.regions[0].time_minutes[-1]) + interval if window.regions else start + horizon
    )
    return RollingUpdate(
        start_minute=start,
        end_minute=end,
        horizon_end_minute=total if start == 0 else min(total, planned_end),
        adopted=economic_minutes > 0,
        continuation_available=continuation,
        status="passed" if economic_minutes == end - start else "unknown",
        reason=window.failure,
        p_target_mw={r.region: r.p_mw for r in window.regions},
        q_target_mvar={r.region: r.q_mvar for r in window.regions},
        network_objectives=window.regions[0].joint_network_objectives if window.regions else None,
        optimization_quality=(
            {"cluster": (window.failed_quality,)}
            if window.failed_quality
            else {
                r.region: r.optimization_quality for r in window.regions if r.optimization_quality
            }
        ),
    )


def _tracking_check(
    axis: str,
    samples: list[tuple[int, PowerInterval, float]],
    complete: bool,
    limit: float,
    tolerance: float,
    unit: str,
) -> ExecutionCheck:
    # With a non-point AC enclosure a midpoint alone cannot prove either outcome.
    status = "passed" if complete and samples else "unknown"
    worst = None
    minute = None
    for at, interval, target in samples:
        high = max(abs(interval.low - target), abs(interval.high - target))
        low = max(interval.low - target, target - interval.high, 0.0)
        if low > limit + tolerance:
            status = "violated"
        elif high > limit + tolerance and status == "passed":
            status = "unknown"
        if worst is None or high > worst:
            worst, minute = high, at
    reason = f"共核对 {len(samples)} 个有经济目标的完成节点。"
    if minute is not None:
        reason += f"第 {minute} 分钟的并网点误差上界最大。"
    return ExecutionCheck(
        code=f"{axis}_TRACKING",
        label=f"经济目标 {axis} 跟踪",
        status=status,
        actual=worst,
        limit=limit,
        unit=unit,
        reason=reason,
    )


class FleetLiveEvidence:
    """Publish decisions when known and feedback only after the controller commits."""

    def __init__(
        self,
        publish: Callable[[dict[str, JsonValue]], None],
        names: tuple[str, ...],
        total: int,
        interval: int,
        horizon: int,
        sampling: SecondInputPolicy,
        *,
        regional_offers: bool = False,
    ):
        self.publish = publish
        self.names = names
        self.total = total
        self.interval = interval
        self.horizon = horizon
        self.sampling = sampling
        self.regional_offers = regional_offers
        self.window: FleetClusterWindow | None = None
        self.economic_minutes = 0

    def initial(self, domain: ClusterSafetyDomain) -> None:
        policy = fleet_execution_policy(
            domain, self.interval, self.horizon, self.sampling, regional_offers=self.regional_offers,
        )
        self.publish(
            {
                "kind": "cluster_initial",
                "algorithm_version": "fleet-joint-interval-v1",
                "total": self.total,
                "domain": domain.model_dump(mode="json"),
                "policy": policy.model_dump(mode="json"),
                "observations": [],
                "tasks": [],
            }
        )

    def window_record(self, window: FleetClusterWindow) -> None:
        self.window = window
        self.economic_minutes = 0
        self.publish_window(window)

    def publish_window(self, window: FleetClusterWindow) -> None:
        record = _window_record(
            window, self.total, self.interval, self.horizon, self.economic_minutes, True
        )
        self.publish(
            {
                "kind": "cluster_window",
                "window": record.model_dump(mode="json"),
                "observations": [],
                "tasks": [],
            }
        )

    def cycle(self, step: ClusterSafetyStep) -> None:
        assert self.window is not None
        if step.source == "economic":
            self.economic_minutes += 1
            if self.economic_minutes == 1 or step.minute + 1 == min(
                self.total, self.window.start_minute + self.interval
            ):
                self.publish_window(self.window)
        samples = {}
        for i, name in enumerate(self.names):
            sample = _pcc_sample(step, i, self.window)
            if sample is not None:
                samples[name] = list(sample)
        self.publish(
            {
                "kind": "cluster_cycle",
                "minute": step.minute + 1,
                "pcc": samples,
                "step": step.model_dump(mode="json"),
                "tasks": [],
            }
        )


def _minute_evidence(
    feedback: FleetClusterFeedback,
    update_minutes: int,
    studies: dict[str, SingleFleetProfile],
    policy: ExecutionPolicy,
) -> tuple[RegionalExecution, ...]:
    safety = feedback.safety
    total = len(safety.domain.regions[0].forecasts)
    rows: list[RegionalExecution] = []
    for i, region in enumerate(safety.domain.regions):
        p: list[float] = []
        q: list[float] = []
        recorded: list[float] = []
        states: list[DeviceState] = []
        p_targets: list[float | None] = []
        q_targets: list[float | None] = []
        p_bounds: list[tuple[int, PowerInterval, float]] = []
        q_bounds: list[tuple[int, PowerInterval, float]] = []
        for step in safety.steps:
            window = feedback.windows[step.minute // update_minutes]
            sample = _pcc_sample(step, i, window)
            if sample is None:
                break
            actual_p, actual_q, target_p, target_q = sample
            p.append(actual_p)
            q.append(actual_q)
            recorded.append(float(step.minute + 1))
            states.append(step.after[i])
            p_targets.append(target_p)
            q_targets.append(target_q)
            endpoint = step.simulation[i].network[-1]
            if target_p is not None and endpoint.pcc_p_mw is not None:
                p_bounds.append((step.minute + 1, endpoint.pcc_p_mw, target_p))
            if target_q is not None and endpoint.pcc_q_mvar is not None:
                q_bounds.append((step.minute + 1, endpoint.pcc_q_mvar, target_q))
        complete = len(recorded) == total and not safety.failure
        ids = tuple(r.resource_id for r in region.devices.resources)
        initial = region.initial
        assert isinstance(initial, MultiDeviceState)
        battery_states = tuple(s for s in states if isinstance(s, MultiDeviceState))
        targets_known = all(target is not None for target in p_targets + q_targets)
        stores = tuple(
            j for j, item in enumerate(region.devices.resources) if item.kind == "storage"
        )
        checks = [
            ExecutionCheck(
                code="CLUSTER_INTERVAL_SAFETY",
                label="执行轨迹与联合 PCC 限值",
                status="passed" if complete else "unknown",
                actual=len(recorded),
                limit=total,
                unit="min",
                reason=safety.failure,
            )
        ]
        if not targets_known:
            checks.append(
                ExecutionCheck(
                    code="ECONOMIC_TRACKING",
                    label="经济目标采用",
                    status="unknown",
                    reason=(
                        "编排设备指令周期单独记录回执，经济跟踪目标仅用于自动经济执行周期。"
                        if any(step.source == "scheduled_command" for step in safety.steps)
                        else "部分分钟采用后备指令，缺少经济跟踪目标。"
                    ),
                )
            )
        checks.extend(
            (
                _tracking_check(
                    "P",
                    p_bounds,
                    complete and targets_known,
                    policy.p_tracking_tolerance_mw,
                    policy.numerical_tolerance,
                    "MW",
                ),
                _tracking_check(
                    "Q",
                    q_bounds,
                    complete and targets_known,
                    policy.q_tracking_tolerance_mvar,
                    policy.numerical_tolerance,
                    "Mvar",
                ),
            )
        )
        study = studies[region.region]
        for device in study.storage:
            if device.terminal_mwh is None or device.id not in initial.storage_energy_mwh:
                continue
            error = (
                abs(battery_states[-1].storage_energy_mwh[device.id] - device.terminal_mwh)
                if complete
                else None
            )
            tolerance = study.terminal_energy_tolerance_mwh
            checks.append(
                ExecutionCheck(
                    code=f"STORAGE_TERMINAL_ENERGY:{device.id}",
                    label=f"{device.id} 期末电量偏差",
                    status="unknown"
                    if error is None
                    else "passed"
                    if error <= tolerance
                    else "violated",
                    actual=error,
                    limit=tolerance,
                    unit="MWh",
                    reason=f"声明的期末目标为 {device.terminal_mwh:g} MWh。",
                )
            )
        rows.append(
            RegionalExecution(
                region=region.region,
                reason=safety.failure,
                status=combined_status([check.status for check in checks]),
                time_minutes=tuple(recorded),
                p_mw=tuple(p),
                q_mvar=tuple(q),
                p_target_mw=tuple(v for v in p_targets if v is not None) if targets_known else (),
                q_target_mvar=tuple(v for v in q_targets if v is not None) if targets_known else (),
                p_target_samples_mw=tuple(p_targets),
                q_target_samples_mvar=tuple(q_targets),
                storage_power_mw=tuple(sum(s.p_mw[j] for j in stores) for s in states),
                resource_p_mw={key: tuple(s.p_mw[j] for s in states) for j, key in enumerate(ids)},
                resource_q_mvar={
                    key: tuple(s.q_mvar[j] for s in states) for j, key in enumerate(ids)
                },
                storage_energy_by_id_mwh={
                    key: (value, *(s.storage_energy_mwh[key] for s in battery_states))
                    for key, value in initial.storage_energy_mwh.items()
                },
                checks=tuple(checks),
            )
        )
    return tuple(rows)


def report_cluster_fleet(
    feedback: FleetClusterFeedback,
    *,
    update_minutes: int,
    storage_enabled: bool,
    sampling: SecondInputPolicy,
    revision: str,
    studies: dict[str, SingleFleetProfile],
    rolling_horizon_intervals: int | None = None,
    regional_offers: bool = False,
) -> ClusterExecution:
    safety = feedback.safety
    domain = safety.domain
    names = tuple(r.region for r in domain.regions)
    total = len(domain.regions[0].forecasts)
    windows = feedback.windows
    horizon = (rolling_horizon_intervals or total // update_minutes) * update_minutes
    policy = fleet_execution_policy(domain, update_minutes, horizon, sampling, regional_offers=regional_offers)
    if not windows:
        return ClusterExecution(
            algorithm_version="fleet-joint-interval-v1",
            status="unknown",
            storage_enabled=storage_enabled,
            policy=policy,
            dataset_sha256=revision,
            stages=(),
            safety=safety,
        )
    checks = _minute_evidence(feedback, update_minutes, studies, policy)
    economic_minutes = tuple(
        sum(
            step.source == "economic"
            for step in safety.steps[w.start_minute : w.start_minute + update_minutes]
        )
        for w in windows
    )
    planned = [w for w in windows if w.regions]

    def intraday_region(i: int, name: str) -> RegionalExecution:
        assessments = (
            ExecutionCheck(
                code="JOINT_INTERVAL_AC",
                label="滚动计划逐分钟独立交流复核",
                status="passed" if len(planned) == len(windows) else "unknown",
            ),
            *(
                check
                for window in planned
                for check in window.regions[i].checks
                if check.code
                in {
                    "FORECAST_AC",
                    "JOINT_FORECAST_AC",
                    "FORECAST_REPLAN",
                    "CLUSTER_VOLTAGE_OBJECTIVE_BUDGET",
                }
            ),
            *(
                ExecutionCheck(
                    code="WINDOW_OPTIMIZATION_QUALITY",
                    label=f"第 {window.start_minute} 分钟窗口求解质量",
                    status="passed" if quality.status == "satisfied" else "unknown",
                    actual=quality.attempts[quality.selected_attempt - 1].relative_gap,
                    limit=quality.target_relative_gap,
                    reason=quality.status,
                )
                for window in planned
                for quality in window.regions[i].optimization_quality
            ),
        )
        return RegionalExecution(
            region=name,
            status=combined_status([item.status for item in assessments]),
            time_minutes=tuple(float(w.start_minute) for w in planned),
            p_mw=tuple(w.regions[i].p_mw[0] for w in planned),
            q_mvar=tuple(w.regions[i].q_mvar[0] for w in planned),
            p_target_mw=tuple(w.regions[i].p_mw[0] for w in planned),
            q_target_mvar=tuple(w.regions[i].q_mvar[0] for w in planned),
            storage_power_mw=tuple(w.regions[i].storage_power_mw[0] for w in planned),
            checks=assessments,
        )

    def stage(which: ExecutionStageName) -> tuple[RegionalExecution, ...]:
        if which == "day_ahead":
            return windows[0].regions
        if which == "intraday":
            return tuple(intraday_region(i, name) for i, name in enumerate(names))
        return checks

    execution = verify_execution(
        names=names,
        limit_mw=domain.import_limit_mw,
        converged=True,
        storage_enabled=storage_enabled,
        policy=policy,
        dataset_sha256=revision,
        run_stage=stage,
        progress=lambda _: None,
    )
    return execution.model_copy(
        update={
            "algorithm_version": "fleet-joint-interval-v1",
            "safety": safety,
            "rolling_updates": tuple(
                _window_record(
                    w, total, update_minutes, horizon, used, safety.initial_continuation is not None
                )
                for w, used in zip(windows, economic_minutes, strict=True)
            ),
        }
    )

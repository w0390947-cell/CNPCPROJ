"""Meter completed execution using the same left-hand sampling convention as local rules."""

from collections.abc import Callable, Iterable, Sequence
from functools import lru_cache
from itertools import repeat
from math import fsum, isfinite

from oilfield_energy.modules.power_flow.api import (
    DailyLineMeter,
    ExecutionNetworkMonitor,
    radial_point_observation,
)
from oilfield_energy.modules.power_flow.contracts import (
    ACPointObservation,
    ExecutionNetworkFinding,
    RadialEnvelope,
)
from oilfield_energy.modules.resources.contracts import (
    DeviceModel,
    DeviceTrace,
    RenewableHeldMinuteTrace,
)
from oilfield_energy.modules.studies.api import sampled_energy_mwh
from oilfield_energy.modules.studies.contracts import ExternalCycle

from .contracts import SingleExecution
from .contracts_billing import ExecutionBill, ExecutionCharges
from .contracts_unified import UnifiedStep
from .network_audit import first_noncertification


def execution_bill(
    requested: int,
    completed: int,
    charges: Iterable[ExecutionCharges],
    *,
    first_gap: int | None = None,
    issue: str | None = None,
    comparison_inputs: str | None = None,
) -> ExecutionBill:
    rows = tuple(charges)
    metered = (
        ExecutionCharges(
            purchased_mwh=fsum(r.purchased_mwh for r in rows),
            purchase_cost_cny=fsum(r.purchase_cost_cny for r in rows),
            throughput_cost_cny=fsum(r.throughput_cost_cny for r in rows),
        )
        if rows
        else None
    )
    return ExecutionBill(
        requested_minutes=requested,
        completed_minutes=completed,
        metered_minutes=len(rows),
        metered_charges=metered,
        full_period_cost_cny=metered.total_cny
        if metered and len(rows) == requested
        else None,
        first_unmetered_minute=first_gap,
        metering_issue=issue,
        comparison_input_sha256=comparison_inputs,
    )


def _meter_minute(
    row: UnifiedStep,
    buses: tuple[str, ...],
    coordinates: tuple[int, ...],
    storage: tuple[int, ...],
    observe: Callable[[tuple[float, ...], tuple[float, ...]], ACPointObservation],
    price: float,
    throughput_rate: float,
    line_meter: DailyLineMeter | None,
    network_monitor: ExecutionNetworkMonitor | None,
) -> ExecutionCharges:
    trace = row.simulation
    if (
        trace is None
        or trace.start_seconds != row.step * 60
        or trace.device.duration_seconds != 60
    ):
        raise ValueError("缺少完整的分钟设备采样记录")
    external = trace.external
    samples = trace.device.samples
    if external is None:
        loads = {load.bus: load for load in row.observed.loads}
        if set(loads) != set(buses) or any(
            load.p_mw.low != load.p_mw.high or load.q_mvar.low != load.q_mvar.high
            for load in loads.values()
        ):
            raise ValueError("负荷仅有预测范围，缺少确定的运行点")
        held = (
            tuple(loads[bus].p_mw.low for bus in buses),
            tuple(loads[bus].q_mvar.low for bus in buses),
        )
        load_samples = repeat(held, len(samples) - 1)
    else:
        load_samples = ((s.load_p_mw, s.load_q_mvar) for s in external.samples[:-1])
    return _meter_samples(
        row.step,
        trace.device,
        load_samples,
        coordinates,
        storage,
        observe,
        price,
        throughput_rate,
        line_meter,
        network_monitor,
    )


def meter_external_minute(
    network: RadialEnvelope,
    devices: DeviceModel,
    external: ExternalCycle,
    trace: DeviceTrace | RenewableHeldMinuteTrace,
    price: float,
    throughput_rate: float,
    *,
    line_meter: DailyLineMeter | None = None,
    network_monitor: ExecutionNetworkMonitor | None = None,
) -> ExecutionCharges:
    """Meter a minute of physical samples without implying a safety certificate."""
    minute, second = divmod(external.start_second, 60)
    if (
        second
        or external.bus_ids != network.buses
        or external.resource_ids != tuple(resource.resource_id for resource in devices.resources)
        or trace.duration_seconds != 60
        or trace.step_seconds != external.policy.step_seconds
        or (isinstance(trace, RenewableHeldMinuteTrace) and trace.resource_ids != external.resource_ids)
    ):
        raise ValueError("external loads and device samples must share a network and minute clock")
    coordinates = tuple(network.buses.index(resource.bus) for resource in devices.resources)
    storage = tuple(i for i, resource in enumerate(devices.resources) if resource.kind == "storage")

    def observe(p: tuple[float, ...], q: tuple[float, ...]) -> ACPointObservation:
        return radial_point_observation(network, p, q, branch_powers=line_meter is not None)

    load_samples = ((sample.load_p_mw, sample.load_q_mvar) for sample in external.samples[:-1])
    return _meter_samples(
        minute,
        trace,
        load_samples,
        coordinates,
        storage,
        observe,
        price,
        throughput_rate,
        line_meter,
        network_monitor,
    )


def _meter_samples(
    minute: int,
    trace: DeviceTrace | RenewableHeldMinuteTrace,
    load_samples: Iterable[tuple[tuple[float, ...], tuple[float, ...]]],
    coordinates: tuple[int, ...],
    storage: tuple[int, ...],
    observe: Callable[[tuple[float, ...], tuple[float, ...]], ACPointObservation],
    price: float,
    throughput_rate: float,
    line_meter: DailyLineMeter | None,
    network_monitor: ExecutionNetworkMonitor | None,
) -> ExecutionCharges:
    samples = trace.samples
    purchased: list[float] = []
    throughput: list[float] = []
    observations: list[tuple[ACPointObservation, float]] = []
    for left, right, (load_p, load_q) in zip(
        samples[:-1], samples[1:], load_samples, strict=True
    ):
        p, q = list(load_p), list(load_q)
        for bus, active, reactive in zip(
            coordinates, left.state.p_mw, left.state.q_mvar, strict=True
        ):
            p[bus] -= active
            q[bus] -= reactive
        try:
            flow = observe(tuple(p), tuple(q))
            mw = flow.pcc_p_mw
            if not isfinite(mw):
                raise ValueError("并网点受电功率无法核算")
            if network_monitor is not None:
                network_monitor.record(minute, left.elapsed_seconds, flow)
        except (ValueError, ArithmeticError) as error:
            if network_monitor is not None:
                network_monitor.record_gap(ExecutionNetworkFinding(
                    minute=minute, sample_second=left.elapsed_seconds,
                    reason=str(error) or "无法取得实际交流运行点",
                ))
            raise
        hours = (right.elapsed_seconds - left.elapsed_seconds) / 3600
        if line_meter is not None:
            observations.append((flow, hours))
        imported, cycled = sampled_energy_mwh(
            mw, (left.state.p_mw[j] for j in storage), hours
        )
        purchased.append(imported)
        throughput.append(cycled)
    energy = fsum(purchased)
    if network_monitor is not None:
        network_monitor.finish_minute(minute)
    if line_meter is not None:
        line_meter.record(minute, observations)
    return ExecutionCharges(
        purchased_mwh=energy,
        purchase_cost_cny=energy * price,
        throughput_cost_cny=fsum(throughput) * throughput_rate,
    )


def optimized_execution_bill(
    execution: SingleExecution,
    prices: Sequence[float],
    period_minutes: int,
    throughput_rate: float,
    comparison_inputs: str | None = None,
    *,
    line_meter: DailyLineMeter | None = None,
    network_monitor: ExecutionNetworkMonitor | None = None,
) -> ExecutionBill:
    unified = execution.unified
    charges: list[ExecutionCharges] = []
    first_gap, issue = None, None
    if unified is not None:
        network = unified.domain.network
        resources = unified.domain.devices.resources
        coordinates = tuple(network.buses.index(r.bus) for r in resources)
        storage = tuple(i for i, r in enumerate(resources) if r.kind == "storage")

        @lru_cache(maxsize=64)
        def observe(p: tuple[float, ...], q: tuple[float, ...]) -> ACPointObservation:
            return radial_point_observation(network, p, q, branch_powers=line_meter is not None)

        for row in unified.steps:
            if network_monitor is not None and (finding := first_noncertification(row)) is not None:
                network_monitor.record_noncertification(finding)
            try:
                charges.append(
                    _meter_minute(
                        row,
                        network.buses,
                        coordinates,
                        storage,
                        observe,
                        prices[row.step // period_minutes],
                        throughput_rate,
                        line_meter,
                        network_monitor,
                    )
                )
            except (ValueError, ArithmeticError) as exc:
                if network_monitor is not None and row.step not in network_monitor.complete:
                    network_monitor.record_gap(ExecutionNetworkFinding(
                        minute=row.step, reason=str(exc) or "缺少实际交流运行点",
                    ))
                if first_gap is None:
                    first_gap, issue = row.step, str(exc) or "无法取得计费所需的点潮流"
    elif execution.completed_minutes:
        first_gap, issue = 0, "缺少分钟执行记录"
    return execution_bill(
        execution.total_minutes,
        execution.completed_minutes,
        charges,
        first_gap=first_gap,
        issue=issue,
        comparison_inputs=comparison_inputs,
    )

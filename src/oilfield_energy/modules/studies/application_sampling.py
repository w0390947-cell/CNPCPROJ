"""Offline execution under held or native-second inputs and quasi-static AC."""

from fractions import Fraction as F
from collections.abc import Iterable

from oilfield_energy.kernel.enclosures import lower, upper
from oilfield_energy.modules.power_flow.api import certify_ac_box, refine_ac_balance_certificate
from oilfield_energy.modules.power_flow.contracts import ACBoxCertificate, PowerInterval, RadialEnvelope
from oilfield_energy.modules.resources.api import (
    sample_device_path,
    execute_available_path,
)
from oilfield_energy.modules.resources.contracts import (
    TubeCommand,
    DeviceModel,
    DeviceState,
    MultiDeviceModel,
)

from .contracts_external import ExternalCycle, ExternalLoad
from .contracts_sampling import ExecutionTrace, SampledNetworkMetrics


def sampled_energy_mwh(pcc_mw: float, storage_mw: Iterable[float], hours: float) -> tuple[float, float]:
    """Gross imported energy and AC storage throughput over one metering interval."""
    return max(0.0, pcc_mw) * hours, sum(abs(power) for power in storage_mw) * hours


def _axis_total(axis: tuple[PowerInterval, ...]) -> PowerInterval:
    return PowerInterval(
        low=lower(sum((F(bound.low) for bound in axis), F(0))),
        high=upper(sum((F(bound.high) for bound in axis), F(0))),
    )


def _net_axis(
    buses: tuple[str, ...], model: DeviceModel, loads: tuple[PowerInterval, ...], powers: tuple[float, ...],
) -> tuple[PowerInterval, ...]:
    generation = dict.fromkeys(buses, F(0))
    for resource, power in zip(model.resources, powers, strict=True):
        generation[resource.bus] += F(power)
    return tuple(
        PowerInterval(low=lower(F(load.low) - generation[bus]), high=upper(F(load.high) - generation[bus]))
        for bus, load in zip(buses, loads, strict=True)
    )


def _point_load(load: ExternalLoad) -> tuple[tuple[PowerInterval, ...], tuple[PowerInterval, ...]]:
    return (
        tuple(PowerInterval(low=x, high=x) for x in load.load_p_mw),
        tuple(PowerInterval(low=x, high=x) for x in load.load_q_mvar),
    )


def _metrics(certificate: ACBoxCertificate, elapsed: float) -> SampledNetworkMetrics:
    return SampledNetworkMetrics(
        elapsed_seconds=elapsed, status="certified" if certificate.certified else "unproven",
        reason=certificate.reason, pcc_p_mw=certificate.pcc_p_mw, pcc_q_mvar=certificate.pcc_q_mvar,
        voltage_bounds_pu=certificate.voltage_bounds, branch_mva_upper=certificate.branch_mva_upper,
    )


def simulate_execution_path(
    model: DeviceModel,
    initial: DeviceState,
    command: TubeCommand,
    network: RadialEnvelope,
    load_p_mw: tuple[PowerInterval, ...],
    load_q_mvar: tuple[PowerInterval, ...],
    *,
    start_seconds: float,
    context_id: str,
    step_seconds: float | None = None,
    external: ExternalCycle | None = None,
) -> ExecutionTrace:
    """Execute declared physics; bounded loads remain bounds, never midpoints.

    Native inputs also require AC certificates over each declared linear sampling interval.
    Non-certification is retained as unknown evidence, never converted to zero.
    """
    if (
        len(load_p_mw) != len(network.buses)
        or len(load_q_mvar) != len(network.buses)
        or any(r.bus not in network.buses for r in model.resources)
    ):
        raise ValueError("execution sampling bus axes differ")
    if external is not None and (
        (step_seconds is not None and step_seconds != external.policy.step_seconds)
        or external.start_second != start_seconds
        or external.bus_ids != network.buses
        or external.resource_ids != tuple(r.resource_id for r in model.resources)
        or tuple(x.low for x in load_p_mw) != external.samples[0].load_p_mw
        or tuple(x.low for x in load_q_mvar) != external.samples[0].load_q_mvar
        or any(x.low != x.high for x in load_p_mw + load_q_mvar)
    ):
        raise ValueError("external inputs differ from control observation or clock")
    path = (
        sample_device_path(model, initial, command, step_seconds=1.0 if step_seconds is None else step_seconds)
        if external is None
        else execute_available_path(
            model, initial, command, tuple(s.available_mw for s in external.samples),
            step_seconds=external.policy.step_seconds,
        )
    )
    preserve_balance = external is not None and isinstance(model, MultiDeviceModel)

    def point(state: DeviceState, p_load: tuple[PowerInterval, ...], q_load: tuple[PowerInterval, ...]):
        axes = (
            _net_axis(network.buses, model, p_load, state.p_mw),
            _net_axis(network.buses, model, q_load, state.q_mvar),
        )
        certificate = certify_ac_box(network, *axes)
        totals = (_axis_total(axes[0]), _axis_total(axes[1])) if preserve_balance else None
        if totals is not None:
            certificate = refine_ac_balance_certificate(network, certificate, *totals)
        return axes, totals, certificate

    metrics: list[SampledNetworkMetrics] = []
    intervals: list[bool] = []
    interval_metrics: list[SampledNetworkMetrics] = []
    failure = ""
    previous_axes = None
    previous_totals: tuple[PowerInterval, PowerInterval] | None = None
    closing_network = None
    for sample_index, sample in enumerate(path.samples):
        if external is not None:
            load_p_mw, load_q_mvar = _point_load(external.samples[sample_index])
        axes, totals, certificate = point(sample.state, load_p_mw, load_q_mvar)
        metrics.append(_metrics(certificate, sample.elapsed_seconds))
        if external is not None and external.closing_load is not None and sample_index == len(path.samples) - 1:
            # Safety includes the opening point above. The preceding interval
            # ends with its own load and the device state at this exact second.
            axes, totals, closing = point(sample.state, *_point_load(external.closing_load))
            closing_network = _metrics(closing, sample.elapsed_seconds)
            if not closing.certified and not failure:
                failure = f"closing sample at {sample.elapsed_seconds}s: {closing.reason}"
        if external is not None and previous_axes is not None:
            hulls = [
                tuple(
                    PowerInterval(low=min(a.low, b.low), high=max(a.high, b.high))
                    for a, b in zip(old, new, strict=True)
                )
                for old, new in zip(previous_axes, axes, strict=True)
            ]
            interval = certify_ac_box(network, hulls[0], hulls[1])
            if totals is not None and previous_totals is not None:
                # All nodal injections share the same interpolation fraction.
                # The aggregate lies between endpoint totals, even when power
                # moves in opposite directions on different buses.
                p_total, q_total = (
                    PowerInterval(low=min(a.low, b.low), high=max(a.high, b.high))
                    for a, b in zip(previous_totals, totals, strict=True)
                )
                interval = refine_ac_balance_certificate(network, interval, p_total, q_total)
            intervals.append(interval.certified)
            interval_metrics.append(_metrics(interval, sample.elapsed_seconds))
            if not interval.certified and not failure:
                failure = (
                    f"interval ending at {sample.elapsed_seconds}s: {interval.reason}"
                )
        previous_axes = axes
        previous_totals = totals
        if not certificate.certified and not failure:
            failure = f"sample at {sample.elapsed_seconds}s: {certificate.reason}"
    return ExecutionTrace(
        version="linear-subcycle-v1" if external is None else external.trace_version,
        disturbance="control_cycle_zero_order_hold"
        if external is None
        else external.disturbance,
        external=external,
        failure=failure if external is not None else "",
        interval_certified=tuple(intervals),
        interval_network=tuple(interval_metrics),
        context_id=context_id,
        start_seconds=start_seconds,
        device=path,
        network=tuple(metrics),
        closing_network=closing_network,
    )

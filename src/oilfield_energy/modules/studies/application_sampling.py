"""Offline execution under held or native-second inputs and quasi-static AC."""

from collections.abc import Iterable
from dataclasses import dataclass
from fractions import Fraction as F

from oilfield_energy.kernel.enclosures import lower, upper
from oilfield_energy.modules.power_flow.api import (
    certify_ac_box,
    certify_sampled_ac_window,
    receiving_active_lower_bounds,
    refine_ac_balance_certificate,
)
from oilfield_energy.modules.power_flow.contracts import (
    ACBoxCertificate,
    PowerInterval,
    RadialEnvelope,
)
from oilfield_energy.modules.resources.api import (
    execute_available_path,
    sample_device_path,
)
from oilfield_energy.modules.resources.contracts import (
    DeviceModel,
    DeviceSample,
    DeviceState,
    MultiDeviceModel,
    RenewableHeldMinuteTrace,
    TubeCommand,
)

from .contracts_external import ExternalCycle, ExternalLoad
from .contracts_sampling import (
    ExecutionTrace,
    RenewableHeldNetworkEvidence,
    SampledNetworkMetrics,
)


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
    receiving_branches: tuple[int, ...] = (),
    group_native_ac: bool = False,
    parent_receiving_branches: tuple[int, ...] = (),
) -> ExecutionTrace:
    """Execute declared physics; bounded loads remain bounds, never midpoints.

    Native inputs also require AC certificates over each declared linear sampling interval.
    Non-certification is retained as unknown evidence, never converted to zero.
    """
    _validate_sampling_axes(model, network, load_p_mw, load_q_mvar, start_seconds, step_seconds, external)
    receiving_branches = receiving_branches + parent_receiving_branches
    if receiving_branches and (
        external is None or len(set(receiving_branches)) != len(receiving_branches)
        or any(not 0 <= branch < len(network.branches) for branch in receiving_branches)
    ):
        raise ValueError("observed receiving checks require native inputs and distinct in-service branches")
    path = (
        sample_device_path(model, initial, command, step_seconds=1.0 if step_seconds is None else step_seconds)
        if external is None
        else execute_available_path(
            model, initial, command, tuple(s.available_mw for s in external.samples),
            step_seconds=external.policy.step_seconds,
        )
    )
    assessment = None
    if group_native_ac and external is not None and external.policy.step_seconds == 1:
        assessment = _group_native_network(
            model, network, path.samples, external, receiving_branches, parent_receiving_branches,
        )
    assessment = assessment or _assess_sampled_network(
        model, network, path.samples, load_p_mw, load_q_mvar, external,
        receiving_branches=receiving_branches, parents=parent_receiving_branches,
    )
    return ExecutionTrace(
        version="linear-subcycle-v1" if external is None else external.trace_version,
        disturbance="control_cycle_zero_order_hold"
        if external is None
        else external.disturbance,
        external=external,
        failure=assessment.failure if external is not None else "",
        interval_certified=assessment.intervals,
        interval_network=assessment.interval_metrics,
        context_id=context_id,
        start_seconds=start_seconds,
        device=path,
        network=assessment.metrics,
        closing_network=assessment.closing,
        feeder_receiving_lower_mw=assessment.feeder_minima if receiving_branches else None,
        parent_receiving_branches=parent_receiving_branches,
    )


@dataclass(frozen=True)
class _SampledNetworkAssessment:
    metrics: tuple[SampledNetworkMetrics, ...]
    interval_metrics: tuple[SampledNetworkMetrics, ...]
    intervals: tuple[bool, ...]
    closing: SampledNetworkMetrics | None
    feeder_minima: dict[int, float]
    failure: str


def _group_native_network(
    model: DeviceModel, network: RadialEnvelope, samples: tuple[DeviceSample, ...],
    external: ExternalCycle, receiving: tuple[int, ...], parents: tuple[int, ...] = (),
) -> _SampledNetworkAssessment | None:
    """Enclose every native segment, retaining exact clocks and both sides of load switches.

    The interior metrics are conservative enclosures, never billing samples.
    If the box is too wide, defer to the ordinary point and segment proofs.
    """
    if tuple(s.elapsed_seconds for s in samples) != tuple(range(61)):
        return None

    def net(state: DeviceState, load: ExternalLoad) -> tuple[tuple[PowerInterval, ...], tuple[PowerInterval, ...]]:
        p, q = _point_load(load)
        return _net_axis(network.buses, model, p, state.p_mw), _net_axis(network.buses, model, q, state.q_mvar)

    rows = [net(s.state, load) for s, load in zip(samples, external.samples, strict=True)]
    opening = rows[-1]
    if external.closing_load is not None:
        rows[-1] = net(samples[-1].state, external.closing_load)
    minima: dict[int, float] = {}

    def accepted(proof: ACBoxCertificate, p: tuple[PowerInterval, ...]) -> bool:
        if not proof.certified:
            return False
        if receiving:
            bounds = receiving_active_lower_bounds(
                network, p, p, proof.branch_current_pu_bounds, parent_terminals=parents,
            )
            for index in receiving:
                if bounds[index] < 0:
                    return False
                minima[index] = min(minima.get(index, bounds[index]), bounds[index])
        return True

    ends: list[SampledNetworkMetrics] = []
    for elapsed, (p, q) in ((0, rows[0]), (60, opening), (60, rows[-1])):
        if len(ends) == 2 and external.closing_load is None:
            break
        point = certify_ac_box(network, p, q)
        if isinstance(model, MultiDeviceModel):
            point = refine_ac_balance_certificate(network, point, _axis_total(p), _axis_total(q))
        if not accepted(point, p):
            return None
        ends.append(_metrics(point, elapsed))
    intervals: list[SampledNetworkMetrics] = []
    for start in (0, 30):
        block = rows[start:start + 31]
        ps = tuple(r[0] for r in block)
        proof = certify_sampled_ac_window(network, ps, tuple(r[1] for r in block))
        # The nodal hull includes interior extrema, even when the first and
        # last second happen to coincide. Use the same hull for every feeder.
        hull = tuple(
            PowerInterval(low=min(x.low for x in col), high=max(x.high for x in col))
            for col in zip(*ps, strict=True)
        )
        if not accepted(proof, hull):
            return None
        metric = _metrics(proof, start + 1)
        intervals.extend(metric.model_copy(update={"elapsed_seconds": float(t)}) for t in range(start + 1, start + 31))
    return _SampledNetworkAssessment(
        (ends[0], *intervals[:-1], ends[1]), tuple(intervals), (True,) * len(intervals),
        ends[2] if len(ends) == 3 else None, minima, "",
    )


def _validate_sampling_axes(
    model: DeviceModel, network: RadialEnvelope,
    load_p_mw: tuple[PowerInterval, ...], load_q_mvar: tuple[PowerInterval, ...],
    start_seconds: float, step_seconds: float | None, external: ExternalCycle | None,
) -> None:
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


def _assess_sampled_network(
    model: DeviceModel, network: RadialEnvelope, samples: tuple[DeviceSample, ...],
    load_p_mw: tuple[PowerInterval, ...], load_q_mvar: tuple[PowerInterval, ...],
    external: ExternalCycle | None, *,
    receiving_branches: tuple[int, ...] = (),
    strictly_receiving: bool = False,
    parents: tuple[int, ...] = (),
) -> _SampledNetworkAssessment:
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
    feeder_minima: dict[int, float] = {}

    def inspect_receiving(
        first: tuple[PowerInterval, ...], last: tuple[PowerInterval, ...],
        certificate: ACBoxCertificate, elapsed: float,
    ) -> None:
        nonlocal failure
        if not receiving_branches or not certificate.certified:
            return
        bounds = receiving_active_lower_bounds(
            network, first, last, certificate.branch_current_pu_bounds, parent_terminals=parents,
        )
        for branch in receiving_branches:
            bound = bounds[branch]
            feeder_minima[branch] = min(feeder_minima.get(branch, bound), bound)
            if (bound < 0 or strictly_receiving and bound == 0) and not failure:
                failure = f"receiving direction unproven for feeder {branch} at {elapsed:g}s"
    intervals: list[bool] = []
    interval_metrics: list[SampledNetworkMetrics] = []
    failure = ""
    previous_axes = None
    previous_totals: tuple[PowerInterval, PowerInterval] | None = None
    closing_network = None
    for sample_index, sample in enumerate(samples):
        if external is not None:
            load_p_mw, load_q_mvar = _point_load(external.samples[sample_index])
        axes, totals, certificate = point(sample.state, load_p_mw, load_q_mvar)
        metrics.append(_metrics(certificate, sample.elapsed_seconds))
        inspect_receiving(axes[0], axes[0], certificate, sample.elapsed_seconds)
        if external is not None and external.closing_load is not None and sample_index == len(samples) - 1:
            # Safety includes the opening point above. The preceding interval
            # ends with its own load and the device state at this exact second.
            axes, totals, closing = point(sample.state, *_point_load(external.closing_load))
            closing_network = _metrics(closing, sample.elapsed_seconds)
            inspect_receiving(axes[0], axes[0], closing, sample.elapsed_seconds)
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
            inspect_receiving(previous_axes[0], axes[0], interval, sample.elapsed_seconds)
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
    return _SampledNetworkAssessment(
        tuple(metrics), tuple(interval_metrics), tuple(intervals), closing_network,
        feeder_minima, failure,
    )


def verify_renewable_held_network(
    model: MultiDeviceModel, network: RadialEnvelope, actual: RenewableHeldMinuteTrace,
    external: ExternalCycle,
) -> RenewableHeldNetworkEvidence:
    """Use the ordinary native AC checks on the command-reconstructed path.

    Receiving directions are checked for all root feeders and both sides of
    the closing load switch. The physical check grants no command permission.
    """
    if (
        external.start_second % 60
        or external.policy.step_seconds != 1
        or actual.resource_ids != external.resource_ids
    ):
        raise ValueError("renewable hold network evidence requires aligned inputs and a native minute")
    p, q = _point_load(external.samples[0])
    _validate_sampling_axes(model, network, p, q, external.start_second, 1, external)
    roots = tuple(i for i, branch in enumerate(network.branches) if branch.parent == network.slack)
    if not roots:
        raise ValueError("renewable hold network evidence requires root receiving feeders")
    assessment = _assess_sampled_network(
        model, network, actual.samples, p, q, external, receiving_branches=roots, strictly_receiving=True,
    )
    return RenewableHeldNetworkEvidence(
        start_second=external.start_second,
        samples=assessment.metrics, intervals=assessment.interval_metrics, closing_sample=assessment.closing,
        feeder_receiving_lower_mw=assessment.feeder_minima, failure=assessment.failure,
    )


def assess_renewable_held_execution(
    model: MultiDeviceModel,
    network: RadialEnvelope,
    actual: RenewableHeldMinuteTrace,
    external: ExternalCycle,
    context_id: str,
) -> ExecutionTrace:
    """Attach the authoritative native AC evidence to an executed command path."""
    evidence = verify_renewable_held_network(model, network, actual, external)
    return ExecutionTrace(
        version=external.trace_version,
        external=external,
        failure=evidence.failure,
        interval_certified=tuple(point.status == "certified" for point in evidence.intervals),
        interval_network=evidence.intervals,
        context_id=context_id,
        start_seconds=external.start_second,
        method="renewable_held_affine_segments",
        disturbance=external.disturbance,
        device=actual,
        network=evidence.samples,
        closing_network=evidence.closing_sample,
        feeder_receiving_lower_mw=evidence.feeder_receiving_lower_mw,
    )

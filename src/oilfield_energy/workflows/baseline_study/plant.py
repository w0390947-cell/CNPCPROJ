# pyright: strict
"""Common offline object, explicit emergency behavior and trajectory accounting."""

from fractions import Fraction as F
from math import sqrt
from collections.abc import Callable
from oilfield_energy.modules.resources.api import (
    linear_power_means,
    linear_storage_energy,
    linear_storage_extrema,
    point_box,
    propagate_device_command,
    validate_device_box,
)
from oilfield_energy.modules.resources.contracts import (
    TubeCommand,
    TubeState,
    ValidationTrajectory,
)
from oilfield_energy.modules.power_flow.api import radial_point_observation
from oilfield_energy.modules.power_flow.contracts import (
    ACPointObservation,
    RadialEnvelope,
)
from oilfield_energy.workflows.cluster_execution.api import (
    certify_cluster_physical_step,
    cluster_model_at,
    cluster_nodal_demands,
)
from .contracts import (
    Commands,
    Decision,
    Frame,
    ObjectSample,
    PhysicalStep,
    StepResult,
    StudyInput,
)


def emergency_commands(study: StudyInput, frame: Frame) -> Commands:
    """Withdraw service; brake PCS toward zero at normal response/ramp limits.

    Hold other P/Q commands at observed values, except Q must be clipped to the
    PCS command capability when P brakes. No load shedding or permissions are
    invented. This policy is not certified safe; the object keeps evolving and
    violations are recorded. It is forbidden as a field protection substitute.
    """
    commands: list[TubeCommand] = []
    for region, state in zip(study.domain.regions, frame.states, strict=True):
        model = cluster_model_at(region, frame.minute)
        p, q = list(state.p_mw), list(state.q_mvar)
        for i, r in enumerate(model.resources):
            if r.kind == "storage":
                reach = r.ramp_p_mw / r.alpha_p
                desired = -(1 - r.alpha_p) * p[i] / r.alpha_p
                p[i] = max(r.p.low, p[i] - reach, min(r.p.high, p[i] + reach, desired))
                cap = sqrt(max(0.0, r.s_mva**2 - p[i] ** 2))
                q[i] = max(r.q.low, -cap, min(r.q.high, cap, q[i]))
        commands.append(TubeCommand(p_mw=tuple(p), q_mvar=tuple(q)))
    return tuple(commands)


def advance_object(
    study: StudyInput,
    frame: Frame,
    decision: Decision,
    *,
    validation_paths: tuple[ValidationTrajectory, ...] | None = None,
    network_observer: Callable[
        [RadialEnvelope, tuple[float, ...], tuple[float, ...]], ACPointObservation
    ] = radial_point_observation,
) -> StepResult:
    command = decision.command
    if command is None:
        command = emergency_commands(study, frame)
        decision = decision.model_copy(
            update={"command": command, "source": "emergency"}
        )
    physical = advance_physical_object(
        study,
        frame,
        command,
        validation_paths=validation_paths,
        network_observer=network_observer,
    )
    return StepResult(
        **physical.model_dump(),
        decision=decision,
        service_withdrawn=decision.source == "emergency",
    )


def advance_physical_object(
    study: StudyInput,
    frame: Frame,
    command: Commands,
    *,
    validation_paths: tuple[ValidationTrajectory, ...] | None = None,
    network_observer: Callable[
        [RadialEnvelope, tuple[float, ...], tuple[float, ...]], ACPointObservation
    ] = radial_point_observation,
) -> PhysicalStep:
    """Advance explicit commands without assigning any controller identity."""
    if len(command) != len(frame.states) or len(command) != len(study.domain.regions):
        raise ValueError("physical command/state region axes differ")
    after = (
        tuple(path.states[-1] for path in validation_paths)
        if validation_paths is not None
        else tuple(
            propagate_device_command(cluster_model_at(r, frame.minute), s, u)
            for r, s, u in zip(study.domain.regions, frame.states, command, strict=True)
        )
    )
    violations: list[str] = []
    reason = ""
    # Failure of an interval certificate alone is UNKNOWN, never a violation.
    interval_ok = False
    if validation_paths is None:
        try:
            certify_cluster_physical_step(
                study.domain,
                tuple(point_box(s) for s in frame.states),
                command,
                frame.minute,
            )
            interval_ok = True
        except ValueError as exc:
            reason = str(exc)
    else:
        if len(validation_paths) != len(frame.states) or any(
            path.states[0] != state or path.seconds[0] != 0 or path.seconds[-1] != 60
            for path, state in zip(validation_paths, frame.states, strict=True)
        ):
            raise ValueError("independent object path axes or initial state differ")
        reason = "Independent numerical observation; no interval safety certificate."
    throughput = curtailment = 0.0
    energy_excess = voltage_excess = branch_excess = 0.0
    sampled_violation_seconds = sampled_ac_unknown_seconds = 0.0
    for index, (r, a, b) in enumerate(
        zip(study.domain.regions, frame.states, after, strict=True)
    ):
        model = cluster_model_at(r, frame.minute)
        i = next(i for i, x in enumerate(model.resources) if x.kind == "storage")
        path = validation_paths[index] if validation_paths is not None else None
        low, high = (
            linear_storage_extrema(F(a.p_mw[i]), F(b.p_mw[i]), model)
            if path is None
            else (
                min(s.energy_mwh for s in path.states) - a.energy_mwh,
                max(s.energy_mwh for s in path.states) - a.energy_mwh,
            )
        )
        energy_excess = max(
            energy_excess,
            model.energy_mwh.low - a.energy_mwh - float(low),
            a.energy_mwh + float(high) - model.energy_mwh.high,
        )
        if (
            a.energy_mwh + float(low) < model.energy_mwh.low - 1e-9
            or a.energy_mwh + float(high) > model.energy_mwh.high + 1e-9
        ):
            violations.append(r.region + ":energy_internal")
        discharge, charge = linear_power_means(F(a.p_mw[i]), F(b.p_mw[i]))
        throughput += (
            float(discharge + charge) / 60
            if path is None
            else sum(
                (abs(x.p_mw[i]) + abs(y.p_mw[i])) / 2 * (right - left) / 3600
                for left, right, x, y in zip(
                    path.seconds[:-1],
                    path.seconds[1:],
                    path.states[:-1],
                    path.states[1:],
                    strict=True,
                )
            )
        ) * study.settings.throughput_cny_per_mwh
        for j, x in enumerate(model.resources):
            if abs(b.p_mw[j] - a.p_mw[j]) > x.ramp_p_mw + 1e-9:
                violations.append(r.region + ":active_ramp")
        if (
            sum(abs(x - y) for x, y in zip(a.q_mvar, b.q_mvar, strict=True))
            > model.aggregate_q_ramp_mvar + 1e-9
        ):
            violations.append(r.region + ":reactive_ramp")
    points = 60 // study.settings.sampling_seconds
    totals: list[float] = []
    samples: list[ObjectSample] = []
    ac_ok = True
    for tick in range(points + 1):
        preceding_violation_count = len(violations)
        theta = tick / points
        p_total = q_total = 0.0
        tick_ac_ok = True
        sampled_states: list[TubeState] = []
        sampled_networks: list[ACPointObservation | None] = []
        for index, (r, a, b, observed) in enumerate(
            zip(study.domain.regions, frame.states, after, frame.observed, strict=True)
        ):
            model = cluster_model_at(r, frame.minute)
            p = tuple(x + theta * (y - x) for x, y in zip(a.p_mw, b.p_mw, strict=True))
            q = tuple(
                x + theta * (y - x) for x, y in zip(a.q_mvar, b.q_mvar, strict=True)
            )
            i = next(i for i, x in enumerate(model.resources) if x.kind == "storage")
            energy = (
                a.energy_mwh
                if tick == 0
                else a.energy_mwh
                + float(
                    linear_storage_energy(
                        F(a.p_mw[i]),
                        F(p[i]),
                        model.model_copy(update={"step_minutes": theta}),
                    )
                )
            )
            state = TubeState(p_mw=p, q_mvar=q, energy_mwh=energy)
            if validation_paths is not None:
                path = validation_paths[index]
                second = tick * study.settings.sampling_seconds
                state = path.states[path.seconds.index(float(second))]
                p, q = state.p_mw, state.q_mvar
            sampled_states.append(state)
            try:
                validate_device_box(model, point_box(state))
            except ValueError:
                violations.append(
                    f"{r.region}:device@{tick * study.settings.sampling_seconds}s"
                )
            demand_p, demand_q = cluster_nodal_demands(r, point_box(state), observed)
            try:
                result = network_observer(
                    r.network,
                    tuple((x.low + x.high) / 2 for x in demand_p),
                    tuple((x.low + x.high) / 2 for x in demand_q),
                )
                sampled_networks.append(result)
                p_total += result.pcc_p_mw
                q_total += result.pcc_q_mvar
                n = r.network
                voltage_excess = max(
                    voltage_excess,
                    n.voltage_min_pu - min(result.voltage_pu),
                    max(result.voltage_pu) - n.voltage_max_pu,
                )
                branch_excess = max(
                    branch_excess,
                    max(
                        (
                            max(s, e) - line.rating_mva
                            for s, e, line in zip(
                                result.sending_mva,
                                result.receiving_mva,
                                n.branches,
                                strict=True,
                            )
                        ),
                        default=0.0,
                    ),
                )
                if (
                    min(result.voltage_pu) < n.voltage_min_pu - 1e-6
                    or max(result.voltage_pu) > n.voltage_max_pu + 1e-6
                ):
                    violations.append(r.region + ":voltage")
                if any(
                    max(s, e) > line.rating_mva + 1e-6
                    for s, e, line in zip(
                        result.sending_mva,
                        result.receiving_mva,
                        n.branches,
                        strict=True,
                    )
                ):
                    violations.append(r.region + ":thermal")
                if (
                    result.pcc_p_mw < n.pcc_min_mw - 1e-6
                    or result.pcc_p_mw > n.pcc_max_mw + 1e-6
                ):
                    violations.append(r.region + ":pcc")
                if (
                    abs(result.pcc_q_mvar) * n.pf_min
                    > max(0.0, result.pcc_p_mw) * sqrt(1 - n.pf_min**2) + 1e-6
                ):
                    violations.append(r.region + ":pf")
            except (ValueError, ZeroDivisionError, OverflowError) as exc:
                sampled_networks.append(None)
                ac_ok = False
                tick_ac_ok = False
                reason = "actual AC unknown: " + str(exc)
            weight = 0.5 if tick in (0, points) else 1.0
            curtailment += (
                weight
                * sum(
                    max(0.0, observed.available_mw[j] - p[j])
                    for j, resource in enumerate(model.resources)
                    if resource.kind in ("wind", "pv")
                )
                * study.settings.sampling_seconds
                / 3600
                * study.settings.curtailment_cny_per_mwh
            )
        if tick_ac_ok and (
            p_total > study.domain.import_limit_mw + 1e-6 or p_total < -1e-6
        ):
            violations.append("cluster:import")
        if tick_ac_ok and (
            abs(q_total) * study.domain.pf_target
            > max(0.0, p_total) * sqrt(1 - study.domain.pf_target**2) + 1e-6
        ):
            violations.append("cluster:pf")
        totals.append(p_total)
        duration_weight = study.settings.sampling_seconds * (
            0.5 if tick in (0, points) else 1.0
        )
        sampled_violation_seconds += duration_weight * (
            len(violations) > preceding_violation_count
        )
        sampled_ac_unknown_seconds += duration_weight * (not tick_ac_ok)
        samples.append(
            ObjectSample(
                second=tick * study.settings.sampling_seconds,
                states=tuple(sampled_states),
                networks=tuple(sampled_networks),
            )
        )
    purchase = (
        sum((a + b) / 2 for a, b in zip(totals, totals[1:]))
        * study.settings.sampling_seconds
        / 3600
        * study.prices_cny_per_mwh[frame.minute]
        if ac_ok
        else None
    )
    return PhysicalStep(
        minute=frame.minute,
        before=frame.states,
        after=after,
        physical_verdict="failed"
        if violations
        else "passed"
        if interval_ok and ac_ok
        else "unknown",
        violations=tuple(dict.fromkeys(violations)),
        network_reason=reason,
        purchase_cny=purchase,
        throughput_cny=throughput,
        curtailment_cny=curtailment,
        samples=tuple(samples),
        max_voltage_excess_pu=voltage_excess,
        max_branch_excess_mva=branch_excess,
        max_energy_excess_mwh=energy_excess,
        sampled_violation_seconds=sampled_violation_seconds,
        sampled_ac_unknown_seconds=sampled_ac_unknown_seconds,
    )

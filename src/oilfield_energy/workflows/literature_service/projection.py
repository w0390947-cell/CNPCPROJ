# pyright: strict
"""Declared finite AC/response adaptation; no continuous optimality claim."""

from collections.abc import Iterator
from collections import deque
from itertools import combinations
from time import perf_counter
from oilfield_energy.modules.power_flow.api import radial_point_observation
from oilfield_energy.modules.resources.api import point_box, propagate_device_command
from oilfield_energy.modules.resources.contracts import TubeCommand, TubeState
from oilfield_energy.workflows.baseline_study.contracts import (
    Commands,
    Frame,
    StudyInput,
)
from oilfield_energy.workflows.cluster_execution.api import (
    certify_cluster_physical_step,
    cluster_model_at,
    cluster_nodal_demands,
    project_cluster_endpoints,
)
from .contracts import DLRACRequest, ProjectionAttempt
from .targets import energy_after_braking, storage_axis


def pcc_power(
    study: StudyInput, frame: Frame, states: tuple[TubeState, ...]
) -> float | None:
    total = 0.0
    for region, observed, state in zip(
        study.domain.regions, frame.observed, states, strict=True
    ):
        p, q = cluster_nodal_demands(region, point_box(state), observed)
        try:
            result = radial_point_observation(
                region.network, tuple(x.low for x in p), tuple(x.low for x in q)
            )
        except ValueError:
            return None
        total += result.pcc_p_mw
    return total


def candidate_targets(
    baseline: Commands,
    axes: tuple[int, ...],
    reference: tuple[float, ...],
    request: DLRACRequest,
    svg_axes: tuple[tuple[int, int], ...],
    *,
    recovery: bool,
    reverse: bool = False,
) -> Iterator[Commands]:
    for scale in request.scales:
        center = tuple(scale * p for p in reference)
        allocations = [center]
        if not recovery:
            for left, right in combinations(range(len(axes)), 2):
                for fraction in request.transfers:
                    row = list(center)
                    transfer = fraction * (
                        center[right] if fraction >= 0 else center[left]
                    )
                    row[left] += transfer
                    row[right] -= transfer
                    if (max(row) <= 1e-12) if reverse else (min(row) >= -1e-12):
                        allocations.append(
                            tuple(min(0.0, p) if reverse else max(0.0, p) for p in row)
                        )
        for allocation in allocations:
            for shift in request.svg_shifts_mvar:
                commands: list[TubeCommand] = []
                for index, (base, axis, power) in enumerate(
                    zip(baseline, axes, allocation, strict=True)
                ):
                    p, q = list(base.p_mw), list(base.q_mvar)
                    p[axis] = power
                    for region, device in svg_axes:
                        if region == index:
                            q[device] += shift
                    commands.append(TubeCommand(p_mw=tuple(p), q_mvar=tuple(q)))
                yield tuple(commands)


def project_reference(
    study: StudyInput,
    frame: Frame,
    baseline: Commands,
    reference: tuple[float, ...],
    request: DLRACRequest,
    requested_mw: float | None,
    floors: tuple[float, ...],
    targets: tuple[float, ...],
    *,
    reverse: bool = False,
    economic: bool = False,
) -> tuple[tuple[ProjectionAttempt, ...], int | None, bool, float]:
    start = perf_counter()
    models = tuple(cluster_model_at(r, frame.minute) for r in study.domain.regions)
    axes = tuple(storage_axis(m) for m in models)
    svgs = tuple(
        (i, j)
        for i, m in enumerate(models)
        for j, x in enumerate(m.resources)
        if x.kind == "svg"
    )
    baseline_states = tuple(
        TubeState(p_mw=u.p_mw, q_mvar=u.q_mvar, energy_mwh=s.energy_mwh)
        for u, s in zip(baseline, frame.states, strict=True)
    )
    base_pcc = pcc_power(study, frame, baseline_states)
    attempts: list[ProjectionAttempt] = []
    seen: set[Commands] = set()
    best: tuple[float, float] | None = None
    selected: int | None = None
    exhausted = False
    family = candidate_targets(
        baseline,
        axes,
        reference,
        request,
        svgs,
        recovery=requested_mw is None,
        reverse=reverse,
    )
    pending: deque[tuple[Commands, int]] = deque()
    while True:
        if pending:
            target, correction = pending.popleft()
        else:
            next_target = next(family, None)
            if next_target is None:
                break
            target, correction = next_target, 0
        if (
            len(attempts) >= request.max_candidates
            or perf_counter() - start >= request.projection_budget_seconds
        ):
            exhausted = True
            break
        command = project_cluster_endpoints(
            study.domain, frame.states, frame.minute, target
        )
        if command in seen:
            continue
        seen.add(command)
        delivered = None
        after: tuple[TubeState, ...] = ()
        score = None
        reason = ""
        try:
            certify_cluster_physical_step(
                study.domain,
                tuple(point_box(s) for s in frame.states),
                command,
                frame.minute,
            )
            after = tuple(
                propagate_device_command(m, s, u)
                for m, s, u in zip(models, frame.states, command, strict=True)
            )
            if any(
                abs(value - base.p_mw[j]) > request.fixed_channel_tolerance_mw_mvar
                for m, state, base in zip(models, after, baseline, strict=True)
                for j, (resource, value) in enumerate(
                    zip(m.resources, state.p_mw, strict=True)
                )
                if resource.kind != "storage"
            ) or any(
                abs(value - base.q_mvar[j]) > request.fixed_channel_tolerance_mw_mvar
                for m, state, base in zip(models, after, baseline, strict=True)
                for j, (resource, value) in enumerate(
                    zip(m.resources, state.q_mvar, strict=True)
                )
                if resource.kind != "svg"
            ):
                raise ValueError(
                    "projection would alter a frozen non-storage-P or non-SVG-Q channel"
                )
            if requested_mw is not None:
                if any(
                    (s.energy_mwh > floor + request.packet_tolerance_mwh)
                    if reverse
                    else (s.energy_mwh < floor - request.packet_tolerance_mwh)
                    for s, floor in zip(after, floors, strict=True)
                ):
                    raise ValueError("virtual packet floor exceeded")
                actual = pcc_power(study, frame, after)
                if base_pcc is None or actual is None:
                    raise ValueError("PCC tracking AC observation unknown")
                delivered = base_pcc - actual
                score = (
                    max(
                        0.0,
                        abs(delivered - requested_mw) - request.tracking_tolerance_mw,
                    ),
                    sum(
                        (s.p_mw[i] - p) ** 2
                        for s, i, p in zip(after, axes, reference, strict=True)
                    ),
                )
            else:
                # Require stop reachability and prohibit charging past the common target.
                for m, old, s, goal, i in zip(
                    models, frame.states, after, targets, axes, strict=True
                ):
                    r = m.resources[i]
                    stopping_command = -(1 - r.alpha_p) / r.alpha_p * s.p_mw[i]
                    if (
                        abs(s.p_mw[i]) > r.ramp_p_mw + 1e-12
                        or not r.p.low <= stopping_command <= r.p.high
                    ):
                        raise ValueError("one-minute stopping reference not reachable")
                    if (
                        (
                            min(s.energy_mwh, energy_after_braking(m, s))
                            < min(goal, old.energy_mwh) - request.return_tolerance_mwh
                        )
                        if reverse
                        else (
                            max(s.energy_mwh, energy_after_braking(m, s))
                            > max(goal, old.energy_mwh) + request.return_tolerance_mwh
                        )
                    ):
                        raise ValueError("return target overshoot including braking")
                score = (
                    sum(
                        abs(s.energy_mwh - goal)
                        for s, goal in zip(after, targets, strict=True)
                    ),
                    sum(
                        (s.p_mw[i] - p) ** 2
                        for s, i, p in zip(after, axes, reference, strict=True)
                    ),
                )
        except ValueError as exc:
            reason = str(exc)
        if economic and score is not None:
            # Published finite service-candidate objective, not a DLR reference.
            price = (
                study.forecast_prices_cny_per_mwh[frame.minute]
                if study.forecast_prices_cny_per_mwh
                else study.prices_cny_per_mwh[frame.minute]
            )
            cost = (
                (base_pcc - delivered) * price / 60
                if base_pcc is not None and delivered is not None
                else 0.0
            )
            score = (
                score[0],
                cost
                + sum(abs(s.p_mw[i]) for s, i in zip(after, axes, strict=True))
                * study.settings.throughput_cny_per_mwh
                / 60,
            )
        attempt = ProjectionAttempt(
            command=command,
            loss_correction_iteration=correction,
            certified=score is not None,
            reason=reason,
            predicted_delivery_mw=delivered,
            score=score,
        )
        attempts.append(attempt)
        if score is not None and (best is None or score < best):
            best, selected = score, len(attempts) - 1
        # A bounded deterministic PCC-loss correction, still individually certified.
        # It uses only the current AC observation and does not change the baseline.
        if (
            score is not None
            and requested_mw is not None
            and delivered is not None
            and (delivered < 0 if reverse else delivered > 0)
            and abs(delivered - requested_mw) > request.tracking_tolerance_mw
            and correction < request.loss_correction_iterations
        ):
            ratio = min(2.0, requested_mw / delivered)
            corrected = tuple(
                u.model_copy(
                    update={
                        "p_mw": tuple(
                            p * ratio if j == axis else p for j, p in enumerate(u.p_mw)
                        )
                    }
                )
                for u, axis in zip(target, axes, strict=True)
            )
            pending.append((corrected, correction + 1))
    return tuple(attempts), selected, exhausted, perf_counter() - start

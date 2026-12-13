"""Held command with renewable scarcity and rate-limited recovery, v1."""

from fractions import Fraction as F
from math import isfinite, nextafter, sqrt

from oilfield_energy.kernel.enclosures import lower

from ..contracts_device import DeviceModel, DeviceState, TubeCommand
from ..contracts_sampling import (
    CapabilityIntervention,
    DeviceTrace,
)
from .path_sampling import sample_device_path


def execute_available_path(
    model: DeviceModel,
    initial: DeviceState,
    command: TubeCommand,
    available_mw: tuple[tuple[float, ...], ...],
    *,
    step_seconds: int = 1,
) -> DeviceTrace:
    """Sampled boundary availability, linearly connected between boundaries.

    Normal motion follows the existing minute-linear path. Once curtailed, P
    recovers toward the held command using lag and ramp limits scaled to the elapsed interval,
    capped by the nominal path and available power. Scarcity may force a faster
    decrease. Q follows the nominal path with normal aggregate slew; capability
    clipping has priority and is separately reported. This is a new execution
    model, never a certificate under the old nominal dynamics.
    """
    if (
        model.step_minutes != 1
        or step_seconds <= 0
        or 60 % step_seconds
        or len(available_mw) != 60 // step_seconds + 1
        or any(
            len(a) != len(model.resources) or any(not isfinite(v) or v < 0 for v in a)
            for a in available_mw
        )
    ):
        raise ValueError("availability requires samples aligned to one control minute")
    nominal = sample_device_path(model, initial, command, step_seconds=step_seconds)
    if any(
        r.kind in ("wind", "pv") and p > a
        for r, p, a in zip(model.resources, initial.p_mw, available_mw[0], strict=True)
    ):
        raise ValueError("initial renewable state exceeds observed availability")
    samples = [nominal.samples[0]]
    changes: list[CapabilityIntervention] = []
    for k, target in enumerate(nominal.samples[1:], 1):
        old = samples[-1].state
        ps = list(target.state.p_mw)
        dq = tuple(b - a for a, b in zip(old.q_mvar, target.state.q_mvar, strict=True))
        scale = min(
            1,
            model.aggregate_q_ramp_mvar
            * step_seconds
            / 60
            / max(sum(map(abs, dq)), 1e-30),
        )
        qs = (
            list(target.state.q_mvar)
            if scale == 1
            else [a + scale * d for a, d in zip(old.q_mvar, dq, strict=True)]
        )
        for i, r in enumerate(model.resources):
            if r.kind not in ("wind", "pv"):
                continue
            if old.p_mw[i] < nominal.samples[k - 1].state.p_mw[i]:
                alpha = 1 - (1 - r.alpha_p) ** (step_seconds / 60)
                recovery = min(
                    r.ramp_p_mw * step_seconds / 60,
                    max(0, alpha * (command.p_mw[i] - old.p_mw[i])),
                )
                ps[i] = min(ps[i], old.p_mw[i] + recovery)
            unclipped = ps[i]
            ps[i] = min(ps[i], available_mw[k][i])
            squared = max(F(0), F(r.s_mva) ** 2 - F(ps[i]) ** 2)
            cap = sqrt(float(squared))
            if F(cap) ** 2 > squared:
                cap = nextafter(cap, 0.0)
            if r.q_over_p is not None:
                cap = min(cap, lower(F(r.q_over_p) * F(ps[i])))
            before_q = qs[i]
            qs[i] = min(r.q.high, cap, max(r.q.low, -cap, qs[i]))
            if ps[i] != target.state.p_mw[i] or qs[i] != target.state.q_mvar[i]:
                changes.append(
                    CapabilityIntervention(
                        cause="availability"
                        if ps[i] < unclipped
                        else "limited_recovery"
                        if ps[i] != target.state.p_mw[i]
                        else "reactive_capability",
                        elapsed_seconds=target.elapsed_seconds,
                        resource_id=r.resource_id,
                        nominal_p_mw=target.state.p_mw[i],
                        actual_p_mw=ps[i],
                        available_mw=available_mw[k][i],
                        forced_drop_mw=max(0, unclipped - ps[i]),
                        forced_q_change_mvar=abs(before_q - qs[i]),
                    )
                )
        samples.append(
            target.model_copy(
                update={
                    "state": target.state.model_copy(
                        update={"p_mw": tuple(ps), "q_mvar": tuple(qs)}
                    ),
                }
            )
        )
    return nominal.model_copy(
        update={
            "response_model": "availability-limited-v1",
            "samples": tuple(samples),
            "interventions": tuple(changes),
        }
    )

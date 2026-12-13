"""Rebuild the stored renewable command response independently of its knot values."""

from dataclasses import dataclass

from oilfield_energy.modules.resources.api import sample_renewable_segment
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDevicePathTrace,
    MultiDeviceState,
)
from oilfield_energy.modules.studies.contracts import ExternalCycle

from .verified_renewable_replays import ArchivedRenewableCorrection


_RESPONSE_TOLERANCE_MW = 1e-8
_RESPONSE_TOLERANCE_MVAR = 1e-8


@dataclass(frozen=True)
class RenewableCommandMinuteAudit:
    endpoint: MultiDeviceState
    commands: int
    seconds: int
    maximum_p_error_mw: float
    maximum_q_error_mvar: float
    maximum_endpoint_p_error_mw: float
    maximum_endpoint_q_error_mvar: float


def audit_renewable_minute_commands(
    installed: MultiDeviceModel,
    declared: MultiDevicePathTrace,
    external: ExternalCycle,
    correction: ArchivedRenewableCorrection,
    offset_seconds: int,
    previous_endpoint: MultiDeviceState | None,
) -> RenewableCommandMinuteAudit:
    """Use commands and the prior minute's replay endpoint to check a packet slice."""
    if (
        len(declared.samples) != 61
        or declared.step_seconds != 1
        or external.policy.step_seconds != 1
        or offset_seconds not in (0, 60)
        or offset_seconds + 60 > correction.seconds[-1]
        or (offset_seconds > 0) != (previous_endpoint is not None)
    ):
        raise ValueError(
            "command replay requires consecutive native minutes within a packet"
        )
    index = {device.resource_id: i for i, device in enumerate(installed.resources)}
    if not set(correction.resource_ids).issubset(index):
        raise ValueError("archived command uses an unknown renewable resource")
    axes = tuple(index[key] for key in correction.resource_ids)
    max_p_error = 0.0
    max_q_error = 0.0
    commands = seconds = 0
    state = previous_endpoint
    for start, stop, command in zip(
        correction.seconds[:-1],
        correction.seconds[1:],
        correction.commands,
        strict=True,
    ):
        a, b = start - offset_seconds, stop - offset_seconds
        if b <= 0 or a >= 60:
            continue
        if not 0 <= a < b <= 60:
            raise ValueError("archived renewable command crosses a minute boundary")
        if state is None:
            reference = declared.samples[a].state
            state = MultiDeviceState(
                p_mw=tuple(reference.p_mw[i] for i in axes),
                q_mvar=tuple(reference.q_mvar[i] for i in axes),
                storage_energy_mwh={},
            )
        samples = sample_renewable_segment(installed, axes, state, command, b - a)
        for second, actual in enumerate(samples, a):
            expected = declared.samples[second].state
            available = external.samples[second].available_mw
            for i, p, q in zip(axes, actual.p_mw, actual.q_mvar, strict=True):
                max_p_error = max(max_p_error, abs(p - expected.p_mw[i]))
                max_q_error = max(max_q_error, abs(q - expected.q_mvar[i]))
                if not 0 <= p <= available[i]:
                    raise ValueError(
                        "reconstructed command response exceeds observed availability"
                    )
        state = samples[-1]
        commands += 1
        seconds += b - a
    if not commands or state is None:
        raise ValueError(
            "archived correction has no held command in the requested minute"
        )
    if max_p_error > _RESPONSE_TOLERANCE_MW or max_q_error > _RESPONSE_TOLERANCE_MVAR:
        raise ValueError(
            "held renewable commands do not reproduce the archived response"
        )
    expected = declared.samples[-1].state
    p_end_error = max(
        abs(p - expected.p_mw[i]) for i, p in zip(axes, state.p_mw, strict=True)
    )
    q_end_error = max(
        abs(q - expected.q_mvar[i]) for i, q in zip(axes, state.q_mvar, strict=True)
    )
    return RenewableCommandMinuteAudit(
        state, commands, seconds, max_p_error, max_q_error, p_end_error, q_end_error
    )

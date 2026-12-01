"""PCS stopping candidates for a certified tail, independent of other axes."""

from fractions import Fraction as F

from oilfield_energy.kernel.enclosures import lower, sqrt_bounds, upper
from oilfield_energy.modules.resources.api import midpoint_state
from oilfield_energy.modules.resources.contracts import (
    DeviceBox,
    TubeCommand,
    DeviceModel,
)

from .application_safe_command import approach_device_command


def _independent_stop(
    model: DeviceModel,
    source: DeviceBox,
    command: TubeCommand,
    next_model: DeviceModel | None,
    i: int,
) -> TubeCommand:
    resource = model.resources[i]
    previous = source.p_mw[i]
    ramp = F(resource.ramp_p_mw)
    alpha = F(resource.alpha_p)
    # One constant command must satisfy the ramp at EVERY point of the source.
    lo = max(F(resource.p.low), F(previous.high) - ramp / alpha)
    hi = min(F(resource.p.high), F(previous.low) + ramp / alpha)
    if next_model is not None:
        lo = max(
            lo,
            (F(next_model.resources[i].p.low) - (1 - alpha) * F(previous.low)) / alpha,
        )
        hi = min(
            hi,
            (F(next_model.resources[i].p.high) - (1 - alpha) * F(previous.high))
            / alpha,
        )
    q = max(
        abs(F(source.q_mvar[i].low)),
        abs(F(source.q_mvar[i].high)),
        abs(F(command.q_mvar[i])),
    )
    square = F(resource.s_mva) ** 2 - q**2
    if square < 0:
        raise ValueError("PCS source or command Q exceeds its rating")
    capacity = sqrt_bounds(square)[0]
    lo, hi = max(lo, -capacity), min(hi, capacity)
    if resource.q_over_p is not None:
        if not resource.q_over_p and q:
            raise ValueError("PCS Q/P constraint has no stopping interval")
        if resource.q_over_p:
            lo = max(lo, q / F(resource.q_over_p))
    low, high = upper(lo), lower(hi)  # Inward rounding, no numerical ramp credit.
    if low > high:
        raise ValueError("PCS source tube has no common stopping command")
    # Invert the lag to brake the midpoint to zero; full interval, energy and
    # network admissibility are proved by the ordinary tail certification.
    stop = -(1 - alpha) * (F(previous.low) + F(previous.high)) / (2 * alpha)
    power = min(high, max(low, float(stop)))
    return command.model_copy(
        update={
            "p_mw": tuple(power if j == i else p for j, p in enumerate(command.p_mw))
        }
    )


def backup_command_candidates(
    model: DeviceModel,
    source: DeviceBox,
    terminal: TubeCommand,
    *,
    movement_fraction: float = 1.0,
    next_model: DeviceModel | None = None,
    independent_pcs: bool = True,
) -> tuple[TubeCommand, ...]:
    """Prefer independent PCS recovery; every candidate still needs a full proof.

    The scaled candidate remains available for network restrictions. The caller
    may also retry the entire scaled tail if a locally valid independent action
    prevents later continuation. This API is only for a zero-PCS terminal tail;
    economic tracking with a nonzero PCS target uses the general projection.
    """
    storages = tuple(i for i, r in enumerate(model.resources) if r.kind == "storage")
    if any(terminal.p_mw[i] != 0 for i in storages):
        raise ValueError("backup recovery requires a zero PCS terminal target")
    scaled = approach_device_command(
        model,
        midpoint_state(source),
        terminal,
        movement_fraction=movement_fraction,
        next_model=next_model,
    )
    if not independent_pcs:
        return (scaled,)
    try:
        independent = scaled
        for i in storages:
            independent = _independent_stop(model, source, independent, next_model, i)
    except ValueError:
        # A failed inner construction is not a global infeasibility verdict.
        return (scaled,)
    return (independent,) if independent == scaled else (independent, scaled)

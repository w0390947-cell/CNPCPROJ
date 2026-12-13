"""Solver-independent input and candidate for segmented renewable allocation."""

from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from typing import Literal

from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDevicePathTrace,
    MultiDeviceState,
    RenewableHoldSchedule,
    TubeCommand,
)

LossCapLimit = Literal["rating", "forecast"]


@dataclass(frozen=True)
class SegmentedRenewableCorrection:
    axes: tuple[int, ...]
    seconds: tuple[int, ...]
    additions_at_knots_mw: tuple[tuple[float, ...], ...]
    commands: tuple[TubeCommand, ...]
    left_sample_energy_mwh: float

    def sample_additions(self) -> tuple[tuple[float, ...], ...]:
        return sample_knot_additions(self.seconds, self.additions_at_knots_mw)

    def hold_schedule(self, model: MultiDeviceModel) -> RenewableHoldSchedule:
        return RenewableHoldSchedule(
            resource_ids=tuple(model.resources[i].resource_id for i in self.axes),
            seconds=self.seconds,
            commands=self.commands,
        )


def sample_knot_additions(
    seconds: tuple[int, ...], additions_at_knots_mw: tuple[tuple[float, ...], ...]
) -> tuple[tuple[float, ...], ...]:
    """Sample the nominal piecewise-linear additions on the proposal's second clock."""
    zero = (0.0,) * len(additions_at_knots_mw[0])
    values = [zero] * seconds[0]
    for start, stop, left, right in zip(
        seconds[:-1],
        seconds[1:],
        additions_at_knots_mw[:-1],
        additions_at_knots_mw[1:],
        strict=True,
    ):
        for second in range(start, stop):
            weight = (second - start) / (stop - start)
            values.append(
                tuple(a + weight * (b - a) for a, b in zip(left, right, strict=True))
            )
    return (*values, zero)


@dataclass(frozen=True)
class RenewablePlanningTopology:
    buses: tuple[str, ...]
    slack: int
    receiving_feeders: tuple[tuple[int, tuple[int, ...]], ...]


# The owner of the AC network bounds losses from an enclosed nodal demand point.
RenewableLossFloor = Callable[
    [tuple[Fraction, ...], tuple[Fraction, ...]], tuple[float, ...]
]


@dataclass(frozen=True)
class RenewablePlanningRequest:
    topology: RenewablePlanningTopology
    installed: MultiDeviceModel
    reference: MultiDevicePathTrace | tuple[MultiDeviceState, ...]
    available_lower_mw: tuple[tuple[float, ...], ...]
    load_lower_mw: tuple[tuple[float, ...], ...]
    seconds: tuple[int, ...]
    receiving_margin_mw: float
    use_firm_command_limit: bool
    allow_redistribution: bool = False
    replan_second: int | None = None
    incumbent: SegmentedRenewableCorrection | None = None
    load_q_lower_mvar: tuple[tuple[float, ...], ...] | None = None
    loss_cap_limit: LossCapLimit = "rating"
    certify_enclosure: bool = True
    reserve_device_roster: bool = False
    loss_floor: RenewableLossFloor | None = None

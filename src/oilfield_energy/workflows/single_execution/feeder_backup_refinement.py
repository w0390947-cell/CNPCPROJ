"""Refine forecast windows of a finite feeder backup by their purchase savings."""

from bisect import bisect_right
from dataclasses import dataclass
from math import fsum, isfinite
from typing import Protocol

from oilfield_energy.modules.dispatch.contracts import (
    FeederActiveHorizon,
    FeederRedispatchWindow,
)
from oilfield_energy.modules.resources.api import point_box, propagate_device_command
from oilfield_energy.modules.resources.contracts import (
    DeviceState,
    MultiDeviceState,
    TubeCommand,
)

from .contracts_renewable_forecast import RENEWABLE_FEEDER_RECEIVING_RESERVE_MW
from .contracts_unified import UnifiedDomain
from .feeder_redispatch_planning import prepare_feeder_redispatch_window
from .paired_purchase import certified_window_purchase_change

_WINDOW_MINUTES = 120
_WINDOW_STRIDE_MINUTES = 60
_WINDOW_SCREEN_LIMIT = 24
_WINDOW_CERTIFICATION_LIMIT = 4
_WINDOW_SOLVER_SECONDS = 10.0


class FeederRedispatchSolver(Protocol):
    def __call__(
        self,
        window: FeederRedispatchWindow,
        *,
        receiving_margin_mw: float,
        solver_seconds: float,
        allow_redistribution: bool,
        allow_storage_redistribution: bool,
    ) -> tuple[tuple[TubeCommand, ...], float]: ...


@dataclass(frozen=True)
class _RedispatchCandidate:
    start: int
    commands: tuple[TubeCommand, ...]
    estimated_gain_mwh: float

    @property
    def stop(self) -> int:
        return self.start + len(self.commands)


def _select_disjoint_windows(
    candidates: list[_RedispatchCandidate], limit: int,
) -> tuple[_RedispatchCandidate, ...]:
    """Maximize total estimated savings for up to `limit` disjoint windows."""
    ordered = sorted(candidates, key=lambda row: (row.stop, row.start))
    stops = [row.stop for row in ordered]
    predecessors = [
        bisect_right(stops, row.start, hi=i) for i, row in enumerate(ordered)
    ]
    previous: list[tuple[float, tuple[_RedispatchCandidate, ...]]] = [(0.0, ())] * (len(ordered) + 1)
    for _ in range(limit):
        best: list[tuple[float, tuple[_RedispatchCandidate, ...]]] = [(0.0, ())]
        for row, predecessor in zip(ordered, predecessors, strict=True):
            gain, chosen = previous[predecessor]
            gain += row.estimated_gain_mwh
            best.append((gain, (*chosen, row)) if gain > best[-1][0] else best[-1])
        previous = best
    return previous[-1][1]


def _forecast_states(
    horizon: FeederActiveHorizon,
    initial: MultiDeviceState,
    commands: tuple[TubeCommand, ...],
) -> tuple[DeviceState, ...]:
    states: list[DeviceState] = [initial]
    for model, command in zip(horizon.minute_models[:-1], commands, strict=True):
        states.append(propagate_device_command(model, states[-1], command))
    return tuple(states)


def _ranked_windows(
    horizon: FeederActiveHorizon,
    reference: tuple[DeviceState, ...],
) -> list[tuple[float, int]]:
    renewable = tuple(
        i
        for i, row in enumerate(horizon.devices.resources)
        if row.kind in ("wind", "pv")
    )
    curtailed = tuple(
        fsum(
            max(0.0, model.resources[i].p.high - (before.p_mw[i] + after.p_mw[i]) / 2)
            for i in renewable
        )
        for model, before, after in zip(
            horizon.minute_models[:-1], reference[:-1], reference[1:], strict=True
        )
    )
    return sorted(
        (
            (fsum(curtailed[start : start + _WINDOW_MINUTES]), start)
            for start in range(
                0, len(curtailed) - _WINDOW_MINUTES, _WINDOW_STRIDE_MINUTES
            )
        ),
        key=lambda row: (-row[0], row[1]),
    )


def refine_feeder_backup(
    domain: UnifiedDomain,
    horizon: FeederActiveHorizon,
    initial: MultiDeviceState,
    solve: FeederRedispatchSolver,
) -> UnifiedDomain:
    """Require a strict paired purchase improvement before changing a window."""
    backup = domain.finite_backup
    assert backup is not None
    if len(backup.commands) <= _WINDOW_MINUTES:
        return domain
    reference = _forecast_states(horizon, initial, backup.commands)
    candidates: list[_RedispatchCandidate] = []
    for score, start in _ranked_windows(horizon, reference)[:_WINDOW_SCREEN_LIMIT]:
        if score <= 0:
            break
        stop = start + _WINDOW_MINUTES
        try:
            window = prepare_feeder_redispatch_window(
                domain, start, backup.commands[start:stop], reference[start : stop + 1],
            )
            commands, estimated_gain = solve(
                window,
                receiving_margin_mw=RENEWABLE_FEEDER_RECEIVING_RESERVE_MW,
                solver_seconds=_WINDOW_SOLVER_SECONDS,
                allow_redistribution=True,
                allow_storage_redistribution=True,
            )
        except ValueError:
            continue
        if len(commands) == stop - start and isfinite(estimated_gain) and estimated_gain > 0:
            candidates.append(_RedispatchCandidate(start, commands, estimated_gain))

    selected = domain
    for candidate in _select_disjoint_windows(candidates, _WINDOW_CERTIFICATION_LIMIT):
        start, stop = candidate.start, candidate.stop
        try:
            change = certified_window_purchase_change(
                selected, point_box(reference[start]), start, candidate.commands
            )
            if change.high >= 0:
                continue
        except ValueError:
            continue
        backup = backup.model_copy(
            update={
                "commands": (
                    *backup.commands[:start],
                    *candidate.commands,
                    *backup.commands[stop:],
                )
            }
        )
        selected = selected.model_copy(update={"finite_backup": backup})
        reference = _forecast_states(horizon, initial, backup.commands)
    return selected

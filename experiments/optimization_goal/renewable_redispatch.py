"""Bind frozen workflow inputs to the shared feeder redispatch solver."""

from oilfield_energy.modules.dispatch.api import (
    matches_feeder_redispatch_reference as matches_reference_state,
)
from oilfield_energy.modules.dispatch.highs import solve_feeder_redispatch
from oilfield_energy.modules.resources.contracts import DeviceState, TubeCommand
from oilfield_energy.workflows.single_execution.api import (
    prepare_feeder_redispatch_window,
)
from oilfield_energy.workflows.single_execution.contracts import UnifiedDomain

__all__ = ["matches_reference_state", "redispatch_renewable_window"]


def redispatch_renewable_window(
    domain: UnifiedDomain,
    start: int,
    commands: tuple[TubeCommand, ...],
    reference: tuple[DeviceState, ...],
    *,
    receiving_margin_mw: float,
    solver_seconds: float,
    allow_redistribution: bool = False,
    allow_storage_redistribution: bool = False,
) -> tuple[tuple[TubeCommand, ...], float]:
    window = prepare_feeder_redispatch_window(domain, start, commands, reference)
    return solve_feeder_redispatch(
        window,
        receiving_margin_mw=receiving_margin_mw,
        solver_seconds=solver_seconds,
        allow_redistribution=allow_redistribution,
        allow_storage_redistribution=allow_storage_redistribution,
    )

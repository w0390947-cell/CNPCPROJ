"""Feedback used to complete an explicitly accepted storage energy task."""

from pydantic import Field

from oilfield_energy.modules.resources.contracts import (
    TubeCommand,
    TubeValue,
)


class EnergyReturnPolicy(TubeValue, frozen=True):
    base: TubeCommand
    target_mwh: float
    charge_limit_mw: float = Field(ge=0)
    discharge_limit_mw: float = Field(ge=0)

    brake: bool = False

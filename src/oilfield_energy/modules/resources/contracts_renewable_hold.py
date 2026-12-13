"""Commands and reconstructed paths for native-second renewable holds."""

from typing import Literal

from pydantic import Field, model_validator

from .contracts_device import TubeCommand, TubeValue
from .contracts_sampling import CapabilityIntervention, MultiDevicePathSample, StoragePathEvidence

# Componentwise command-target reconstruction allowance in MW and Mvar.
RENEWABLE_RESPONSE_TOLERANCE = 1e-8


class RenewableHoldSchedule(TubeValue, frozen=True):
    """Commands in renewable ID order, with explicit common minute boundaries."""

    resource_ids: tuple[str, ...] = Field(min_length=1)
    seconds: tuple[int, ...] = Field(min_length=2)
    commands: tuple[TubeCommand, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def aligned(self) -> "RenewableHoldSchedule":
        count = len(self.resource_ids)
        if (
            len(set(self.resource_ids)) != count
            or self.seconds[0] < 0
            or self.seconds[0] >= 60
            or self.seconds[-1] not in (60, 120)
            or (self.seconds[-1] == 120 and 60 not in self.seconds)
            or any(a >= b for a, b in zip(self.seconds[:-1], self.seconds[1:], strict=True))
            or len(self.commands) != len(self.seconds) - 1
            or any(len(cmd.p_mw) != count or len(cmd.q_mvar) != count for cmd in self.commands)
        ):
            raise ValueError("renewable hold commands must share ordered IDs and minute boundaries")
        return self


class RenewableHeldMinuteTrace(TubeValue, frozen=True):
    """Complete minute reconstructed from commands on the declared resource model."""

    response_model: Literal["renewable-held-minute-v1"] = "renewable-held-minute-v1"
    resource_ids: tuple[str, ...] = Field(min_length=1)
    step_seconds: Literal[1] = 1
    duration_seconds: Literal[60] = 60
    samples: tuple[MultiDevicePathSample, ...]
    storage: dict[str, StoragePathEvidence]

    @property
    def interventions(self) -> tuple[CapabilityIntervention, ...]:
        # This response model requires a healthy minute with no availability clipping.
        return ()

    @model_validator(mode="after")
    def aligned(self) -> "RenewableHeldMinuteTrace":
        count = len(self.resource_ids)
        if (
            len(set(self.resource_ids)) != count
            or tuple(sample.elapsed_seconds for sample in self.samples) != tuple(range(61))
            or any(
                len(sample.state.p_mw) != count
                or len(sample.state.q_mvar) != count
                or sample.state.storage_energy_mwh.keys() != self.storage.keys()
                for sample in self.samples
            )
        ):
            raise ValueError("renewable hold replay must cover the identified native minute")
        return self

# pyright: strict
"""Experiment checks carry their scope; node checks are never full certificates."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

from oilfield_energy.modules.power_flow.contracts import ACBoxCertificate, PowerInterval
from oilfield_energy.modules.resources.contracts import TubeBox, TubeCommand
from oilfield_energy.workflows.cluster_execution.contracts import (
    ReserveClusterCertificate,
)


class PathValue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class TrialStep(PathValue):
    scope: Literal["full", "A2-E", "A2-N", "A2-EN"] = "full"
    minute: int
    endpoints: tuple[TubeBox, ...]
    paths: tuple[TubeBox, ...]
    networks: tuple[ACBoxCertificate, ...]
    start_networks: tuple[ACBoxCertificate, ...] = ()
    pcc_p_mw: PowerInterval
    pcc_q_mvar: PowerInterval


class TrialPath(PathValue):
    scope: Literal["full", "A2-E", "A2-N", "A2-EN"] = "full"
    context_id: str
    start_minute: int
    initial: tuple[TubeBox, ...]
    commands: tuple[tuple[TubeCommand, ...], ...]
    steps: tuple[TrialStep, ...]
    terminal: tuple[TubeBox, ...]
    terminal_commands: tuple[TubeCommand, ...]
    terminal_proof_digest: str

    @model_validator(mode="after")
    def aligned_path(self) -> "TrialPath":
        n = len(self.initial)
        if self.start_minute < 0 or not n or len(self.commands) != len(self.steps):
            raise ValueError("invalid path clock/step axes")
        if len(self.terminal) != n or len(self.terminal_commands) != n:
            raise ValueError("invalid terminal region axes")
        for i, (command, step) in enumerate(
            zip(self.commands, self.steps, strict=True)
        ):
            if step.minute != self.start_minute + i or step.scope != self.scope:
                raise ValueError("path clock/check scope differs")
            if any(
                len(x) != n
                for x in (command, step.endpoints, step.paths, step.networks)
            ):
                raise ValueError("path region axes differ")
        return self


class ReserveTrial(PathValue):
    scope: Literal["A2-E", "A2-N", "A2-EN"]
    start_minute: int
    end_minute: int
    certificate: ReserveClusterCertificate
    successor: TrialPath


def path_box_at(path: TrialPath, minute: int) -> tuple[TubeBox, ...]:
    offset = minute - path.start_minute
    if offset < 0:
        raise ValueError("deadline precedes path")
    return (
        path.initial
        if offset == 0
        else path.steps[offset - 1].endpoints
        if offset <= len(path.steps)
        else path.terminal
    )

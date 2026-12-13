# pyright: strict
"""Closed-loop independent object; controller certificates remain model-relative."""

from oilfield_energy.modules.power_flow.api import independent_ac_observation
from oilfield_energy.modules.resources.api import validation_device_path
from oilfield_energy.modules.resources.contracts import (
    TubeCommand,
    ValidationObjectSettings,
)
from oilfield_energy.workflows.cluster_execution.api import cluster_model_at

from .contracts import Commands, Decision, Frame, StepResult, StudyInput
from .physical_scope import single_storage_model
from .plant import advance_object, emergency_commands


class IndependentObject:
    """One instance per run; delayed commands use this run's executed history."""

    def __init__(self, settings: ValidationObjectSettings):
        self.settings = settings
        self.previous: Commands | None = None
        self.next_minute = 0
        self.description = (
            "E7 independent feedback object: "
            + settings.model_dump_json()
            + "; numerical observations do not certify continuous-time safety."
        )

    def __call__(self, study: StudyInput, frame: Frame, decision: Decision) -> StepResult:
        if frame.minute != self.next_minute:
            raise ValueError("independent object requires consecutive causal minutes")
        commands = decision.command or emergency_commands(study, frame)
        if decision.command is None:
            decision = decision.model_copy(update={"command": commands, "source": "emergency"})
        previous = self.previous or tuple(
            TubeCommand(p_mw=s.p_mw, q_mvar=s.q_mvar) for s in frame.states
        )
        paths = tuple(
            validation_device_path(
                single_storage_model(cluster_model_at(r, frame.minute)),
                s,
                u,
                self.settings,
                previous_command=old,
            )
            for r, s, u, old in zip(
                study.domain.regions, frame.states, commands, previous, strict=True
            )
        )
        row = advance_object(
            study,
            frame,
            decision,
            validation_paths=paths,
            network_observer=independent_ac_observation,
        )
        self.previous = commands
        self.next_minute += 1
        return row

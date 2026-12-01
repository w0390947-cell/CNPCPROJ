"""Certified finite-horizon initial-energy return injected into the existing P controller."""

from hashlib import sha256
from time import perf_counter
from collections.abc import Callable
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.resources.contracts import TubeState, TubeBox
from oilfield_energy.workflows.cluster_execution.api import (
    certify_cluster_physical_step,
)
from oilfield_energy.workflows.baseline_study.contracts import (
    StudyInput,
    Frame,
    Commands,
    TrialPath,
    TrialStep,
)
from .contracts_comparison import L1Request
from .targets import recovery_reference, storage_axis
from .projection import project_reference


def center(boxes: tuple[TubeBox, ...]) -> tuple[TubeState, ...]:
    return tuple(
        TubeState(
            p_mw=tuple((p.low + p.high) / 2 for p in b.p_mw),
            q_mvar=tuple((q.low + q.high) / 2 for q in b.q_mvar),
            energy_mwh=(b.energy_mwh.low + b.energy_mwh.high) / 2,
        )
        for b in boxes
    )


class InitialEnergyPath:
    def __init__(
        self,
        request: L1Request,
        baseline: Commands,
        goals: tuple[float, ...],
        *,
        clock: Callable[[], float] = perf_counter,
    ):
        self.request, self.baseline, self.goals = request, baseline, goals
        self.clock = clock

    def __call__(
        self, study: StudyInput, frame: Frame, prefix: tuple[Commands, ...]
    ) -> TrialPath:
        started = self.clock()
        deadline = len(study.observations)
        settings = self.request.search
        boxes = tuple(point_box(s) for s in frame.states)
        initial = boxes
        commands: list[Commands] = []
        steps: list[TrialStep] = []
        axes = tuple(storage_axis(r.devices) for r in study.domain.regions)

        def arrived() -> bool:
            return all(
                max(abs(b.energy_mwh.low - g), abs(b.energy_mwh.high - g))
                <= settings.return_tolerance_mwh
                and max(abs(b.p_mw[i].low), abs(b.p_mw[i].high))
                <= settings.stopped_tolerance_mw
                for b, g, i in zip(boxes, self.goals, axes, strict=True)
            )

        for minute in range(frame.minute, deadline):
            if self.clock() - started >= settings.projection_budget_seconds:
                raise TimeoutError(
                    "initial-energy return construction budget exhausted"
                )
            offset = minute - frame.minute
            if offset < len(prefix):
                command = prefix[offset]
            elif arrived():
                # The common target fixes storage energy and stopped P, not SVG Q.
                # Hold the reached reactive state while certifying the remaining horizon.
                command = tuple(
                    base.model_copy(update={"q_mvar": state.q_mvar})
                    for base, state in zip(self.baseline, center(boxes), strict=True)
                )
            else:
                states = center(boxes)
                predicted = Frame(
                    minute=minute,
                    states=states,
                    tasks=(),
                    observed=tuple(
                        r.forecasts[min(minute, len(r.forecasts) - 1)]
                        for r in study.domain.regions
                    ),
                )
                reference = recovery_reference(
                    study,
                    predicted,
                    self.goals,
                    reverse=self.request.direction == "charge",
                )
                attempts, selected, _, _ = project_reference(
                    study,
                    predicted,
                    self.baseline,
                    reference,
                    settings.model_copy(
                        update={
                            "projection_budget_seconds": max(
                                1e-6,
                                settings.projection_budget_seconds
                                - (self.clock() - started),
                            )
                        }
                    ),
                    None,
                    self.goals,
                    self.goals,
                    reverse=self.request.direction == "charge",
                )
                if selected is None:
                    raise ValueError(
                        "initial-energy continuation has no certified next action"
                    )
                command = attempts[selected].command
            certificate = certify_cluster_physical_step(
                study.domain, boxes, command, minute
            )
            steps.append(TrialStep.model_validate(certificate.model_dump()))
            commands.append(command)
            boxes = certificate.endpoints
        if len(prefix) > len(commands) or not arrived():
            raise ValueError(
                "initial-energy and stopped-power target unproven at original deadline"
            )
        # This digest binds a finite return obligation, not infinite service admission.
        proof = sha256(
            (
                self.request.model_dump_json()
                + repr(self.goals)
                + "".join(s.model_dump_json() for s in steps)
            ).encode()
        ).hexdigest()
        return TrialPath(
            context_id=study.domain.context_id,
            start_minute=frame.minute,
            initial=initial,
            commands=tuple(commands),
            steps=tuple(steps),
            terminal=boxes,
            terminal_commands=self.baseline,
            terminal_proof_digest=proof,
        )

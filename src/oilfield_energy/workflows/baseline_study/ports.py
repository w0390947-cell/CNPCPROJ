# pyright: strict
"""Injected solver and candidate providers; no future actual input is supplied."""

from typing import Protocol

from .contracts import (
    CandidateProposal,
    Commands,
    Decision,
    Frame,
    Selection,
    StepResult,
    StudyInput,
)
from .contracts_paths import TrialPath


class CandidateProvider(Protocol):
    def __call__(self, frame: Frame, seconds: float) -> CandidateProposal: ...


class PathBuilder(Protocol):
    """Explicit alternative terminal contract; returned paths must be certified."""

    def __call__(
        self, study: StudyInput, frame: Frame, prefix: tuple[Commands, ...]
    ) -> TrialPath: ...


class LibraryOptimizer(Protocol):
    def __call__(
        self, costs: tuple[float, ...], allowed: tuple[bool, ...], seconds: float
    ) -> Selection: ...


class ObjectExecutor(Protocol):
    """Physical feedback and observations, never a controller or plan repair."""

    description: str

    def __call__(
        self, study: StudyInput, frame: Frame, decision: Decision
    ) -> StepResult: ...

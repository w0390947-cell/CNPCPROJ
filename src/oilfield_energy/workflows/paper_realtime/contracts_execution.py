# pyright: strict
"""Asynchronous experiment records; none assert hardware hard-real-time safety."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from oilfield_energy.workflows.baseline_study.contracts import (
    CandidateProposal,
    DeadlineProof,
    DeadlineTask,
    Decision,
    Frame,
    Method,
    PaperPreparation,
    StudyInput,
    StudyResult,
    TrialPath,
)


class Value(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


LaunchMode = Literal["cold_process", "resident_cold", "resident_warm"]


class BudgetWindow(Value):
    start_minute: int = Field(ge=0)
    end_minute: int = Field(gt=0)
    seconds: float = Field(gt=0, le=3600)

    @model_validator(mode="after")
    def ordered(self) -> "BudgetWindow":
        if self.end_minute <= self.start_minute:
            raise ValueError("empty computation budget window")
        return self


class AsyncSettings(Value):
    version: Literal["wall-paced-paper-v1", "paper-computation-v2"] = (
        "paper-computation-v2"
    )
    execution_mode: Literal["asynchronous", "quality"] = "asynchronous"
    launch_mode: LaunchMode = "cold_process"
    budget_windows: tuple[BudgetWindow, ...] = ()
    wall_seconds_per_object_minute: float = Field(default=60, gt=0, le=60)
    poll_seconds: float = Field(default=0.05, gt=0, le=1)
    scheduling_tolerance_seconds: float = Field(default=0.1, gt=0)

    @model_validator(mode="after")
    def policy(self) -> "AsyncSettings":
        windows = sorted(self.budget_windows, key=lambda w: w.start_minute)
        if any(a.end_minute > b.start_minute for a, b in zip(windows, windows[1:])):
            raise ValueError("overlapping computation budget windows")
        if self.version == "wall-paced-paper-v1" and (
            self.launch_mode != "cold_process"
            or self.execution_mode != "asynchronous"
            or windows
        ):
            raise ValueError("new computation modes require v2 settings")
        return self

    def budget_at(self, minute: int, default: float) -> float:
        return next(
            (
                w.seconds
                for w in self.budget_windows
                if w.start_minute <= minute < w.end_minute
            ),
            default,
        )


class DecisionJob(Value):
    job_id: int = Field(ge=0)
    study: StudyInput
    method: Method
    frame: Frame
    retained: TrialPath | None
    proven_tasks: tuple[DeadlineTask, ...]
    proofs: tuple[DeadlineProof, ...]
    captured_reference: CandidateProposal | None = None
    budget_seconds: float | None = Field(default=None, gt=0)

    @property
    def budget(self) -> float:
        return (
            self.budget_seconds
            if self.budget_seconds is not None
            else self.study.settings.decision_budget_seconds
        )


class ComputationCase(Value):
    version: Literal["paper-computation-case-v1"] = "paper-computation-case-v1"
    label: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,119}$")
    preparation: PaperPreparation
    settings: AsyncSettings
    method: Method
    purpose: Literal["E4", "E8"]

    @model_validator(mode="after")
    def scope(self) -> "ComputationCase":
        if self.preparation.scenario.experiment == "E5":
            raise ValueError("computation cases do not support service calls")
        if self.purpose == "E4" and self.preparation.scenario.experiment != "E4":
            raise ValueError("E4 computation case requires the E4 scenario")
        return self


class ReferenceComputationCase(Value):
    version: Literal["paper-reference-computation-case-v1"] = (
        "paper-reference-computation-case-v1"
    )
    label: str
    preparation: PaperPreparation
    launch_mode: LaunchMode
    seconds: float = Field(default=3600, gt=0, le=3600)
    repetitions: int = Field(default=2, ge=2)


class AsyncDecisionRecord(Value):
    job_id: int
    submitted_minute: int
    elapsed_seconds: float = Field(ge=0)
    status: Literal["completed", "timeout", "worker_failed", "cancelled_at_end"]
    decision: Decision | None = None
    original_tasks: tuple[DeadlineTask, ...] = ()
    adopted_minute: int | None = None
    admission_seconds: float = Field(default=0, ge=0)
    rejection_reason: str = ""
    budget_seconds: float | None = Field(default=None, gt=0)
    fault_kinds: tuple[str, ...] = ()


class AsyncRunResult(Value):
    version: Literal["wall-paced-paper-result-v1", "paper-computation-result-v2"] = (
        "paper-computation-result-v2"
    )
    settings: AsyncSettings
    trajectory: StudyResult
    decisions: tuple[AsyncDecisionRecord, ...]
    object_elapsed_wall_seconds: float = Field(ge=0)
    scheduling_lateness_seconds: tuple[float, ...]
    timing_valid: bool
    actuation_rule: Literal[
        "next_minute_node_after_completed_decision_and_state_task_recheck",
        "paused_object_same_node_after_completed_decision_and_state_task_recheck",
    ] = "next_minute_node_after_completed_decision_and_state_task_recheck"
    hard_realtime_guarantee: Literal[False] = False

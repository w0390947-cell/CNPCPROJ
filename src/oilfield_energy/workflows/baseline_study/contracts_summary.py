# pyright: strict
"""Independent-run summaries with explicit censoring and missing observations."""

from typing import Literal

from .contracts_experiment import ExperimentValue


class RateSummary(ExperimentValue):
    criterion: str
    passed: int
    failed: int
    unknown: int
    not_applicable: int
    fraction: float | None
    wilson_ci95: tuple[float, float] | None


class MeanSummary(ExperimentValue):
    name: str
    observed_runs: int
    missing_runs: int
    mean: float | None
    bootstrap_ci95: tuple[float, float] | None


class RecoverySummary(ExperimentValue):
    task_id: str
    criterion: str
    observed_recoveries: int
    censored_or_unknown_runs: int
    runs_with_evaluation_gaps: int
    mean_observed_delay_minutes: float | None


class MarginOccurrence(ExperimentValue):
    constraint: str
    unit: str
    runs_with_observed_violation: int
    runs_with_unknown_observations: int
    applicable_runs: int
    observed_violation_fraction: float | None
    minimum_observed_margin: float | None
    maximum_observed_violation: float | None


class PaperSummary(ExperimentValue):
    version: Literal["paper-run-summary-v1"] = "paper-run-summary-v1"
    variant: str
    independent_runs: int
    seeds: tuple[int, ...]
    sources_sha256: tuple[str, ...]
    rates: tuple[RateSummary, ...]
    means: tuple[MeanSummary, ...]
    recovery: tuple[RecoverySummary, ...]
    margins: tuple[MarginOccurrence, ...]
    bootstrap_seed: int
    bootstrap_draws: int
    scope: Literal[
        "independent_complete_runs; recovery_means_observed_only; missing_not_zero"
    ] = "independent_complete_runs; recovery_means_observed_only; missing_not_zero"

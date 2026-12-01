# pyright: strict
"""Run-level aggregation; never treat minute samples as independent trials."""

from hashlib import sha256
from statistics import mean

from .contracts_metrics import PaperRunMetrics
from .contracts_summary import (
    MarginOccurrence,
    MeanSummary,
    PaperSummary,
    RateSummary,
    RecoverySummary,
)
from .statistics import binary_rate_interval, paired_mean_interval


def variant(row: PaperRunMetrics) -> str:
    return row.comparison.variant if row.comparison else row.method


def run_summary(
    rows: tuple[PaperRunMetrics, ...], *, seed: int, draws: int = 10000
) -> PaperSummary:
    if not rows or any(r.assessment is None for r in rows) or len({variant(r) for r in rows}) != 1:
        raise ValueError("one nonempty v4 variant required")
    if len({r.seed for r in rows}) != len(rows) or draws < 100:
        raise ValueError("distinct independent seeds and at least 100 draws required")
    reports = tuple(r.assessment for r in rows if r.assessment is not None)
    if len({(a.version, a.observation_mode) for a in reports}) != 1:
        raise ValueError("summary assessment versions or observation modes differ")
    groups = {
        (
            a.network_sha256,
            a.grid_context_sha256,
            a.reserve_mw,
            a.observation_minutes,
            tuple(
                (t.task_id, t.released_minute, t.deadline_minute, t.required_mw) for t in a.tasks
            ),
        )
        for a in reports
    }
    if (
        len(groups) != 1
        or len({r.inventory_value_cny_per_stored_mwh for r in rows}) != 1
        or len({r.comparison.case_id if r.comparison else r.run_id for r in rows}) != 1
    ):
        raise ValueError("summarize one external configuration and valuation at a time")
    rates: list[RateSummary] = []
    for criterion in (
        "task_physical_success",
        "e5_relative_1pct_return_success",
        "strict_control_success",
    ):
        values = tuple(str(getattr(a, criterion)) for a in reports)
        passed, failed, unknown, na = (
            values.count(v) for v in ("passed", "failed", "unknown", "not_applicable")
        )
        n = len(values) - na
        fraction = passed / n if n else None
        interval = binary_rate_interval(passed, n)
        rates.append(
            RateSummary(
                criterion=criterion,
                passed=passed,
                failed=failed,
                unknown=unknown,
                not_applicable=na,
                fraction=fraction,
                wilson_ci95=interval,
            )
        )
    means: list[MeanSummary] = []
    series = (
        (
            "inventory_adjusted_complete_cost_cny",
            tuple(r.inventory_adjusted_bill_cny for r in rows),
        ),
        (
            "certified_availability_fraction",
            tuple(a.availability.certified_fraction for a in reports),
        ),
        (
            "new_call_availability_fraction",
            tuple(a.availability.accepting_fraction for a in reports),
        ),
    )
    for name, sample in series:
        values = tuple(v for v in sample if v is not None)
        interval = (
            paired_mean_interval(values, (0.0,) * len(values), seed=seed, draws=draws)
            if values
            else None
        )
        means.append(
            MeanSummary(
                name=name,
                observed_runs=len(values),
                missing_runs=len(sample) - len(values),
                mean=interval[0] if interval else None,
                bootstrap_ci95=(interval[1], interval[2]) if interval else None,
            )
        )
    recovery: list[RecoverySummary] = []
    for task in reports[0].tasks:
        group = tuple(next(t for t in a.tasks if t.task_id == task.task_id) for a in reports)
        for criterion in ("energy", "power", "full"):
            values = tuple(
                int(v) - t.released_minute
                for t in group
                if (v := getattr(t, f"first_{criterion}_minute")) is not None
            )
            recovery.append(
                RecoverySummary(
                    task_id=task.task_id,
                    criterion=criterion,
                    observed_recoveries=len(values),
                    censored_or_unknown_runs=len(group) - len(values),
                    runs_with_evaluation_gaps=sum(
                        getattr(t, f"{criterion}_unknown_nodes") > 0 for t in group
                    ),
                    mean_observed_delay_minutes=mean(values) if values else None,
                )
            )
    margins: list[MarginOccurrence] = []
    for original in reports[0].margins:
        group = tuple(
            next(m for m in a.margins if m.constraint == original.constraint) for a in reports
        )
        minima = tuple(m.minimum for m in group if m.minimum is not None)
        applicable = sum(m.observed_samples + m.unknown_samples > 0 for m in group)
        violations = sum(
            m.maximum_violation is not None and m.maximum_violation > m.tolerance for m in group
        )
        margins.append(
            MarginOccurrence(
                constraint=original.constraint,
                unit=original.unit,
                runs_with_observed_violation=violations,
                runs_with_unknown_observations=sum(m.unknown_samples > 0 for m in group),
                applicable_runs=applicable,
                observed_violation_fraction=violations / applicable if applicable else None,
                minimum_observed_margin=min(minima) if minima else None,
                maximum_observed_violation=max(0.0, -min(minima)) if minima else None,
            )
        )
    return PaperSummary(
        variant=variant(rows[0]),
        independent_runs=len(rows),
        seeds=tuple(r.seed for r in rows),
        sources_sha256=tuple(sha256(r.model_dump_json().encode()).hexdigest() for r in rows),
        rates=tuple(rates),
        means=tuple(means),
        recovery=tuple(recovery),
        margins=tuple(margins),
        bootstrap_seed=seed,
        bootstrap_draws=draws,
    )

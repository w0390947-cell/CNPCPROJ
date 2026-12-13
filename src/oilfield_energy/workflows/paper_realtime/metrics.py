# pyright: strict
"""Aggregate recorded computation evidence; never reclassify an injected fault as latency."""

import json
from hashlib import sha256
from statistics import mean

from oilfield_energy.workflows.baseline_study.api import (
    paired_mean_interval,
    paper_run_metrics,
    successful_cost_subsets,
)
from oilfield_energy.workflows.baseline_study.contracts import (
    PaperAssessment,
    StudyInput,
)

from .contracts import AsyncRunResult
from .contracts_metrics import (
    ComputationMetrics,
    ComputationPair,
    ComputationResources,
    ComputationTiming,
)


def digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def distribution(values: tuple[float, ...]) -> ComputationTiming:
    ordered = sorted(values)

    def quantile(q: float) -> float | None:
        if not ordered:
            return None
        pos = (len(ordered) - 1) * q
        i = int(pos)
        return ordered[i] + (pos - i) * (
            ordered[min(i + 1, len(ordered) - 1)] - ordered[i]
        )

    return ComputationTiming(
        mean=mean(values) if values else None,
        count=len(values),
        p50=quantile(0.5),
        p95=quantile(0.95),
        p99=quantile(0.99),
        maximum=max(values) if values else None,
    )


def computation_metrics(
    study: StudyInput,
    result: AsyncRunResult,
    resources: ComputationResources,
    *,
    inventory_value: float,
    assessment: PaperAssessment | None = None,
) -> ComputationMetrics:
    physical = paper_run_metrics(
        study,
        result.trajectory,
        inventory_value_cny_per_stored_mwh=inventory_value,
        assessment=assessment,
    )
    if tuple(w.job_id for w in resources.workers) != tuple(
        d.job_id for d in result.decisions
    ):
        raise ValueError("resource job identities differ from computation records")
    if any(
        w.status is not None and w.status != r.status
        for w, r in zip(resources.workers, result.decisions, strict=True)
    ):
        raise ValueError("resource job status differs")
    common = study.model_dump(mode="json", exclude={"run_id", "preparation_notes"})
    common["settings"] = study.settings.model_dump(
        mode="json", exclude={"decision_budget_seconds", "mode"}
    )
    # End-of-experiment cancellation is right-censored, not a measured solve time.
    values = tuple(
        r.elapsed_seconds + r.admission_seconds
        for r in result.decisions
        if r.status != "cancelled_at_end"
    )
    jobs = len(result.decisions)
    timeout = sum(r.status == "timeout" for r in result.decisions)
    cpu: dict[int, float] = {}
    peaks: list[int] = []
    reused = 0
    missing = 0
    for item in resources.workers:
        usage = item.resource_usage
        if usage is None:
            missing += 1
            continue
        cpu[usage.process_id] = max(cpu.get(usage.process_id, 0), usage.cpu_seconds)
        if usage.peak_resident_bytes is not None:
            peaks.append(usage.peak_resident_bytes)
        reused += usage.numerical_reuse_exercised
    streak = maximum = continuation = 0
    adopted = {
        r.adopted_minute for r in result.decisions if r.adopted_minute is not None
    }
    for row in result.trajectory.steps:
        old = (
            row.decision.source in ("backup", "terminal") and row.minute not in adopted
        )
        continuation += old
        streak = streak + 1 if old else 0
        maximum = max(maximum, streak)
    return ComputationMetrics(
        variant=f"{physical.method}/{result.settings.execution_mode}/{result.settings.launch_mode}/s{study.settings.decision_budget_seconds:g}/{digest(result.settings.model_dump_json())[:12]}",
        common_input_sha256=digest(
            json.dumps(common, sort_keys=True, separators=(",", ":"))
        ),
        input_sha256=physical.input_sha256,
        result_sha256=digest(result.model_dump_json()),
        resources_sha256=digest(resources.model_dump_json()),
        settings=result.settings,
        default_budget_seconds=study.settings.decision_budget_seconds,
        physical=physical,
        end_to_end=distribution(values),
        completed_end_to_end=distribution(
            tuple(
                r.elapsed_seconds + r.admission_seconds
                for r in result.decisions
                if r.status == "completed"
            )
        ),
        jobs=jobs,
        completed=sum(r.status == "completed" for r in result.decisions),
        timeout=timeout,
        worker_failed=sum(r.status == "worker_failed" for r in result.decisions),
        cancelled=sum(r.status == "cancelled_at_end" for r in result.decisions),
        injected_timeouts=sum(
            "decision_timeout" in r.fault_kinds for r in result.decisions
        ),
        candidate_outage_jobs=sum(
            "candidate_unavailable" in r.fault_kinds for r in result.decisions
        ),
        adverse_candidate_jobs=sum(
            "adverse_candidate" in r.fault_kinds for r in result.decisions
        ),
        adverse_candidate_exercised_jobs=sum(
            r.decision is not None
            and r.decision.candidate is not None
            and r.decision.candidate.source == "declared-adverse-physical-candidate"
            for r in result.decisions
        ),
        admitted=sum(r.adopted_minute is not None for r in result.decisions),
        rejected_completed=sum(
            r.status == "completed" and r.adopted_minute is None
            for r in result.decisions
        ),
        timeout_rate=timeout / jobs if jobs else None,
        initialization_seconds=result.trajectory.initialization_seconds,
        resident_initialization_seconds=resources.resident_initialization_seconds,
        timing_valid=result.timing_valid,
        missing_worker_measurements=missing,
        known_worker_cpu_seconds=sum(cpu.values()),
        maximum_observed_process_peak_bytes=max(peaks) if peaks else None,
        numerical_reuse_jobs=reused,
        first_emergency_minute=next(
            (
                r.minute
                for r in result.trajectory.steps
                if r.decision.source == "emergency"
            ),
            None,
        ),
        maximum_backup_streak_minutes=maximum,
        continuation_minutes=continuation,
    )


def paired_computation_metrics(
    left: tuple[ComputationMetrics, ...],
    right: tuple[ComputationMetrics, ...],
    *,
    seed: int,
    draws: int = 10000,
) -> ComputationPair:
    if draws < 100:
        raise ValueError("at least 100 bootstrap draws required")

    def index(rows: tuple[ComputationMetrics, ...]) -> dict[int, ComputationMetrics]:
        if (
            not rows
            or len({r.variant for r in rows}) != 1
            or len({r.physical.seed for r in rows}) != len(rows)
        ):
            raise ValueError("one variant with distinct independent seeds required")
        return {r.physical.seed: r for r in rows}

    a, b = index(left), index(right)
    observed = {r.physical.assessment is not None for r in (*left, *right)}
    if len(observed) != 1:
        raise ValueError("paired computation assessment scopes differ")
    if a.keys() != b.keys() or left[0].variant == right[0].variant:
        raise ValueError("distinct variants with identical seed coverage required")
    pairs = tuple((a[k], b[k]) for k in sorted(a))
    if any(
        x.common_input_sha256 != y.common_input_sha256
        or x.physical.inventory_value_cny_per_stored_mwh
        != y.physical.inventory_value_cny_per_stored_mwh
        for x, y in pairs
    ):
        raise ValueError("paired computation external conditions differ")

    def interval(
        values: tuple[tuple[float, float], ...],
    ) -> tuple[float, float, float] | None:
        return (
            paired_mean_interval(
                tuple(x for x, _ in values),
                tuple(y for _, y in values),
                seed=seed,
                draws=draws,
            )
            if values
            else None
        )

    costs = tuple(
        (x.physical.inventory_adjusted_bill_cny, y.physical.inventory_adjusted_bill_cny)
        for x, y in pairs
        if x.physical.inventory_adjusted_bill_cny is not None
        and y.physical.inventory_adjusted_bill_cny is not None
    )
    return ComputationPair(
        version="paper-computation-pair-v2"
        if observed == {True}
        else "paper-computation-pair-v1",
        success_costs=successful_cost_subsets(
            tuple((x.physical, y.physical) for x, y in pairs), seed=seed, draws=draws
        )
        if observed == {True}
        else (),
        left=left[0].variant,
        right=right[0].variant,
        independent_runs=len(pairs),
        sources=tuple(
            (digest(x.model_dump_json()), digest(y.model_dump_json())) for x, y in pairs
        ),
        timeout_rate_difference=interval(
            tuple(
                (x.timeout_rate, y.timeout_rate)
                for x, y in pairs
                if x.timeout_rate is not None and y.timeout_rate is not None
            )
        ),
        mean_latency_difference=interval(
            tuple(
                (x.end_to_end.mean, y.end_to_end.mean)
                for x, y in pairs
                if x.end_to_end.mean is not None and y.end_to_end.mean is not None
            )
        ),
        complete_cost_difference=interval(costs),
        missing_cost_pairs=len(pairs) - len(costs),
        draws=draws,
        seed=seed,
    )

# pyright: strict
"""Independent aggregation of recorded evidence; never recomputes control proofs."""

from hashlib import sha256
from math import isfinite, sqrt

from .assessment import verify_assessment_identity
from .comparison import comparison_identity
from .contracts import StudyInput, StudyResult
from .contracts_assessment import PairedCostSubset, PaperAssessment
from .contracts_comparison import PairedComparisonSource, StudyComparison
from .contracts_metrics import PairedPaperMetrics, PaperRunMetrics, TimingDistribution
from .evaluation import evaluate_run
from .service_metrics import evaluate_service_delivery
from .service_statistics import paired_service_thresholds
from .statistics import paired_mean_interval


def timing_distribution(values: tuple[float, ...]) -> TimingDistribution:
    if any(not isfinite(v) or v < 0 for v in values):
        raise ValueError("invalid timing observation")
    if not values:
        return TimingDistribution(count=0)
    ordered = sorted(values)

    def quantile(q: float) -> float:
        position = q * (len(ordered) - 1)
        low = int(position)
        return ordered[low] + (position - low) * (
            ordered[min(low + 1, len(ordered) - 1)] - ordered[low]
        )

    return TimingDistribution(
        count=len(values),
        p50_seconds=quantile(0.5),
        p95_seconds=quantile(0.95),
        p99_seconds=quantile(0.99),
        maximum_seconds=ordered[-1],
    )


def paper_run_metrics(
    study: StudyInput,
    result: StudyResult,
    *,
    inventory_value_cny_per_stored_mwh: float,
    comparison: StudyComparison | None = None,
    assessment: PaperAssessment | None = None,
) -> PaperRunMetrics:
    if result.input_sha256 != sha256(study.model_dump_json().encode()).hexdigest():
        raise ValueError("metrics input/result identity mismatch")
    if not isfinite(inventory_value_cny_per_stored_mwh) or inventory_value_cny_per_stored_mwh < 0:
        raise ValueError("explicit nonnegative stored-energy valuation required")
    evaluation = evaluate_run(study, result)
    if assessment is not None:
        verify_assessment_identity(study, result, assessment)
    n = len(study.domain.regions)
    errors: list[list[float]] = [[] for _ in range(n)]
    cluster: list[float] = []
    missing = 0
    for record in result.service_records:
        for tick in record.ticks:
            if not tick.delivery:
                missing += n
                continue
            if len(tick.delivery) != n:
                raise ValueError("service observation region axes differ")
            row: list[float] = []
            for i, delivered in enumerate(tick.delivery):
                if delivered.delivered_up_mw is None:
                    missing += 1
                    continue
                bounds = delivered.delivered_up_mw
                error = (bounds.low + bounds.high) / 2 - delivered.requested_pcc_up_mw
                errors[i].append(error)
                row.append(error)
            if len(row) == n:
                cluster.append(sum(row))
    credit = inventory_value_cny_per_stored_mwh * sum(evaluation.inventory_change_mwh)
    failures = (
        evaluation.deadline_failed
        + evaluation.deadline_unknown
        + evaluation.physical_failed_minutes
        + evaluation.physical_unknown_minutes
    )
    all_services = len(result.service_records) == len(study.service_requests) and all(
        r.accepted and r.complete_delivery and r.returned_minute is not None
        for r in result.service_records
    )
    return PaperRunMetrics(
        version="paper-run-metrics-v4"
        if assessment
        else "paper-run-metrics-v3"
        if study.service_requests
        else "paper-run-metrics-v2"
        if comparison
        else "paper-run-metrics-v1",
        service_assessment=evaluate_service_delivery(study, result)
        if study.service_requests
        else None,
        comparison=comparison_identity(study, result, comparison) if comparison else None,
        assessment=assessment,
        run_id=result.run_id,
        seed=result.seed,
        method=result.method,
        input_sha256=result.input_sha256,
        complete_minutes=len(result.steps),
        service_and_safety_success=failures == 0 and all_services,
        observed_no_violations=all(
            s.samples
            and not s.violations
            and all(n is not None for sample in s.samples for n in sample.networks)
            for s in result.steps
        ),
        physical_failed_minutes=evaluation.physical_failed_minutes,
        physical_unknown_minutes=evaluation.physical_unknown_minutes,
        initial_guarantee_established=result.initial_path is not None
        and all(p.verdict == "passed" for p in result.initial_deadline_proofs),
        known_cost_subtotal_cny=sum(
            (s.purchase_cny or 0.0) + s.curtailment_cny + s.throughput_cny for s in result.steps
        ),
        missing_purchase_minutes=sum(s.purchase_cny is None for s in result.steps),
        complete_bill_cny=result.total_cost_cny,
        inventory_value_cny_per_stored_mwh=inventory_value_cny_per_stored_mwh,
        inventory_credit_cny=credit,
        inventory_adjusted_bill_cny=result.total_cost_cny - credit
        if result.total_cost_cny is not None
        else None,
        backup_minutes=sum(s.decision.source in ("backup", "terminal") for s in result.steps),
        emergency_minutes=sum(s.decision.source == "emergency" for s in result.steps),
        joint_recovery_attempts=sum(
            round.joint_network is not None
            for s in result.steps
            if s.decision.candidate is not None and s.decision.candidate.recovery is not None
            for round in s.decision.candidate.recovery.rounds
        ),
        candidate_rejections=sum(
            s.decision.candidate is not None
            and s.decision.candidate.commands is not None
            and s.decision.source not in ("economic", "corrected")
            for s in result.steps
        ),
        deadline_unknown=evaluation.deadline_unknown,
        deadline_failed=evaluation.deadline_failed,
        external_offers=len(study.service_requests),
        rejected_offers=sum(not r.accepted for r in result.service_records),
        service_rmse_mw_by_region=tuple(
            sqrt(sum(e * e for e in row) / len(row)) if row else None for row in errors
        ),
        service_max_error_mw_by_region=tuple(
            max(abs(e) for e in row) if row else None for row in errors
        ),
        service_cluster_rmse_mw=sqrt(sum(e * e for e in cluster) / len(cluster))
        if cluster
        else None,
        missing_delivery_observations=missing,
        decision_times=timing_distribution(tuple(s.decision.elapsed_seconds for s in result.steps)),
    )


def paired_paper_metrics(
    left: tuple[PaperRunMetrics, ...],
    right: tuple[PaperRunMetrics, ...],
    *,
    seed: int,
    draws: int = 10000,
) -> PairedPaperMetrics:
    if draws < 100:
        raise ValueError("at least 100 bootstrap draws required, including missing-cost reports")

    versions = {r.version for r in (*left, *right)}
    if len(versions) != 1:
        raise ValueError(
            "paired metrics must use one provenance version; regenerate from original inputs"
        )
    observed = versions == {"paper-run-metrics-v4"}
    services = {r.service_assessment is not None for r in (*left, *right)}
    if len(services) != 1:
        raise ValueError("service and non-service runs cannot be pooled")
    service = services == {True}
    comparison_modes = {r.comparison is not None for r in (*left, *right)}
    if len(comparison_modes) != 1:
        raise ValueError("paired metrics require consistent comparison provenance")
    modern = comparison_modes == {True}

    def label(row: PaperRunMetrics) -> str:
        return row.comparison.variant if row.comparison else row.method

    def index(
        rows: tuple[PaperRunMetrics, ...],
    ) -> dict[tuple[str, int], PaperRunMetrics]:
        if not rows or len({label(r) for r in rows}) != 1:
            raise ValueError("one nonempty method per paired sample required")
        if modern and len({r.comparison.case_id for r in rows if r.comparison}) != 1:
            raise ValueError("summarize each comparison case separately")
        result = {(r.comparison.case_id if r.comparison else r.run_id, r.seed): r for r in rows}
        if len(result) != len(rows):
            raise ValueError("duplicate run/seed would create pseudoreplication")
        if len({r.seed for r in rows}) != len(rows):
            raise ValueError(
                "repeated seeds across cases are not independent replicates; "
                "summarize each case separately"
            )
        return result

    a, b = index(left), index(right)
    if (modern or service or observed) and label(left[0]) == label(right[0]):
        raise ValueError("paired comparison requires distinct variants")
    if a.keys() != b.keys():
        raise ValueError("paired runs must have identical case/seed coverage")
    pairs = tuple((a[k], b[k]) for k in sorted(a))
    if any(
        (
            x.comparison.common_input_sha256 != y.comparison.common_input_sha256
            if x.comparison and y.comparison
            else x.input_sha256 != y.input_sha256
        )
        or x.inventory_value_cny_per_stored_mwh != y.inventory_value_cny_per_stored_mwh
        for x, y in pairs
    ):
        raise ValueError("paired external inputs/valuation differ")
    costs = tuple(
        (x.inventory_adjusted_bill_cny, y.inventory_adjusted_bill_cny)
        for x, y in pairs
        if x.inventory_adjusted_bill_cny is not None and y.inventory_adjusted_bill_cny is not None
    )
    interval = (
        paired_mean_interval(
            tuple(float(x) for x, _ in costs),
            tuple(float(y) for _, y in costs),
            seed=seed,
            draws=draws,
        )
        if costs
        else None
    )
    return PairedPaperMetrics(
        version="paper-paired-metrics-v4"
        if observed
        else "paper-paired-metrics-v3"
        if service
        else "paper-paired-metrics-v2"
        if modern
        else "paper-paired-metrics-v1",
        service_thresholds=paired_service_thresholds(
            tuple(
                (x.service_assessment, y.service_assessment)
                for x, y in pairs
                if x.service_assessment is not None and y.service_assessment is not None
            ),
            seed=seed,
            draws=draws,
        )
        if service
        else (),
        comparison_sources=tuple(
            PairedComparisonSource(
                case_id=x.comparison.case_id if x.comparison else x.run_id,
                seed=x.seed,
                common_input_sha256=x.comparison.common_input_sha256
                if x.comparison
                else x.input_sha256,
                left_metrics_sha256=sha256(x.model_dump_json().encode()).hexdigest(),
                right_metrics_sha256=sha256(y.model_dump_json().encode()).hexdigest(),
            )
            for x, y in pairs
            if x.comparison or service or observed
        ),
        success_costs=successful_cost_subsets(pairs, seed=seed, draws=draws) if observed else (),
        left=label(left[0]),
        right=label(right[0]),
        paired_runs=len(pairs),
        both_successful=sum(
            x.service_and_safety_success and y.service_and_safety_success for x, y in pairs
        ),
        left_unsuccessful=sum(not x.service_and_safety_success for x, _ in pairs),
        right_unsuccessful=sum(not y.service_and_safety_success for _, y in pairs),
        both_complete_costs=len(costs),
        missing_cost_pairs=len(pairs) - len(costs),
        cost_difference_mean_cny=interval[0] if interval else None,
        cost_difference_ci95_cny=(interval[1], interval[2]) if interval else None,
        bootstrap_draws=draws,
        bootstrap_seed=seed,
    )


def successful_cost_subsets(
    pairs: tuple[tuple[PaperRunMetrics, PaperRunMetrics], ...], *, seed: int, draws: int
) -> tuple[PairedCostSubset, ...]:
    scopes = {
        (r.assessment.version, r.assessment.observation_mode) if r.assessment else None
        for pair in pairs
        for r in pair
    }
    if len(scopes) > 1:
        raise ValueError("paired assessment versions or observation modes differ")
    subsets: list[PairedCostSubset] = []
    for criterion in (
        "task_physical_success",
        "e5_relative_1pct_return_success",
        "strict_control_success",
    ):
        passed = tuple(
            (x, y)
            for x, y in pairs
            if x.assessment
            and y.assessment
            and getattr(x.assessment, criterion) == getattr(y.assessment, criterion) == "passed"
        )
        complete = tuple(
            (x, y)
            for x, y in passed
            if x.inventory_adjusted_bill_cny is not None
            and y.inventory_adjusted_bill_cny is not None
        )
        interval = (
            paired_mean_interval(
                tuple(
                    float(x.inventory_adjusted_bill_cny)
                    for x, _ in complete
                    if x.inventory_adjusted_bill_cny is not None
                ),
                tuple(
                    float(y.inventory_adjusted_bill_cny)
                    for _, y in complete
                    if y.inventory_adjusted_bill_cny is not None
                ),
                seed=seed,
                draws=draws,
            )
            if complete
            else None
        )
        subsets.append(
            PairedCostSubset(
                criterion=criterion,
                both_successful=len(passed),
                complete_cost_pairs=len(complete),
                missing_cost_pairs=len(passed) - len(complete),
                difference_mean_cny=interval[0] if interval else None,
                difference_ci95_cny=(interval[1], interval[2]) if interval else None,
                paired_seeds=tuple(x.seed for x, _ in complete),
            )
        )
    return tuple(subsets)

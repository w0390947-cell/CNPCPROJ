# pyright: strict
"""Aggregate complete run records without duplicating physical evaluation rules."""

from .contracts import Evaluation, StudyInput, StudyResult


def evaluate_run(study: StudyInput, result: StudyResult) -> Evaluation:
    """No failure deletion or inventory monetization; replay before publication.

    Sampled violation durations are trapezoidal estimates, not continuous proofs.
    Empty task sets do not establish performance on recovery tasks.
    """
    if (
        len(result.steps) != len(study.observations)
        or tuple(t.task for t in result.tasks) != study.tasks
    ):
        raise ValueError(
            "evaluation requires complete object time and original obligations"
        )
    passed = sum(t.deadline_verdict == "passed" for t in result.tasks)
    failed = sum(t.deadline_verdict == "failed" for t in result.tasks)
    physical_failed = sum(s.physical_verdict == "failed" for s in result.steps)
    physical_unknown = sum(s.physical_verdict == "unknown" for s in result.steps)
    return Evaluation(
        external_offers=len(study.service_requests),
        accepted_offers=sum(r.accepted for r in result.service_records),
        completely_delivered_offers=sum(
            r.complete_delivery for r in result.service_records
        ),
        returned_offers=sum(
            r.returned_minute is not None for r in result.service_records
        ),
        method=result.method,
        object_minutes=len(result.steps),
        deadline_passed=passed,
        deadline_failed=failed,
        deadline_unknown=len(result.tasks) - passed - failed,
        physical_failed_minutes=physical_failed,
        physical_unknown_minutes=physical_unknown,
        service_withdrawn_minutes=sum(s.service_withdrawn for s in result.steps),
        complete_bill_cny=result.total_cost_cny,
        inventory_change_mwh=tuple(
            e - r.initial.energy_mwh
            for e, r in zip(result.end_energy_mwh, study.domain.regions, strict=True)
        ),
        max_voltage_excess_pu=max(s.max_voltage_excess_pu for s in result.steps),
        max_branch_excess_mva=max(s.max_branch_excess_mva for s in result.steps),
        max_energy_excess_mwh=max(s.max_energy_excess_mwh for s in result.steps),
        sampled_violation_seconds=sum(
            s.sampled_violation_seconds for s in result.steps
        ),
        sampled_ac_unknown_seconds=sum(
            s.sampled_ac_unknown_seconds for s in result.steps
        ),
        all_obligations_and_physics_certified=passed == len(result.tasks)
        and physical_failed == physical_unknown == 0
        and all(r.complete_delivery for r in result.service_records if r.accepted),
    )

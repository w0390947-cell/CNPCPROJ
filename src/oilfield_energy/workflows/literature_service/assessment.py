"""Read recorded same-target outcomes; do not turn a local search failure into infeasibility."""

from collections import Counter
from hashlib import sha256

from oilfield_energy.workflows.baseline_study.api import physical_constraint_margins
from oilfield_energy.workflows.baseline_study.contracts import StudyInput

from .contracts_comparison import L1Assessment, L1Comparison, L1RunAssessment


def assess_l1(study: StudyInput, comparison: L1Comparison) -> L1Assessment:
    digest = sha256(study.model_dump_json().encode()).hexdigest()
    if comparison.input_sha256 != digest or any(
        r.input_sha256 != digest
        or r.request != comparison.request
        or len(r.steps) != len(study.observations)
        for r in comparison.runs
    ):
        raise ValueError(
            "L1 assessment requires complete paired traces on the same input"
        )
    rows: list[L1RunAssessment] = []
    for run in comparison.runs:
        call = tuple(row for row in run.steps if row.requested_mw is not None)
        rows.append(
            L1RunAssessment(
                method=run.method,
                endpoint_tracking=run.endpoint_tracking,
                sampled_tracking=run.sampled_tracking,
                physical_certified=run.physical_certified,
                returned_at_deadline=run.returned_at_deadline,
                composite_success=run.endpoint_physical_return_success,
                first_return_minute=run.first_return_minute,
                recovery_minutes=None
                if run.first_return_minute is None
                else run.first_return_minute - len(call),
                maximum_endpoint_error_mw=run.maximum_endpoint_error_mw,
                maximum_sampled_error_mw=run.maximum_sampled_error_mw,
                call_energy_error_mwh=sum(
                    row.delivered_energy_mwh - row.requested_mw / 60
                    for row in call
                    if row.delivered_energy_mwh is not None
                    and row.requested_mw is not None
                )
                if all(row.delivered_energy_mwh is not None for row in call)
                else None,
                storage_correction_fraction=run.storage_correction_fraction,
                pcc_minus_storage_energy_mwh=run.pcc_minus_storage_energy_mwh,
                complete_bill_cny=run.complete_bill_cny,
                known_bill_cny=run.known_bill_cny,
                missing_bill_minutes=run.missing_bill_minutes,
                raw_reference_rejections=dict(
                    Counter(
                        row.attempts[0].reason
                        for row in run.steps
                        if row.attempts and not row.attempts[0].certified
                    )
                ),
                all_candidate_rejections=dict(
                    Counter(
                        a.reason
                        for row in run.steps
                        for a in row.attempts
                        if not a.certified
                    )
                ),
                exhausted_minutes=sum(row.candidate_exhausted for row in run.steps),
                p_fallback_minutes=sum(
                    row.decision is not None and row.decision.source == "backup"
                    for row in run.steps
                ),
                margins=physical_constraint_margins(
                    study, tuple(row.physical for row in run.steps)
                ),
            )
        )
    return L1Assessment(
        input_sha256=digest,
        comparison_sha256=sha256(comparison.model_dump_json().encode()).hexdigest(),
        direction=comparison.request.direction,
        network_condition=comparison.request.network_condition,
        seed=study.seed,
        request_peak_mw=max(comparison.request.search.discharge_requests_mw),
        runs=tuple(rows),
        complete_cost_difference_p_minus_dlr_cny=comparison.complete_cost_difference_p_minus_dlr_cny,
        common_success_cost_difference_p_minus_dlr_cny=comparison.common_success_cost_difference_p_minus_dlr_cny,
    )

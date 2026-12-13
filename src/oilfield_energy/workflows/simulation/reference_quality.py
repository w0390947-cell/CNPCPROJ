"""Project already recorded optimization and recovery evidence for simulation results."""

from collections.abc import Mapping, Sequence
from typing import Literal, cast

from ...modules.dispatch.contracts import (
    ACRecoveryEvidence,
    ComputationQualityPolicy,
    ComputationQualityReport,
    CoordinationBudgetEvidence,
    OptimizationQuality,
)
from .contracts_result import ValidationItem


def reference_quality(
    policy: ComputationQualityPolicy | None,
    optimized_details: Mapping[str, object],
    coordination: tuple[CoordinationBudgetEvidence, ...] = (),
    *,
    basis: Literal["centralized_reference", "day_ahead"] = "centralized_reference",
) -> tuple[ComputationQualityReport | None, list[ValidationItem]]:
    """Project recorded solver evidence into the same quality gates for both views."""
    if policy is None:
        return None, []
    attempts = tuple(
        OptimizationQuality.model_validate(q)
        for q in cast(Sequence[object], optimized_details["optimization_quality"])
    )
    recovery_evidence = optimized_details.get("ac_recovery")
    recovery = (
        ACRecoveryEvidence.model_validate(recovery_evidence)
        if recovery_evidence is not None
        else None
    )
    report = ComputationQualityReport(
        policy=policy,
        reference_optimizations={"optimized": attempts},
        reference_coordination=coordination,
        reference_ac_recovery={"optimized": recovery} if recovery is not None else {},
    )
    if not attempts:
        return report, []
    if recovery is not None:
        selected = (
            recovery.attempts[recovery.selected_attempt - 1] if recovery.selected_attempt else None
        )
        proven = recovery.original_optimality == "proven"
        check = ValidationItem(
            code="REFERENCE_OPTIMIZATION_QUALITY",
            label="参考优化最优性精度",
            passed=proven,
            scope="optimized",
            actual=selected.relative_gap
            if selected and selected.phase == "original_objective"
            else None,
            limit=policy.relative_gap,
            explanation="原目标精度已证明" if proven else "可行恢复计划；原经济目标最优性未证明",
            validation_basis=basis,
            assessment_status="passed" if proven else "unknown",
        )
        return report, [check]
    quality = attempts[-1]
    return report, [
        ValidationItem(
            code="REFERENCE_OPTIMIZATION_QUALITY",
            label="参考优化最优性精度",
            passed=quality.status == "satisfied",
            scope="optimized",
            actual=quality.attempts[quality.selected_attempt - 1].relative_gap,
            limit=quality.target_relative_gap,
            explanation=quality.status,
            validation_basis=basis,
            assessment_status="passed" if quality.status == "satisfied" else "unknown",
        )
    ]

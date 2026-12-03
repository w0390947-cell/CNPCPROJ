"""Project execution certificates and stop reasons without asserting point violations."""

from typing import Literal

from oilfield_energy.modules.power_flow.contracts import (
    EXECUTION_CHECKS,
    ExecutionNetworkAssessment,
    ExecutionNetworkCheck,
    ExecutionNetworkFinding,
    ExecutionNetworkStop,
)

from .contracts import SingleExecution, UnifiedStep


def first_noncertification(row: UnifiedStep) -> ExecutionNetworkFinding | None:
    trace = row.simulation
    if trace is not None:
        candidates = (*trace.network, *trace.interval_network)
        if trace.closing_network is not None:
            candidates = (*candidates, trace.closing_network)
        issue = min(
            (point for point in candidates if point.status == "unproven"),
            key=lambda point: point.elapsed_seconds,
            default=None,
        )
        if issue is not None:
            return ExecutionNetworkFinding(
                minute=row.step,
                sample_second=issue.elapsed_seconds,
                reason=issue.reason or "实际执行轨迹未获交流认证",
            )
    if row.external_failure:
        return ExecutionNetworkFinding(
            minute=row.step, sample_second=60, reason=row.external_failure
        )
    return None


def network_execution_stop(
    execution: SingleExecution,
    initial_stage: Literal["startup", "reference", "execution", "unknown"] = "unknown",
) -> ExecutionNetworkStop | None:
    proof = execution.unified
    if execution.completed_minutes == execution.total_minutes and (
        proof is None or proof.status == "passed"
    ):
        return None
    if proof is not None and proof.steps:
        last = proof.steps[-1]
        if last.external_failure:
            issue = first_noncertification(last)
            if issue is not None:
                return ExecutionNetworkStop(
                    stage="execution",
                    at=issue.model_copy(
                        update={"reason": proof.reason or last.external_failure}
                    ),
                )
    return ExecutionNetworkStop(
        stage="execution" if execution.completed_minutes else initial_stage,
        at=ExecutionNetworkFinding(
            minute=execution.completed_minutes,
            sample_second=0,
            reason=(proof.reason if proof else "")
            or execution.reason
            or "未执行完请求时段",
        ),
    )


def archived_network_assessment(
    execution: SingleExecution, sample_seconds: int
) -> ExecutionNetworkAssessment:
    proof = execution.unified
    traced = (
        tuple(row for row in proof.steps if row.simulation is not None) if proof else ()
    )
    unproven = tuple(
        finding for row in traced if (finding := first_noncertification(row))
    )
    return ExecutionNetworkAssessment(
        basis="archived_summary",
        requested_minutes=execution.total_minutes,
        completed_minutes=execution.completed_minutes,
        sample_seconds=sample_seconds,
        checks=tuple(
            ExecutionNetworkCheck(kind=kind, assessed_minutes=0, violation_minutes=0)
            for kind in EXECUTION_CHECKS
        ),
        unproven_minutes=len(unproven) if traced else None,
        first_unproven=unproven[0] if unproven else None,
        stop=network_execution_stop(execution),
    )

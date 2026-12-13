"""Project billing and network observations from committed execution evidence."""

import json
from typing import cast

from pydantic import ValidationError

from oilfield_energy.modules.power_flow.contracts import (
    EXECUTION_CHECKS,
    ExecutionNetworkAssessment,
    ExecutionNetworkCheck,
    ExecutionNetworkFinding,
    ExecutionNetworkStop,
)
from oilfield_energy.workflows.research_case.contracts import (
    OperatingEvidence,
    SingleFleetProfile,
)
from oilfield_energy.workflows.single_execution.api import (
    execution_bill,
    optimized_execution_bill,
)
from oilfield_energy.workflows.single_execution.contracts import (
    ExecutionBill,
    ExecutionCharges,
    SingleExecution,
)


def local_execution_bill(
    evidence: OperatingEvidence, comparison_inputs: str | None = None
) -> ExecutionBill:
    (rows,) = evidence.regions.values()
    charges = (
        ExecutionCharges(
            purchased_mwh=row.purchased_mwh,
            purchase_cost_cny=row.purchase_cost_cny,
            throughput_cost_cny=row.throughput_cost_cny,
        )
        for row in rows
    )
    return execution_bill(
        evidence.requested_minutes, len(rows), charges, comparison_inputs=comparison_inputs
    )


def archived_local_network_assessment(evidence: OperatingEvidence) -> ExecutionNetworkAssessment:
    (rows,) = evidence.regions.values()
    labels = {"voltage": "母线电压", "branch_capacity": "支路容量", "power_factor": "功率因数"}
    checks: list[ExecutionNetworkCheck] = []
    for kind in EXECUTION_CHECKS:
        label = labels.get(kind)
        matches = [i for i, row in enumerate(rows) if label in row.violations] if label else []
        checks.append(
            ExecutionNetworkCheck(
                kind=kind,
                assessed_minutes=len(rows) if label else 0,
                violation_minutes=len(matches),
                first=ExecutionNetworkFinding(minute=matches[0]) if matches else None,
            )
        )
    stop = (
        ExecutionNetworkStop(
            stage="execution",
            at=ExecutionNetworkFinding(minute=len(rows), reason=evidence.failure),
        )
        if evidence.failure
        else None
    )
    return ExecutionNetworkAssessment(
        basis="archived_summary",
        requested_minutes=evidence.requested_minutes,
        completed_minutes=len(rows),
        sample_seconds=evidence.sample_seconds,
        checks=tuple(checks),
        stop=stop,
    )


def archived_execution_bill(execution: SingleExecution) -> ExecutionBill | None:
    """Price stored paths only when the original execution tariff is identifiable."""
    unified = execution.unified
    if unified is None:
        return None
    domain = unified.domain
    if (
        domain.economic_rates is not None
        and len(domain.economic_prices_cny_per_mwh) == execution.total_minutes
    ):
        return optimized_execution_bill(
            execution,
            domain.economic_prices_cny_per_mwh,
            1,
            domain.economic_rates.storage_throughput_cny_per_mwh,
        )
    record = execution.input_record
    if record is None or record.snapshot_scope != "reference_and_execution":
        return None
    try:
        snapshot: object = json.loads(record.input_snapshot_json)
        if not isinstance(snapshot, dict):
            return None
        study_record = cast(dict[str, object], snapshot).get("study")
        if not isinstance(study_record, dict):
            return None
        study = SingleFleetProfile.model_validate(study_record)
    except (json.JSONDecodeError, ValidationError):
        return None
    if study.periods * study.step_minutes != execution.total_minutes:
        return None
    return optimized_execution_bill(
        execution, study.purchase_price, study.step_minutes, study.storage_throughput_cny_per_mwh
    )

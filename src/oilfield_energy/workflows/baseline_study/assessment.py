# pyright: strict
"""Explicit post-run certification at all observed nodes; never feeds the controller."""

import json
from hashlib import sha256

from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.workflows.cluster_execution.api import (
    TerminalCertificateCache,
    certify_full_reserve_box,
    cluster_terminal_contains,
)

from .budget import Budget
from .constraint_metrics import constraint_margins, linear_energy_margin
from .contracts import DeadlineTask, StudyInput, StudyResult
from .contracts_assessment import (
    AssessmentVerdict,
    AvailabilitySummary,
    PaperAssessment,
    ReadinessNode,
    RecoveryMilestone,
)
from .library import basic_reserve_components
from .service_metrics import evaluate_service_delivery


def digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def conjunction(values: tuple[str, ...]) -> AssessmentVerdict:
    if "failed" in values:
        return "failed"
    return "passed" if all(v == "passed" for v in values) else "unknown"


def verify_assessment_identity(
    study: StudyInput, result: StudyResult, report: PaperAssessment
) -> None:
    if report.input_sha256 != digest(study.model_dump_json()) or report.result_sha256 != digest(
        result.model_dump_json()
    ):
        raise ValueError("assessment input/result identity differs")


def assess_observations(
    study: StudyInput, result: StudyResult, *, independent_object: bool = False
) -> PaperAssessment:
    if result.input_sha256 != digest(study.model_dump_json()) or len(result.steps) != len(
        study.observations
    ):
        raise ValueError("assessment requires matching complete input/result")
    n = len(result.steps)
    states = tuple(s.before for s in result.steps) + (result.steps[-1].after,)
    nodes: list[ReadinessNode] = []
    terminal_verifier = TerminalCertificateCache()

    def components(minute: int, task: DeadlineTask) -> tuple[AssessmentVerdict, AssessmentVerdict]:
        row = basic_reserve_components(study, tuple(point_box(s) for s in states[minute]), task)
        if row is None:
            return "unknown", "unknown"
        return ("passed" if row[0] else "failed", "passed" if row[1] else "failed")

    for minute in range(n + 1):
        budget = Budget(study.settings.evaluation_budget_seconds)
        full: AssessmentVerdict = "unknown"
        witness: str | None = None
        reason = ""
        try:
            if independent_object:
                raise ValueError(
                    "independent object has no inherited declared-model reserve guarantee"
                )
            event = certify_full_reserve_box(
                study.domain,
                tuple(point_box(s) for s in states[minute]),
                minute,
                study.terminal,
                terminal_verifier=terminal_verifier,
            )
            budget.check()
            witness = digest(event.model_dump_json())
            full = "passed"
        except (ValueError, TimeoutError) as exc:
            reason = str(exc)
        readiness: tuple[tuple[AssessmentVerdict, AssessmentVerdict], ...] = tuple(
            components(
                minute,
                DeadlineTask(
                    task_id=f"assessment:{r.region}",
                    region=r.region,
                    direction="up",
                    released_minute=0,
                    deadline_minute=minute,
                    required_mw=r.required_reserve_mw,
                ),
            )
            if r.required_reserve_mw > 0
            else ("not_applicable", "not_applicable")
            for r in study.domain.regions
        )
        # At a call's start the accepted call occupies that minute; release occurs
        # at the observed release node. Missing accepted-call records stay unknown.
        occupied = any(
            r.accepted
            and r.start_minute <= minute
            and (r.released_minute is None or minute < r.released_minute)
            for r in result.service_records
        )
        missing_offer = any(
            o.start_minute <= minute
            and not any(r.call_id == o.call_id for r in result.service_records)
            for o in study.service_requests
        )
        nodes.append(
            ReadinessNode(
                minute=minute,
                energy=tuple(r[0] for r in readiness),
                power=tuple(r[1] for r in readiness),
                full=full,
                full_witness_sha256=witness,
                full_reason=reason,
                evaluation_seconds=budget.elapsed,
                occupied=occupied,
                accepting_new_request="failed"
                if occupied
                else "unknown"
                if missing_offer
                else full
                if cluster_terminal_contains(
                    study.domain, tuple(point_box(s) for s in states[minute]), study.terminal
                )
                else "failed",
            )
        )
    tasks: list[RecoveryMilestone] = []
    for task in study.tasks:
        axis = tuple(range(task.released_minute, n + 1))
        energy_power = {k: components(k, task) for k in axis}
        region = next(r for r in study.domain.regions if r.region == task.region)
        full_by_minute: dict[int, AssessmentVerdict] = {
            k: nodes[k].full if task.required_mw <= region.required_reserve_mw else "unknown"
            for k in axis
        }
        tasks.append(
            RecoveryMilestone(
                task_id=task.task_id,
                region=task.region,
                direction=task.direction,
                required_mw=task.required_mw,
                released_minute=task.released_minute,
                deadline_minute=task.deadline_minute,
                observation_end_minute=n,
                first_energy_minute=next((k for k in axis if energy_power[k][0] == "passed"), None),
                first_power_minute=next((k for k in axis if energy_power[k][1] == "passed"), None),
                first_full_minute=next((k for k in axis if full_by_minute[k] == "passed"), None),
                energy_unknown_nodes=sum(energy_power[k][0] == "unknown" for k in axis),
                power_unknown_nodes=sum(energy_power[k][1] == "unknown" for k in axis),
                full_unknown_nodes=sum(full_by_minute[k] == "unknown" for k in axis),
                deadline=full_by_minute.get(task.deadline_minute, "unknown"),
            )
        )
    physical = tuple(s.physical_verdict for s in result.steps)
    task_success = conjunction((*physical, *(t.deadline for t in tasks)))
    relative: AssessmentVerdict = "not_applicable"
    if study.service_requests:
        service = evaluate_service_delivery(study, result)
        calls: list[str] = []
        for event in service.events:
            verdict = next(t.delivery_and_return for t in event.thresholds if t.threshold == 0.01)
            calls.append("failed" if event.admission == "rejected" else verdict)
        relative = conjunction((task_success, *calls))
    strict = conjunction((*physical, *(t.deadline_verdict or "unknown" for t in result.tasks)))
    if study.service_requests and (
        len(result.service_records) != len(study.service_requests)
        or not all(
            r.accepted and r.complete_delivery and r.returned_minute is not None
            for r in result.service_records
        )
    ):
        strict = "unknown" if strict != "failed" else strict
    minutes = nodes[:-1]
    deadlines = {t.deadline_minute for t in study.tasks if t.released_minute == 0}
    return PaperAssessment(
        version="paper-observation-assessment-v2",
        input_sha256=result.input_sha256,
        result_sha256=digest(result.model_dump_json()),
        regions=tuple(r.region for r in study.domain.regions),
        reserve_mw=tuple(r.required_reserve_mw for r in study.domain.regions),
        network_sha256=digest(
            json.dumps(
                {
                    "networks": [r.network.model_dump(mode="json") for r in study.domain.regions],
                    "import": study.domain.import_limit_mw,
                    "pf": study.domain.pf_target,
                },
                sort_keys=True,
            )
        ),
        grid_context_sha256=digest(
            json.dumps(
                {
                    "devices": [
                        r.devices.model_dump(mode="json", exclude={"context_id"})
                        for r in study.domain.regions
                    ],
                    "initial": [r.initial.model_dump(mode="json") for r in study.domain.regions],
                    "forecasts": [
                        [f.model_dump(mode="json") for f in r.forecasts]
                        for r in study.domain.regions
                    ],
                    "reserve_policy": study.domain.reserve_policy.model_dump(mode="json")
                    if study.domain.reserve_policy
                    else None,
                    "delivery_policy": study.domain.delivery_policy.model_dump(mode="json")
                    if study.domain.delivery_policy
                    else None,
                    "settings": study.settings.model_dump(mode="json", exclude={"profile"}),
                    "faults": [f.model_dump(mode="json") for f in study.faults],
                    "releases": [f.model_dump(mode="json") for f in study.forecast_releases],
                    "tasks": [
                        (
                            t.task_id,
                            t.region,
                            t.direction,
                            t.released_minute,
                            t.replaces_task_id,
                        )
                        for t in study.tasks
                    ],
                    "observations": len(study.observations),
                    "forecast_prices": study.forecast_prices_cny_per_mwh,
                    "observation_mode": "independent_object"
                    if independent_object
                    else "declared_model",
                },
                sort_keys=True,
            )
        ),
        observation_mode="independent_object" if independent_object else "declared_model",
        grid_deadline_minute=next(iter(deadlines)) if len(deadlines) == 1 else None,
        observation_minutes=n,
        evaluation_budget_seconds_per_node=study.settings.evaluation_budget_seconds,
        nodes=tuple(nodes),
        tasks=tuple(tasks),
        availability=AvailabilitySummary(
            observed_minutes=n,
            certified_minutes=sum(r.full == "passed" for r in minutes),
            failed_minutes=sum(r.full == "failed" for r in minutes),
            unknown_minutes=sum(r.full == "unknown" for r in minutes),
            occupied_minutes=sum(r.occupied for r in minutes),
            accepting_minutes=sum(r.accepting_new_request == "passed" for r in minutes),
            certified_fraction=sum(r.full == "passed" for r in minutes) / n,
            accepting_fraction=sum(r.accepting_new_request == "passed" for r in minutes) / n,
        ),
        margins=constraint_margins(study, result)
        + (() if independent_object else (linear_energy_margin(study, result),)),
        task_physical_success=task_success,
        e5_relative_1pct_return_success=relative,
        strict_control_success=strict,
    )

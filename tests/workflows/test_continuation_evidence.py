"""Saved witnesses and original task deadlines are checked independently of search."""

import pytest

from oilfield_energy.modules.dispatch.contracts import ReserveRecoveryTask
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.workflows.cluster_execution.api import (
    ClusterSafetyController,
    replay_cluster_safety,
    verify_cluster_continuation,
)
from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyEvidence
from oilfield_energy.workflows.cluster_execution import safety_certificates
from oilfield_energy.workflows.cluster_execution.safety_verification import ContinuationVerifier
from tests.support.cluster_safety import observed, safety_domain


def task(controller, deadline=15, required=None):
    region = controller.domain.regions[0]
    return ReserveRecoveryTask(
        region=region.region,
        direction="up",
        first_minute=0,
        deadline_minute=deadline,
        last_observed_minute=0,
        required_mw=region.required_reserve_mw if required is None else required,
        status="unknown",
    )


def test_original_deadline_is_checked_even_before_uniform_reserve_gate():
    controller = ClusterSafetyController(safety_domain(0.5))
    with pytest.raises(ValueError, match="task original deadline 1"):
        verify_cluster_continuation(
            controller.domain, controller.plan, tasks=(task(controller, 1),)
        )
    assert verify_cluster_continuation(
        controller.domain, controller.plan, tasks=(task(controller),)
    ) == len(controller.plan.steps)


def test_initialization_rejects_late_domain_gate_that_misses_actual_task_deadline():
    domain = safety_domain(0.5)
    domain = domain.model_copy(
        update={
            "regions": tuple(
                r.model_copy(update={"recovery_deadline_minute": 30})
                for r in domain.regions
            )
        }
    )
    with pytest.raises(ValueError, match="task original deadline 15"):
        ClusterSafetyController(domain)


def test_terminal_hold_covers_task_deadline_beyond_finite_prefix():
    controller = ClusterSafetyController(safety_domain())
    assert not controller.plan.steps
    assert (
        verify_cluster_continuation(
            controller.domain, controller.plan, tasks=(task(controller, 100),)
        )
        == 0
    )
    with pytest.raises(ValueError, match="commitment"):
        verify_cluster_continuation(
            controller.domain, controller.plan, tasks=(task(controller, required=99),)
        )


@pytest.mark.parametrize(
    "field", ["paths", "endpoints", "terminal", "digest", "context"]
)
def test_unexecuted_witness_corruption_is_rejected(field):
    controller = ClusterSafetyController(safety_domain(0.5))
    plan = controller.plan
    if field in ("paths", "endpoints"):
        step = plan.steps[-1]
        boxes = list(getattr(step, field))
        energy = boxes[0].energy_mwh
        boxes[0] = boxes[0].model_copy(
            update={
                "energy_mwh": PowerInterval(low=energy.low, high=energy.high + 0.01)
            }
        )
        steps = (*plan.steps[:-1], step.model_copy(update={field: tuple(boxes)}))
        altered = plan.model_copy(update={"steps": steps})
    elif field == "terminal":
        altered = plan.model_copy(update={"terminal": plan.initial})
    elif field == "digest":
        altered = plan.model_copy(update={"terminal_proof_digest": "wrong"})
    else:
        altered = plan.model_copy(update={"context_id": "wrong"})
    with pytest.raises(ValueError):
        verify_cluster_continuation(controller.domain, altered)


def test_stored_task_history_is_verified_and_missing_legacy_history_is_explicit():
    controller = ClusterSafetyController(safety_domain(0.5))
    controller.advance(observed(controller.domain), None)
    evidence = controller.evidence()
    assert evidence.task_history and len(evidence.task_history) >= 6
    assert replay_cluster_safety(evidence) == 1
    changed = evidence.task_history[0].model_copy(update={"deadline_minute": 16})
    altered = evidence.model_copy(
        update={"task_history": (changed, *evidence.task_history[1:])}
    )
    with pytest.raises(ValueError, match="task history replay differs"):
        replay_cluster_safety(altered)
    raw = evidence.model_dump(mode="json")
    del raw["task_history"]
    legacy = ClusterSafetyEvidence.model_validate(raw)
    assert legacy.task_history is None
    assert replay_cluster_safety(legacy) == 1


def test_reused_terminal_proof_checks_each_witness_digest(monkeypatch):
    controller = ClusterSafetyController(safety_domain(0.5))
    verify_terminal = safety_certificates.certify_terminal
    calls = 0

    def counted(domain, commands):
        nonlocal calls
        calls += 1
        return verify_terminal(domain, commands)

    monkeypatch.setattr(safety_certificates, "certify_terminal", counted)
    verifier = ContinuationVerifier(controller.domain)
    assert verifier.verify(controller.plan) == len(controller.plan.steps)
    altered = controller.plan.model_copy(update={"terminal_proof_digest": "wrong"})
    with pytest.raises(ValueError, match="terminal proof digest differs"):
        verifier.verify(altered)
    assert calls == 1


def test_cached_candidate_cannot_ignore_a_changed_outstanding_commitment():
    controller = ClusterSafetyController(safety_domain())
    controller.certify_candidate(controller.terminal)
    pending = task(controller, required=99)
    controller.tasks[(pending.region, pending.direction)] = pending
    with pytest.raises(ValueError, match="commitment"):
        controller.certify_candidate(controller.terminal)

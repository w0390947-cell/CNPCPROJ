"""Asynchronous ownership/clock/admission tests; accelerated clocks prove no latency claim."""

from time import perf_counter, sleep
import json
import pytest

from oilfield_energy.bootstrap.adapters.paper_decision_worker import OwnedDecisionWorker
from oilfield_energy.workflows.baseline_study.contracts import Frame
from oilfield_energy.workflows.paper_realtime.api import (
    run_asynchronous,
    replay_asynchronous,
)
from oilfield_energy.workflows.paper_realtime.contracts import (
    AsyncSettings,
    DecisionJob,
)
from tests.support.baseline_study import small_study


from tests.support.paper_computation import Clock, Worker, controller


def test_completed_result_adopts_only_next_node_and_replays():
    study = small_study()
    clock = Clock()
    result = run_asynchronous(
        study,
        controller(study),
        Worker(clock),
        clock,
        AsyncSettings(wall_seconds_per_object_minute=1),
    )
    assert result.decisions[0].adopted_minute == 1
    assert result.trajectory.steps[0].decision.path == result.trajectory.initial_path
    assert result.object_elapsed_wall_seconds == pytest.approx(2)
    assert not result.timing_valid
    assert replay_asynchronous(study, result, controller(study)) == 2
    forged = result.model_copy(update={"timing_valid": True})
    with pytest.raises(ValueError, match="timing validity"):
        replay_asynchronous(study, forged, controller(study))


@pytest.mark.parametrize("fail", [False, True])
def test_worker_timeout_or_crash_keeps_object_and_old_policy_running(fail):
    study = small_study()
    study = study.model_copy(
        update={
            "settings": study.settings.model_copy(
                update={"decision_budget_seconds": 0.2}
            )
        }
    )
    clock = Clock()
    worker = Worker(clock, latency=10, fail=fail)
    result = run_asynchronous(
        study,
        controller(study),
        worker,
        clock,
        AsyncSettings(wall_seconds_per_object_minute=1),
    )
    assert all(
        r.status == ("worker_failed" if fail else "timeout") for r in result.decisions
    )
    assert all(r.adopted_minute is None for r in result.decisions)
    assert len(result.trajectory.steps) == 2
    assert all(
        r.decision.source in ("backup", "terminal") for r in result.trajectory.steps
    )
    assert replay_asynchronous(study, result, controller(study)) == 2
    assert worker.job is None


def test_new_obligation_rejects_delayed_proof():
    study = small_study()
    extra = study.tasks[0].model_copy(update={"task_id": "new", "released_minute": 1})
    study = study.model_copy(update={"tasks": (*study.tasks, extra)})
    clock = Clock()
    result = run_asynchronous(
        study,
        controller(study),
        Worker(clock),
        clock,
        AsyncSettings(wall_seconds_per_object_minute=1),
    )
    assert result.decisions[0].status == "completed"
    assert result.decisions[0].adopted_minute is None
    assert "task" in result.decisions[0].rejection_reason
    assert len(result.trajectory.tasks) == 2
    assert replay_asynchronous(study, result, controller(study)) == 2


def test_owned_process_success_and_bounded_stop(tmp_path):
    study = small_study()
    control = controller(study)
    frame = Frame(
        minute=0,
        states=tuple(r.initial for r in study.domain.regions),
        tasks=study.tasks,
        observed=study.observations[0],
    )
    control.initialize(frame)
    job = DecisionJob(
        job_id=0,
        study=study,
        method=control.method,
        frame=frame,
        retained=control.retained,
        proven_tasks=control.proven_tasks,
        proofs=control.proofs,
    )
    worker = OwnedDecisionWorker(tmp_path / "worker", None)
    try:
        worker.start(job)
        deadline = perf_counter() + 30
        answer = None
        while answer is None and perf_counter() < deadline:
            answer = worker.poll()
            sleep(0.05)
        assert answer is not None
        assert answer.minute == 0
        usage = json.loads(
            (tmp_path / "worker" / "0" / "resources.json").read_text(encoding="utf-8")
        )
        assert usage["worker_launch"] == "cold_process"
        assert usage["cpu_seconds"] > 0
        assert usage["peak_resident_bytes"] > 0
        worker.stop()
        worker.start(job.model_copy(update={"job_id": 1}))
        owned = worker.process
        assert owned is not None
        start = perf_counter()
        worker.stop()
        assert perf_counter() - start < 5
        assert owned.poll() is not None
    finally:
        worker.stop()


def test_owned_deadline_expires_without_coordinator_polling(tmp_path):
    study = small_study()
    study = study.model_copy(
        update={
            "settings": study.settings.model_copy(
                update={"decision_budget_seconds": 0.001}
            )
        }
    )
    frame = Frame(
        minute=0,
        states=tuple(r.initial for r in study.domain.regions),
        tasks=study.tasks,
        observed=study.observations[0],
    )
    job = DecisionJob(
        job_id=0,
        study=study,
        method="P-common",
        frame=frame,
        retained=None,
        proven_tasks=(),
        proofs=(),
    )
    worker = OwnedDecisionWorker(tmp_path / "timeout", None)
    try:
        worker.start(job)
        process = worker.process
        assert process is not None
        # Wait for the owned process handle only; do not call the adapter poll.
        process.wait(timeout=6)
        with pytest.raises(TimeoutError, match="deadline"):
            worker.poll()
    finally:
        worker.stop()

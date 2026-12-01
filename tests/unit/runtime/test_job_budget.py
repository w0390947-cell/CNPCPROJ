"""Total-budget decisions use injected time, independently of solver speed."""

from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from oilfield_energy.runtime.job_budget import JobExecutionLimits, JobExecutionRecord
from oilfield_energy.runtime.worker_deadline import WorkerDeadline


@pytest.mark.parametrize(
    "field,value",
    [
        ("total_seconds", 0),
        ("total_seconds", -1),
        ("total_seconds", True),
        ("total_seconds", float("inf")),
        ("total_seconds", float("nan")),
        ("max_queued_jobs", True),
        ("max_queued_jobs", 1.5),
        ("max_queued_jobs", 0),
        ("watchdog_interval_seconds", 2),
    ],
)
def test_execution_limits_reject_invalid_values(field, value):
    with pytest.raises(ValueError):
        JobExecutionLimits.model_validate({field: value})


def test_execution_record_roundtrip_retains_original_deadline_and_limits():
    admitted = datetime(2026, 11, 8, tzinfo=timezone.utc)
    record = JobExecutionRecord(
        job_id="a" * 32,
        limits=JobExecutionLimits(total_seconds=12),
        admitted_at=admitted,
        deadline_at=admitted + timedelta(seconds=12),
    )
    assert JobExecutionRecord.model_validate_json(record.model_dump_json()) == record
    with pytest.raises(ValueError, match="timezone"):
        JobExecutionRecord.model_validate(
            {**record.model_dump(), "admitted_at": admitted.replace(tzinfo=None)}
        )
    with pytest.raises(ValueError, match="disagrees"):
        JobExecutionRecord.model_validate(
            {**record.model_dump(), "deadline_at": admitted + timedelta(seconds=13)}
        )


@pytest.fixture
def deadline_factory(monkeypatch):
    # Exercise public arbitration without scheduling or real time in a unit test.
    thread = Mock()
    thread.is_alive.return_value = False
    monkeypatch.setattr(
        "oilfield_energy.runtime.worker_deadline.Thread", Mock(return_value=thread)
    )
    clock = [0.0]
    process = Mock(stdin=None)
    supervisor = WorkerDeadline(process, 10.0, clock=lambda: clock[0])
    yield supervisor, clock, process
    supervisor.stop()


def test_completion_claim_before_deadline_is_stable(deadline_factory):
    supervisor, clock, _ = deadline_factory
    clock[0] = 9.99
    assert supervisor.try_complete()
    clock[0] = 20
    assert supervisor.try_complete()
    assert not supervisor.expired


def test_exact_deadline_rejects_completion(deadline_factory):
    supervisor, clock, _ = deadline_factory
    clock[0] = 10
    assert not supervisor.try_complete()
    assert supervisor.expired


def test_stopped_supervisor_cannot_later_claim_completion(deadline_factory):
    supervisor, _, process = deadline_factory
    supervisor.stop()
    assert not supervisor.try_complete()
    process.wait.assert_called()

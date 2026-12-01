"""Shutdown order and finite fallback budgets, independent of wall-clock speed."""

import subprocess
from io import BytesIO
from unittest.mock import Mock

import pytest

from oilfield_energy.runtime.worker_process import (
    WorkerShutdownBudget,
    stop_owned_worker,
)


def test_owner_pipe_is_closed_before_waiting_and_no_signal_is_needed():
    pipe = BytesIO()
    process = Mock(stdin=pipe)

    def wait(*, timeout):
        assert pipe.closed
        assert timeout == 1
        return 74

    process.wait.side_effect = wait
    stop_owned_worker(process)
    process.terminate.assert_not_called()
    process.kill.assert_not_called()


def test_unresponsive_worker_uses_ordered_bounded_fallbacks():
    process = Mock(stdin=BytesIO())
    process.wait.side_effect = [
        subprocess.TimeoutExpired("worker", 1),
        subprocess.TimeoutExpired("worker", 2),
        -9,
    ]
    stop_owned_worker(process, WorkerShutdownBudget(1, 2, 3))
    assert process.method_calls == [
        ("wait", (), {"timeout": 1}),
        ("terminate", (), {}),
        ("wait", (), {"timeout": 2}),
        ("kill", (), {}),
        ("wait", (), {"timeout": 3}),
    ]


def test_final_timeout_propagates_instead_of_claiming_stopped():
    process = Mock(stdin=BytesIO())
    process.wait.side_effect = subprocess.TimeoutExpired("worker", 1)
    with pytest.raises(subprocess.TimeoutExpired):
        stop_owned_worker(process)
    process.kill.assert_called_once()


@pytest.mark.parametrize("seconds", [0, -1, float("inf"), float("nan")])
def test_shutdown_budget_rejects_nonpositive_or_nonfinite_seconds(seconds):
    with pytest.raises(ValueError):
        WorkerShutdownBudget(revoke_seconds=seconds)

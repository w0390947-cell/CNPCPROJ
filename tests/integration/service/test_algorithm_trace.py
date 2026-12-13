import pytest

from oilfield_energy.live_journal import LiveJournal, read_live
from oilfield_energy.modules.dispatch.adapters.interval_scip import _solve
from oilfield_energy.modules.dispatch.adapters.interval_trace import IntervalTrace
from oilfield_energy.modules.dispatch.adapters.misocp_execution import optimize_misocp_model
from oilfield_energy.modules.dispatch.contracts import IntervalNoSolution
from oilfield_energy.runtime.algorithm_trace import AlgorithmTrace, AlgorithmTraceBatch


@pytest.mark.parametrize("fails", [False, True])
def test_solver_records_active_boundary_and_closes_on_error(tmp_path, fails):
    journal = LiveJournal(tmp_path, channel="algorithm")
    trace = AlgorithmTrace(journal.publish)

    class Solver:
        def optimizeNogil(self):
            active = read_live(tmp_path, channel="algorithm")["events"]
            assert [event["kind"] for event in active] == ["start", "transfer", "start"]
            assert active[-1]["node"] == "scip"
            if fails:
                raise FloatingPointError("solver interrupted")

    if fails:
        with trace.span("rolling", minute=15, region="SC"), pytest.raises(
            RuntimeError, match="SCIP numerical solve failed"
        ):
            optimize_misocp_model(Solver(), trace, "misocp")
    else:
        with trace.span("rolling", minute=15, region="SC"):
            optimize_misocp_model(Solver(), trace, "misocp")
    events = AlgorithmTraceBatch.model_validate(
        read_live(tmp_path, channel="algorithm")
    ).events
    assert events[3].operation_id == events[2].operation_id
    assert events[3].outcome == ("error" if fails else "returned")
    assert len(events) == (5 if fails else 6)
    assert all((event.minute, event.region) == (15, "SC") for event in events)


def test_history_cursor_is_bound_to_attempt_and_live_channel_is_unchanged(tmp_path):
    assert not read_live(tmp_path, channel="algorithm")["events"]
    live = LiveJournal(tmp_path)
    live.publish({"kind": "phase", "minute": 0})
    journal = LiveJournal(tmp_path, channel="algorithm")
    trace = AlgorithmTrace(journal.publish)
    for minute in range(129):
        trace.handoff("devices", "feedback", "cycle_feedback", minute=minute)

    page = read_live(tmp_path, channel="algorithm")
    assert (page["cursor"], page["more"]) == (128, True)
    next_page = read_live(tmp_path, page["cursor"], page["stream"], channel="algorithm")
    assert next_page["events"][0]["minute"] == 128
    assert next_page["more"] is False
    assert read_live(tmp_path)["events"][0]["kind"] == "phase"

    replacement = LiveJournal(tmp_path, channel="algorithm")
    AlgorithmTrace(replacement.publish).stage("inputs")
    reopened = read_live(tmp_path, page["cursor"], page["stream"], channel="algorithm")
    assert reopened["stream"] != page["stream"]
    assert reopened["events"][0]["sequence"] == 1


@pytest.mark.parametrize("sdk_error", [False, True])
def test_interval_scip_records_real_call_and_separates_infeasibility_from_sdk_error(tmp_path, sdk_error):
    trace = IntervalTrace(AlgorithmTrace(LiveJournal(tmp_path, channel="algorithm").publish), 15, "A")

    class Solver:
        def optimizeNogil(self):
            events = read_live(tmp_path, channel="algorithm")["events"]
            assert events[-1]["kind"] == "start" and events[-1]["node"] == "scip"
            if sdk_error:
                raise FloatingPointError("interrupted")

        def getStatus(self):
            return "infeasible"

        def getNSols(self):
            return 0

    with pytest.raises(FloatingPointError if sdk_error else IntervalNoSolution):
        _solve(Solver(), trace)
    events = read_live(tmp_path, channel="algorithm")["events"]
    ends = [e for e in events if e["kind"] == "finish"]
    assert [(e["node"], e["outcome"]) for e in ends] == [("scip", "error" if sdk_error else "returned")]
    data = [e["data"] for e in events if e["kind"] == "transfer"]
    assert data == (["optimization_model"] if sdk_error else ["optimization_model", "solver_status"])
    assert all((e["minute"], e["region"]) == (15, "A") for e in events)

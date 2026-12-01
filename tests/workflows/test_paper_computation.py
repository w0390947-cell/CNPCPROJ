"""Real owned processes and analytical clocks test distinct computation claims."""

import json
from hashlib import sha256
from time import perf_counter, sleep

import pytest

from oilfield_energy.bootstrap.adapters.paper_decision_worker import OwnedDecisionWorker
from oilfield_energy.bootstrap.experiments import main
from oilfield_energy.workflows.baseline_study.contracts import ExperimentFault, Frame
from oilfield_energy.workflows.paper_realtime.api import (
    computation_matrix,
    computation_metrics,
    paired_computation_metrics,
    replay_asynchronous,
    run_asynchronous,
)
from oilfield_energy.workflows.paper_realtime.contracts import (
    AsyncRunResult,
    AsyncSettings,
    BudgetWindow,
    ComputationMetrics,
    ComputationResources,
    DecisionJob,
)
from tests.support.baseline_study import small_study
from tests.support.paper_computation import Clock, Worker, controller


def job_for(study, number=0, seconds=None):
    control = controller(study)
    frame = Frame(
        minute=0,
        states=tuple(r.initial for r in study.domain.regions),
        tasks=study.tasks,
        observed=study.observations[0],
    )
    control.initialize(frame)
    return DecisionJob(
        job_id=number,
        study=study,
        method="P-common",
        frame=frame,
        retained=control.retained,
        proven_tasks=control.proven_tasks,
        proofs=control.proofs,
        budget_seconds=seconds,
    )


def receive(worker):
    limit = perf_counter() + 30
    while perf_counter() < limit:
        result = worker.poll()
        if result is not None:
            worker.finish()
            return result
        sleep(0.01)
    raise AssertionError("worker did not complete")


@pytest.mark.parametrize("launch", ["cold_process", "resident_cold", "resident_warm"])
def test_real_owned_launch_modes_and_timeout_recovery(tmp_path, launch):
    study = small_study()
    worker = OwnedDecisionWorker(tmp_path / "workers", None, launch)
    worker.initialize(30)
    try:
        observations = []
        for number in (0, 1):
            worker.start(job_for(study, number))
            answer = receive(worker)
            assert answer.path is not None
            observations.append(
                json.loads((tmp_path / f"workers/{number}/resources.json").read_text())
            )
        assert observations[0]["worker_launch"] == launch
        if launch != "cold_process":
            assert observations[0]["process_id"] == observations[1]["process_id"]
            assert observations[1]["prior_jobs_in_process"] == 1
        else:
            assert observations[1]["prior_jobs_in_process"] == 0
        assert not observations[1][
            "numerical_reuse_exercised"
        ]  # fixture has no convex solver cache
        worker.start(job_for(study, 2, 0.000001))
        process = worker.process
        process.wait(timeout=6)
        with pytest.raises(TimeoutError):
            worker.poll()
        worker.stop()
        worker.start(job_for(study, 3))
        assert receive(worker).path is not None
    finally:
        worker.stop()


def test_real_budget_window_differs_from_injected_exception_and_replays(tmp_path):
    from oilfield_energy.workflows.baseline_study.api import replay_study

    study = small_study(3)
    clock = Clock()
    result = run_asynchronous(
        study,
        controller(study),
        Worker(clock, latency=0.4),
        clock,
        AsyncSettings(
            wall_seconds_per_object_minute=1,
            budget_windows=(BudgetWindow(start_minute=0, end_minute=1, seconds=0.1),),
        ),
    )
    assert result.decisions[0].status == "timeout"
    assert result.decisions[0].fault_kinds == ()
    # A trajectory projection checks physical/task evidence, not worker origin.
    assert replay_study(study, result.trajectory) == 3
    assert replay_asynchronous(study, result, controller(study)) == 3
    unowned = result.model_copy(
        update={
            "decisions": tuple(
                record.model_copy(update={"adopted_minute": None}) for record in result.decisions
            )
        }
    )
    with pytest.raises(ValueError, match="owned-worker origin"):
        replay_asynchronous(study, unowned, controller(study))
    # The documented projection -> assess -> figures route remains supported.
    (tmp_path / "input.json").write_text(study.model_dump_json(), encoding="utf-8")
    (tmp_path / "trajectory.json").write_text(result.trajectory.model_dump_json(), encoding="utf-8")
    main(
        [
            "assess",
            str(tmp_path / "input.json"),
            str(tmp_path / "trajectory.json"),
            "--output",
            str(tmp_path / "assessment.json"),
        ]
    )
    main(
        [
            "trace-figures",
            str(tmp_path / "input.json"),
            str(tmp_path / "trajectory.json"),
            "--assessments",
            str(tmp_path / "assessment.json"),
            "--output",
            str(tmp_path / "figures"),
        ]
    )
    manifest = json.loads((tmp_path / "figures/manifest.json").read_bytes())
    assert manifest["replayed_steps"] == [3] and manifest["source_unchanged"]
    injected = study.model_copy(
        update={"faults": (ExperimentFault(kind="decision_timeout", start_minute=0, end_minute=1),)}
    )
    clock = Clock()
    other = run_asynchronous(
        injected,
        controller(injected),
        Worker(clock),
        clock,
        AsyncSettings(wall_seconds_per_object_minute=1),
    )
    assert other.decisions[0].status == "completed"
    assert other.decisions[0].fault_kinds == ("decision_timeout",)
    assert "injected" in other.decisions[0].decision.reason
    assert replay_asynchronous(injected, other, controller(injected)) == 3


@pytest.mark.parametrize("method", ["P-common", "B1-common", "B2-common", "B3-common"])
def test_quality_same_node_adoption_and_real_candidate_outage(method):
    study = small_study(2)
    study = study.model_copy(
        update={
            "faults": (ExperimentFault(kind="candidate_unavailable", start_minute=1, end_minute=2),)
        }
    )
    clock = Clock()
    result = run_asynchronous(
        study,
        controller(study, method),
        Worker(clock),
        clock,
        AsyncSettings(execution_mode="quality"),
    )
    assert result.decisions[0].adopted_minute == 0
    assert result.decisions[1].decision.candidate.source == "candidate-service-unavailable"
    assert not result.timing_valid and result.trajectory.initial_path is not None
    assert replay_asynchronous(study, result, controller(study, method)) == 2


def test_matrices_and_invalid_windows_are_explicit():
    e8, e4 = computation_matrix("E8"), computation_matrix("E4")
    assert len(e8) == 576 and len(e4) == 300
    assert len({r.label for r in (*e8, *e4)}) == len(e8) + len(e4)
    assert {r.preparation.region_copies for r in e8} == {1, 2, 4, 8}
    assert {r.settings.launch_mode for r in e8} == {
        "cold_process",
        "resident_cold",
        "resident_warm",
    }
    assert all(
        r.settings.execution_mode
        == ("quality" if r.preparation.decision_budget_seconds == 3600 else "asynchronous")
        for r in e8
    )
    assert all(f.kind != "decision_timeout" for r in e4 for f in r.preparation.scenario.faults)
    assert {w.seconds for r in e4 for w in r.settings.budget_windows} == {
        1,
        5,
        15,
        30,
        45,
    }
    with pytest.raises(ValueError, match="overlapping"):
        AsyncSettings(
            budget_windows=(
                BudgetWindow(start_minute=0, end_minute=2, seconds=1),
                BudgetWindow(start_minute=1, end_minute=3, seconds=1),
            )
        )
    with pytest.raises(ValueError, match="v2"):
        AsyncSettings(version="wall-paced-paper-v1", launch_mode="resident_warm")


def test_historical_async_envelope_keeps_its_old_semantics():
    study = small_study(2)
    clock = Clock()
    current = run_asynchronous(
        study,
        controller(study),
        Worker(clock),
        clock,
        AsyncSettings(wall_seconds_per_object_minute=1),
    )
    payload = current.model_dump(mode="json")
    payload["version"] = "wall-paced-paper-result-v1"
    payload["settings"]["version"] = "wall-paced-paper-v1"
    for key in ("execution_mode", "launch_mode", "budget_windows"):
        payload["settings"].pop(key)
    for record in payload["decisions"]:
        record.pop("budget_seconds")
        record.pop("fault_kinds")
    old = AsyncRunResult.model_validate(payload)
    assert old.settings.launch_mode == "cold_process"
    assert old.settings.execution_mode == "asynchronous"
    assert replay_asynchronous(study, old, controller(study)) == 2


def test_metrics_count_resident_cpu_once_and_keep_missing_measurements():
    study = small_study(3)
    clock = Clock()
    result = run_asynchronous(
        study,
        controller(study),
        Worker(clock),
        clock,
        AsyncSettings(execution_mode="quality"),
    )
    resources = ComputationResources.model_validate(
        {
            "workers": [
                {
                    "job_id": 0,
                    "resource_usage": {
                        "process_id": 5,
                        "cpu_seconds": 2,
                        "peak_resident_bytes": 100,
                    },
                },
                {
                    "job_id": 1,
                    "resource_usage": {
                        "process_id": 5,
                        "cpu_seconds": 3,
                        "peak_resident_bytes": 200,
                    },
                },
                {"job_id": 2, "resource_usage": None},
            ]
        }
    )
    report = computation_metrics(study, result, resources, inventory_value=280)
    assert report.known_worker_cpu_seconds == 3 and report.missing_worker_measurements == 1
    assert report.maximum_observed_process_peak_bytes == 200
    assert 0.2 <= report.end_to_end.mean <= 0.25  # polling quantization remains counted
    other = report.model_copy(update={"variant": "other", "timeout_rate": 1})
    pair = paired_computation_metrics((report,), (other,), seed=9, draws=100)
    assert pair.independent_runs == 1 and pair.timeout_rate_difference == (-1, -1, -1)
    with pytest.raises(ValueError, match="external"):
        paired_computation_metrics(
            (report,),
            (other.model_copy(update={"common_input_sha256": "changed"}),),
            seed=9,
        )


def test_computation_cli_metrics_figures_and_actual_replay(tmp_path):
    study = small_study(2)
    source = tmp_path / "input.json"
    source.write_text(study.model_dump_json(), encoding="utf-8")
    metrics = []
    for launch in ("resident_cold", "resident_warm"):
        settings = tmp_path / f"{launch}.json"
        settings.write_text(
            AsyncSettings(execution_mode="quality", launch_mode=launch).model_dump_json()
        )
        target = tmp_path / launch
        main(
            [
                "compute-run",
                str(source),
                "--settings",
                str(settings),
                "--output",
                str(target),
            ]
        )
        out = tmp_path / f"{launch}-metrics.json"
        main(
            [
                "compute-metrics",
                str(source),
                str(target / "result.json"),
                str(target / "resources.json"),
                "--inventory-value",
                "280",
                "--output",
                str(out),
            ]
        )
        row = ComputationMetrics.model_validate_json(out.read_bytes())
        assert row.jobs == row.completed == 2 and not row.timing_valid
        line = out.with_suffix(".jsonl")
        line.write_text(row.model_dump_json() + "\n", encoding="utf-8")
        metrics.append(line)
    main(
        [
            "compute-paired",
            *map(str, metrics),
            "--seed",
            "9",
            "--output",
            str(tmp_path / "paired.json"),
        ]
    )
    main(["compute-figures", *map(str, metrics), "--output", str(tmp_path / "figures")])
    archive = json.loads((tmp_path / "figures/manifest.json").read_text())
    for name, digest in archive["files_sha256"].items():
        assert sha256((tmp_path / "figures" / name).read_bytes()).hexdigest() == digest


def test_composition_revokes_preloaded_worker_on_workflow_initialization_failure(
    tmp_path, monkeypatch
):
    from oilfield_energy.bootstrap import paper_realtime

    events = []

    class Preloaded:
        def __init__(self, *args):
            pass

        def initialize(self, seconds):
            events.append("preloaded")
            return 0

        def stop(self):
            events.append("stopped")

    def fail(*args):
        raise ValueError("invalid initialization input")

    monkeypatch.setattr(paper_realtime, "OwnedDecisionWorker", Preloaded)
    monkeypatch.setattr(paper_realtime, "run_asynchronous", fail)
    source = tmp_path / "input.json"
    source.write_text(small_study().model_dump_json(), encoding="utf-8")
    with pytest.raises(ValueError, match="invalid initialization"):
        paper_realtime.main([str(source), "--output", str(tmp_path / "run")])
    assert events == ["preloaded", "stopped"]


def test_cancelled_jobs_remain_in_denominator_but_not_latency_sample():
    study = small_study(1)
    clock = Clock()
    result = run_asynchronous(
        study,
        controller(study),
        Worker(clock, latency=5),
        clock,
        AsyncSettings(wall_seconds_per_object_minute=1),
    )
    assert result.decisions[0].status == "cancelled_at_end"
    resources = ComputationResources.model_validate(
        {"workers": [{"job_id": 0, "resource_usage": None}]}
    )
    report = computation_metrics(study, result, resources, inventory_value=280)
    assert report.jobs == report.cancelled == 1
    assert report.timeout_rate == 0
    assert report.end_to_end.count == report.completed_end_to_end.count == 0
    assert report.end_to_end.mean is None


def test_resident_worker_is_revoked_if_release_exhausts_total_budget():
    from oilfield_energy.workflows.paper_realtime.flight import DecisionFlight

    clock = Clock()

    class SlowRelease(Worker):
        revoked = False

        def finish(self):
            clock.wait(2)

        def stop(self):
            self.revoked = True
            super().stop()

    worker = SlowRelease(clock, latency=0)
    flight = DecisionFlight(worker, clock)
    flight.start(job_for(small_study(), seconds=1))
    assert flight.poll() is None
    assert flight.records[0].status == "timeout" and worker.revoked


def test_real_numerical_workspace_reuse_and_cold_solution_agree():
    from oilfield_energy.bootstrap.adapters.baseline_planner import (
        HierarchicalCandidate,
    )
    from tests.support.baseline_planner import planner_fixture
    from tests.support.cluster_safety import observed

    case, domain, settings = planner_fixture()
    frame = Frame(
        minute=0,
        states=tuple(r.initial for r in domain.regions),
        tasks=(),
        observed=observed(domain),
    )
    warm = HierarchicalCandidate(case, domain, settings)
    warm.enable_numerical_reuse()
    warm.begin_numerical_job()
    first = warm(frame, 90)
    assert first.commands is not None, first.reason
    warm.begin_numerical_job()
    second = warm(frame, 90)
    assert second.commands is not None, second.reason
    assert warm.numerical_reuse_counts()[2] > 0
    cold = HierarchicalCandidate(case, domain, settings)(frame, 90)
    assert cold.commands is not None, cold.reason
    for a, b in zip(second.commands, cold.commands, strict=True):
        assert a.p_mw == pytest.approx(b.p_mw, abs=1e-4)
        assert a.q_mvar == pytest.approx(b.q_mvar, abs=1e-4)


def test_failed_warm_reference_cannot_return_previous_solution(monkeypatch):
    import cvxpy as cp
    from cvxpy.error import SolverError

    from oilfield_energy.bootstrap.adapters.coordination_reference import (
        ReferenceWorkspace,
        solve_coordination_reference,
    )
    from oilfield_energy.hierarchy_types import ADMMConfig
    from tests.support.baseline_planner import planner_fixture

    case, _, _ = planner_fixture()
    workspace = ReferenceWorkspace()
    config = ADMMConfig()
    first = solve_coordination_reference(case, config, workspace=workspace, seconds=15)
    assert first.objective_cny is not None

    def fail(*args, **kwargs):
        raise SolverError("injected backend failure after a cached success")

    monkeypatch.setattr(cp.Problem, "solve", fail)
    failed = solve_coordination_reference(case, config, workspace=workspace, seconds=15)
    assert failed.status == "unknown" and failed.objective_cny is None
    assert failed.p_grid_mw == () and workspace.problem is None


@pytest.mark.parametrize("launch", ["cold_process", "resident_cold", "resident_warm"])
def test_reference_quality_processes_and_numerical_reuse(tmp_path, launch):
    from oilfield_energy.bootstrap.adapters.baseline_planner_contracts import (
        PackagedStudyRecipe,
    )
    from tests.support.baseline_planner import planner_fixture

    _, _, settings = planner_fixture()
    recipe = PackagedStudyRecipe(
        run_id="reference-small",
        activation_slew_fraction_per_minute=1.0,
        source_duration_minutes=15,
        execution_minutes=1,
        deadline_minute=1,
        planner=settings,
    )
    path = tmp_path / "recipe.json"
    path.write_text(recipe.model_dump_json(), encoding="utf-8")
    main(
        [
            "reference-compute",
            str(path),
            "--launch-mode",
            launch,
            "--seconds",
            "30",
            "--output",
            str(tmp_path / "run"),
        ]
    )
    result = json.loads((tmp_path / "run/result.json").read_bytes())
    assert len(result["jobs"]) == 2
    assert all(r["status"] == "completed" for r in result["jobs"]), result
    first, second = [
        json.loads((tmp_path / f"run/workers/{i}/resources.json").read_bytes()) for i in (0, 1)
    ]
    assert second["reference_workspace_reused"] == (launch == "resident_warm")
    assert not first["reference_workspace_reused"]
    a, b = [r["reference"] for r in result["jobs"]]
    assert a["input_sha256"] == b["input_sha256"]
    assert a["objective_cny"] == pytest.approx(b["objective_cny"], abs=1e-3)

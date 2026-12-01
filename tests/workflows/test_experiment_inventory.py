"""Paper inventory, honest capability failures and legacy preparation compatibility."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from oilfield_energy.bootstrap import experiments
from oilfield_energy.bootstrap.adapters import (
    experiment_inputs,
    service_inputs,
    service_standby,
)
from oilfield_energy.bootstrap.adapters.phase_one_inputs import phase_recipe
from oilfield_energy.workflows.baseline_study.api import (
    experiment_catalog,
    paper_coverage,
    paper_main_cases,
    paper_normal_reference,
    phase_one_catalog,
    resolve_preparation,
    service_scenario,
)
from oilfield_energy.workflows.baseline_study.contracts import (
    PaperCoverage,
    PhaseOneScenario,
    PreparationRequest,
    ScenarioSpec,
    StudyResult,
)
from tests.support.baseline_study import small_study


def test_legacy_catalog_shape_and_schema_are_preserved_with_honest_e5_identity():
    legacy = phase_one_catalog()
    current = experiment_catalog()
    assert len(legacy) == 22 and len(current) == 23
    assert len({s.case_id for s in current}) == len(current)
    assert [s.model_dump() for s in legacy] == [
        s.model_dump() for s in current if s.experiment != "E5"
    ]
    e5 = next(s for s in current if s.case_id == "E5")
    assert e5.experiment == "E5" and e5.execution_minutes == 106
    with pytest.raises(ValidationError):
        PhaseOneScenario.model_validate(e5.model_dump())
    assert ScenarioSpec.model_validate_json(e5.model_dump_json()) == e5
    root = Path(__file__).resolve().parents[2]
    snapshot = json.loads(
        (
            root / "contracts/schemas/baseline-study/v3/phase-one-scenario.schema.json"
        ).read_text(encoding="utf-8")
    )
    snapshot.pop("$comment")
    assert PhaseOneScenario.model_json_schema(mode="serialization") == snapshot


def test_coverage_accounts_for_final_requirements_without_claiming_readiness():
    report = paper_coverage()
    required = {r.requirement_id for r in report.requirements if r.included}
    assert required == {
        *(f"E{i}" for i in range(9)),
        "P",
        "B1",
        "B2",
        "B3",
        "L1",
        "L2",
        "A1",
        "A2",
        "A3",
        "A4",
        "R1",
        "DATA",
        "RESULTS",
    }
    case_ids = {s.case_id for s in experiment_catalog()} | {
        r.scenario.case_id for r in paper_main_cases()
    }
    assert all(set(r.case_ids) <= case_ids for r in report.requirements)
    assert all(
        r.gaps and r.formal_evidence == "not_recorded" for r in report.requirements
    )
    assert not report.publication_ready
    assert PaperCoverage.model_validate_json(report.model_dump_json()) == report
    extended = paper_coverage(("large-regional-network",))
    assert {r.requirement_id for r in extended.requirements if r.included} == (
        required | {"large-regional-network"}
    )
    assert not extended.publication_ready
    with pytest.raises(ValueError, match="duplicate"):
        paper_coverage(("risk-precision", "risk-precision"))
    with pytest.raises(ValueError, match="unknown"):
        paper_coverage(("not-a-claim",))


def test_required_main_scope_excludes_legacy_normal_but_keeps_explicit_reference():
    rows = paper_main_cases(seed=10002)
    assert len(rows) == 26
    assert {r.scenario.case_id for r in rows if r.scenario.experiment == "E1"} == {
        "E1-daily-24h"
    }
    daily = next(r for r in rows if r.scenario.experiment == "E1")
    assert daily.scenario.execution_minutes == 1440
    assert daily.source_model == "paper-daily-v1" and daily.seed == 10002
    e1 = next(r for r in paper_coverage().requirements if r.requirement_id == "E1")
    assert e1.case_ids == (daily.scenario.case_id,)
    reference = paper_normal_reference(seed=10002)
    assert reference.scenario == resolve_preparation(
        PreparationRequest(case_id="E1-normal-60")
    )
    assert reference.scenario.execution_minutes == 60 and reference.seed == 10002


@pytest.mark.parametrize("legacy", phase_one_catalog(), ids=lambda s: s.case_id)
def test_recipe_projection_preserves_all_existing_case_parameters(legacy):
    spec = ScenarioSpec.model_validate(legacy.model_dump())
    original = phase_recipe(legacy, "A1", 10001)
    current = experiment_inputs.scenario_recipe(spec, "A1", 10001)
    assert original.model_dump_json() == current.model_dump_json()
    assert current.planner.policy.horizon_minutes == 240
    assert current.planner.original_deadline_minute == legacy.deadline_minute
    assert current.planner.policy.update_minutes == legacy.update_minutes
    assert current.execution_minutes == legacy.execution_minutes


def test_service_spec_changes_identity_without_changing_recipe_physics():
    spec = service_scenario("alternating", 17)
    assert spec.experiment == "E5" and spec.execution_minutes == 123
    old_spec = PhaseOneScenario.model_validate(
        {**spec.model_dump(), "experiment": "E1"}
    )
    assert phase_recipe(old_spec, "full", 10001) == (
        experiment_inputs.scenario_recipe(spec, "full", 10001)
    )
    with pytest.raises(ValueError, match="service preparation"):
        experiment_inputs.prepare_recovery_scenario(spec, "full", 10001)


def test_service_adapter_passes_real_e5_to_shared_recipe(monkeypatch):
    specs = []
    recipe_builder = experiment_inputs.scenario_recipe

    def capture(spec, profile, seed):
        specs.append(spec)
        return recipe_builder(spec, profile, seed)

    monkeypatch.setattr(service_inputs, "scenario_recipe", capture)
    monkeypatch.setattr(
        service_standby, "prepare_packaged_study", lambda recipe: small_study(1)
    )
    monkeypatch.setattr(service_standby, "certify_full_reserve_box", lambda *args: None)
    monkeypatch.setattr(service_standby, "service_offers", lambda *args, **kwargs: ())
    service_inputs.prepare_service_scenario("reversal", 10001, second_minute=17)
    assert len(specs) == 1 and specs[0].experiment == "E5"
    assert specs[0].case_id == "E5-reversal" and specs[0].execution_minutes == 123


@pytest.mark.parametrize("case", ["E7", "E1-day", "L1", "A3", "unknown"])
def test_unimplemented_cases_fail_before_preparation_or_writes(
    case, tmp_path, monkeypatch
):
    def forbidden(*args):
        pytest.fail("must not substitute an implemented case")

    monkeypatch.setattr(experiment_inputs, "prepare_recovery_scenario", forbidden)
    destination = tmp_path / "not-created"
    with pytest.raises(SystemExit) as failure:
        experiments.main(["prepare", case, "--output", str(destination)])
    assert failure.value.code == 2 and not destination.exists()


def test_invalid_service_options_do_not_silently_change_other_experiments():
    with pytest.raises(ValueError, match="require E5"):
        resolve_preparation(PreparationRequest(case_id="E3-d17", second_minute=17))
    with pytest.raises(ValidationError):
        PreparationRequest(case_id="E5", second_minute=-1)
    with pytest.raises(ValidationError):
        PreparationRequest(case_id="E2-low-original", profile="A3")


def test_new_and_legacy_cli_share_preparation_and_save_source_identity(
    tmp_path, monkeypatch
):
    calls = []

    def prepare(spec, profile, seed):
        calls.append((spec, profile, seed))
        return experiment_inputs.scenario_recipe(spec, profile, seed), small_study(1)

    monkeypatch.setattr(experiment_inputs, "prepare_recovery_scenario", prepare)
    from hashlib import sha256
    from oilfield_energy.bootstrap.adapters import paper_comparison
    from oilfield_energy.workflows.baseline_study.contracts import StudyComparison

    # This routing test substitutes the whole preparation, including provenance.
    # Actual planner binding is covered by test_ablation_reporting.
    monkeypatch.setattr(
        paper_comparison,
        "prepare_comparison",
        lambda recipe, study, case_id: StudyComparison(
            case_id=case_id,
            input_sha256=sha256(study.model_dump_json().encode()).hexdigest(),
            profile=study.settings.profile,
            candidate_configuration_sha256="",
            common_planner_sha256=sha256(b"").hexdigest(),
        ),
    )
    new, old = tmp_path / "new", tmp_path / "old"
    experiments.main(["prepare", "E3-d17", "--output", str(new), "--profile", "A1"])
    from oilfield_energy.bootstrap.phase_one import main as legacy_main

    legacy_main(["E3-d17", "--output", str(old), "--profile", "A1"])
    assert len(calls) == 2 and calls[0] == calls[1]
    for name in (
        "input.json",
        "planner.json",
        "scenario.json",
        "request.json",
        "comparison.json",
    ):
        assert (new / name).read_bytes() == (old / name).read_bytes()
    assert not json.loads((new / "preparation.json").read_text())["formal_run_executed"]
    assert json.loads((new / "scenario.json").read_text())["experiment"] == "E3"
    assert not (new / "P-common.json").exists()


def test_inventory_cli_does_not_prepare_or_run(tmp_path, monkeypatch, capsys):
    def forbidden(*args):
        pytest.fail("inventory must not prepare inputs")

    monkeypatch.setattr(experiment_inputs, "prepare_recovery_scenario", forbidden)
    monkeypatch.setattr(service_inputs, "prepare_service_scenario", forbidden)
    monkeypatch.chdir(tmp_path)
    experiments.main(["catalog"])
    assert json.loads(capsys.readouterr().out)[-1]["experiment"] == "E5"
    experiments.main(["coverage", "--claim", "risk-precision"])
    report = PaperCoverage.model_validate_json(capsys.readouterr().out)
    assert report.selected_claims == ("risk-precision",)
    assert not report.publication_ready and not list(tmp_path.iterdir())
    output = tmp_path / "main.jsonl"
    experiments.main(["matrix", "main", "--output", str(output)])
    rows = [json.loads(line) for line in output.read_text().splitlines()]
    assert len(rows) == 26
    assert {
        r["scenario"]["case_id"] for r in rows if r["scenario"]["experiment"] == "E1"
    } == {"E1-daily-24h"}
    assert list(tmp_path.iterdir()) == [output]


def test_run_forwards_all_options_without_reimplementing_execution(monkeypatch):
    from oilfield_energy.bootstrap import baseline_study

    received = []
    monkeypatch.setattr(baseline_study, "main", lambda args: received.append(args))
    arguments = ["input.json", "--output", "output", "--methods", "B3-common"]
    experiments.main(["run", *arguments])
    assert received == [arguments]


def test_full_step_archive_preserves_the_canonical_json_bytes(tmp_path):
    source = tmp_path / "input.json"
    source.write_text(small_study().model_dump_json(), encoding="utf-8")
    output = tmp_path / "run"
    experiments.main(
        ["run", str(source), "--output", str(output), "--methods", "P-common"]
    )
    archived = (output / "P-common.json").read_bytes()
    result = StudyResult.model_validate_json(archived)
    assert len(result.steps) == 2 and result.task_audits
    assert archived == result.model_dump_json().encode("utf-8")
    assert (output / "P-common.evaluation.json").is_file()

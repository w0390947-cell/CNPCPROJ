"""Ablation pairing keeps individual provenance and common-input safeguards."""

from hashlib import sha256
import json
import pytest
from oilfield_energy.bootstrap.experiments import main
from oilfield_energy.bootstrap.adapters.baseline_optimizer import select_library
from oilfield_energy.workflows.baseline_study.api import (
    run_study,
    paper_run_metrics,
    paired_paper_metrics,
    comparison_identity,
)
from oilfield_energy.workflows.baseline_study.contracts import (
    CandidateProposal,
    StudyComparison,
    PaperRunMetrics,
    PairedPaperMetrics,
)
from oilfield_energy.workflows.paper_reporting.api import comparison_trace_plot
from oilfield_energy.workflows.paper_reporting.contracts import ComparisonTrace
from tests.support.baseline_study import small_study


def trace(profile="full", *, seed=10001, coordination="full", study=None):
    # No production planner in this small fixture: the common candidate is an
    # explicit terminal command. A3/A4 here test labels, not solver behavior.
    study = study or small_study()
    settings_json = json.dumps(
        {"profile": profile, "coordination_ablation": coordination}
    )
    context = "explicit terminal candidate fixture"
    candidate_digest = sha256((settings_json + context).encode()).hexdigest()
    study = study.model_copy(
        update={
            "run_id": f"case-{profile}-{coordination}-{seed}",
            "seed": seed,
            "candidate_configuration_sha256": candidate_digest,
            "settings": study.settings.model_copy(update={"profile": profile}),
        }
    )
    result = run_study(
        study,
        "P-common",
        select_library,
        lambda frame, seconds: CandidateProposal(
            commands=study.terminal,
            source="fixture",
            configuration_sha256=candidate_digest,
        ),
    )
    context = StudyComparison(
        case_id="one-bus",
        profile=profile,
        coordination_ablation=coordination,
        input_sha256=sha256(study.model_dump_json().encode()).hexdigest(),
        candidate_configuration_sha256=study.candidate_configuration_sha256,
        planner_settings_json=settings_json,
        planner_context=context,
        common_planner_sha256=sha256(("{}" + context).encode()).hexdigest(),
    )
    return ComparisonTrace(study=study, result=result, comparison=context)


def metric(t):
    return paper_run_metrics(
        t.study,
        t.result,
        comparison=t.comparison,
        inventory_value_cny_per_stored_mwh=280,
    )


def test_serialized_metric_schemas_retain_field_contracts():
    for model, required in (
        (PaperRunMetrics, "input_sha256"),
        (PairedPaperMetrics, "paired_runs"),
    ):
        schema = model.model_json_schema(mode="serialization")
        assert schema["additionalProperties"] is False
        assert required in schema["required"]
        assert "version" in schema["properties"]


@pytest.fixture(scope="module")
def variants():
    return tuple(
        trace(profile, coordination=coord)
        for profile, coord in (
            ("full", "full"),
            ("A1", "full"),
            ("A2-E", "full"),
            ("A2-N", "full"),
            ("A2-EN", "full"),
            ("full", "A3"),
            ("full", "A4"),
        )
    )


def test_all_variants_pair_with_distinct_run_ids_and_plot_labels(variants):
    base = metric(variants[0])
    assert len({t.result.input_sha256 for t in variants}) == 7
    for t in variants[1:]:
        summary = paired_paper_metrics((base,), (metric(t),), seed=9, draws=100)
        assert summary.version == "paper-paired-metrics-v2"
        assert summary.left != summary.right and summary.paired_runs == 1
        assert summary.cost_difference_mean_cny == pytest.approx(
            base.inventory_adjusted_bill_cny - metric(t).inventory_adjusted_bill_cny
        )
    plot = comparison_trace_plot(variants)
    assert len({line.label for line in plot.panels[0].lines}) == 7
    assert len(plot.sources) == 21
    # Successful comparison never overwrites the original execution identity.
    assert all(t.result.method == "P-common" for t in variants)


@pytest.mark.parametrize(
    "field",
    [
        "prices",
        "actuals",
        "initial",
        "tasks",
        "forecast",
        "budget",
        "sampling",
        "cost",
        "prefixes",
        "terminal",
    ],
)
def test_changed_common_conditions_still_reject(field, variants):
    t = variants[1]
    s = t.study
    if field == "prices":
        updates = {"prices_cny_per_mwh": (999.0,) * len(s.observations)}
    elif field == "actuals":
        updates = {
            "observations": tuple(reversed(s.observations)) + (s.observations[0],)
        }
    elif field == "initial":
        r = s.domain.regions[0]
        updates = {
            "domain": s.domain.model_copy(
                update={
                    "regions": (
                        r.model_copy(
                            update={
                                "initial": r.initial.model_copy(
                                    update={"energy_mwh": 3.0}
                                )
                            }
                        ),
                    )
                }
            )
        }
    elif field == "tasks":
        updates = {"tasks": ()}
    elif field == "forecast":
        updates = {"forecast_prices_cny_per_mwh": (999.0,) * 4}
    elif field == "prefixes":
        updates = {"prefixes": s.prefixes[:1]}
    elif field == "terminal":
        updates = {"terminal": s.prefixes[1][0]}
    else:
        key, value = {
            "budget": ("decision_budget_seconds", 60),
            "sampling": ("sampling_seconds", 2),
            "cost": ("throughput_cny_per_mwh", 90),
        }[field]
        updates = {"settings": s.settings.model_copy(update={key: value})}
    altered = s.model_copy(update=updates)
    digest = sha256(altered.model_dump_json().encode()).hexdigest()
    # Identity-level negative test: do not manufacture simulated outcomes.
    identity = comparison_identity(
        altered,
        t.result.model_copy(update={"input_sha256": digest}),
        t.comparison.model_copy(update={"input_sha256": digest}),
    )
    changed = metric(t).model_copy(update={"comparison": identity})
    with pytest.raises(ValueError, match="inputs/valuation"):
        paired_paper_metrics((metric(variants[0]),), (changed,), seed=9, draws=100)


def test_mismatched_provenance_duplicates_and_legacy_mixing_reject(variants):
    full, a1 = variants[:2]
    with pytest.raises(ValueError, match="identity mismatch"):
        comparison_identity(a1.study, full.result, a1.comparison)
    with pytest.raises(ValueError, match="identity mismatch"):
        comparison_identity(a1.study, a1.result, full.comparison)
    with pytest.raises(ValueError, match="selectors differ"):
        comparison_identity(
            full.study,
            full.result,
            full.comparison.model_copy(update={"coordination_ablation": "A3"}),
        )
    with pytest.raises(ValueError, match="distinct variants"):
        comparison_trace_plot((full, full))
    with pytest.raises(ValueError, match="distinct variants"):
        paired_paper_metrics((metric(full),), (metric(full),), seed=9)
    with pytest.raises(ValueError, match="pseudoreplication"):
        paired_paper_metrics(
            (metric(full), metric(full)), (metric(a1), metric(a1)), seed=9
        )
    with pytest.raises(ValueError, match="one nonempty method"):
        paired_paper_metrics((metric(full), metric(a1)), (metric(a1),), seed=9)
    legacy = paper_run_metrics(
        full.study, full.result, inventory_value_cny_per_stored_mwh=280
    )
    assert "comparison" not in json.loads(legacy.model_dump_json())
    with pytest.raises(ValueError, match="provenance version"):
        paired_paper_metrics((legacy,), (metric(a1),), seed=9)
    wrong_value = metric(a1).model_copy(
        update={"inventory_value_cny_per_stored_mwh": 300}
    )
    with pytest.raises(ValueError, match="inputs/valuation"):
        paired_paper_metrics((metric(full),), (wrong_value,), seed=9)


def test_seed_pairing_preserves_failure_costs_and_missing_cost_counts(variants):
    left = (metric(variants[0]), metric(trace(seed=10002)))
    right = (
        metric(variants[1]).model_copy(
            update={
                "service_and_safety_success": False,
                "inventory_adjusted_bill_cny": left[0].inventory_adjusted_bill_cny + 10,
            }
        ),
        metric(trace("A1", seed=10002)).model_copy(
            update={
                "complete_bill_cny": None,
                "inventory_adjusted_bill_cny": None,
            }
        ),
    )
    forward = paired_paper_metrics(left, right, seed=9, draws=100)
    reverse = paired_paper_metrics(left, tuple(reversed(right)), seed=9, draws=100)
    assert forward == reverse
    assert forward.paired_runs == 2 and forward.missing_cost_pairs == 1
    assert forward.right_unsuccessful >= 1
    assert forward.cost_difference_mean_cny == pytest.approx(-10)
    assert forward.cost_difference_ci95_cny == pytest.approx((-10, -10))
    assert tuple(s.seed for s in forward.comparison_sources) == (10001, 10002)
    with pytest.raises(ValueError, match="coverage"):
        paired_paper_metrics(left, right[:1], seed=9, draws=100)
    wrong_case = right[0].model_copy(
        update={
            "comparison": right[0].comparison.model_copy(
                update={"case_id": "different"}
            )
        }
    )
    with pytest.raises(ValueError, match="coverage"):
        paired_paper_metrics(left[:1], (wrong_case,), seed=9, draws=100)


def test_cli_metrics_pairing_and_recoverable_figures(variants, tmp_path):
    rows = []
    for index, t in enumerate(variants):
        folder = tmp_path / str(index)
        folder.mkdir()
        for name, model in (
            ("input", t.study),
            ("result", t.result),
            ("comparison", t.comparison),
        ):
            (folder / f"{name}.json").write_text(
                model.model_dump_json(), encoding="utf-8"
            )
        metrics = folder / "metrics.json"
        main(
            [
                "metrics",
                str(folder / "input.json"),
                str(folder / "result.json"),
                "--comparison",
                str(folder / "comparison.json"),
                "--inventory-value",
                "280",
                "--output",
                str(metrics),
            ]
        )
        (folder / "metrics.jsonl").write_text(
            json.dumps(json.loads(metrics.read_text())) + "\n", encoding="utf-8"
        )
        rows.append(
            {key: f"{index}/{key}.json" for key in ("input", "result", "comparison")}
        )
    main(
        [
            "paired-metrics",
            str(tmp_path / "0/metrics.jsonl"),
            str(tmp_path / "1/metrics.jsonl"),
            "--seed",
            "9",
            "--draws",
            "100",
            "--output",
            str(tmp_path / "paired.json"),
        ]
    )
    manifest = tmp_path / "comparison-set.json"
    manifest.write_text(
        json.dumps({"version": "paper-figure-comparison-set-v1", "traces": rows}),
        encoding="utf-8",
    )
    bundle = tmp_path / "figures"
    main(["trace-figures", "--comparison-set", str(manifest), "--output", str(bundle)])
    archive = json.loads((bundle / "manifest.json").read_text())
    assert archive["replayed_steps"] == [2] * 7
    assert archive["version"] == "paper-trace-figure-bundle-v2"
    assert archive["source_unchanged"]
    for name, digest in archive["files_sha256"].items():
        assert sha256((bundle / name).read_bytes()).hexdigest() == digest
    assert (bundle / "figure/figure.pdf").read_bytes().startswith(b"%PDF-")
    assert (bundle / "figure/figure.png").read_bytes().startswith(b"\x89PNG")
    assert "<svg" in (bundle / "figure/figure.svg").read_text(encoding="utf-8")
    # The exported manifest has archive-relative paths and is itself reusable.
    main(
        [
            "trace-figures",
            "--comparison-set",
            str(bundle / "comparison-set.json"),
            "--output",
            str(tmp_path / "recovered"),
        ]
    )


def test_preparation_binds_real_planner_ablations_without_changing_common_conditions(
    monkeypatch,
    tmp_path,
):
    from oilfield_energy.bootstrap.adapters import baseline_inputs, paper_comparison
    from oilfield_energy.bootstrap.adapters.baseline_planner_contracts import (
        PackagedStudyRecipe,
    )
    from tests.support.baseline_planner import planner_fixture

    case, _, settings = planner_fixture()
    # Only the packaged data source is substituted by a fixed small physical
    # case. Preparation, planner-domain checks and digest generation are real.
    monkeypatch.setattr(baseline_inputs, "recipe_case", lambda recipe: case)
    monkeypatch.setattr(paper_comparison, "recipe_case", lambda recipe: case)
    prepared = []
    for profile, coord in (
        ("full", "full"),
        ("A1", "full"),
        ("A2-E", "full"),
        ("A2-N", "full"),
        ("A2-EN", "full"),
        ("full", "A3"),
        ("full", "A4"),
    ):
        recipe = PackagedStudyRecipe(
            version="packaged-baseline-input-v2",
            run_id=f"fixture-{profile}-{coord}",
            source_duration_minutes=60,
            execution_minutes=2,
            deadline_minute=1,
            activation_slew_fraction_per_minute=1.0,
            permit_unproven_initialization=True,
            planner=settings.model_copy(
                update={"profile": profile, "coordination_ablation": coord}
            ),
        )
        study = baseline_inputs.prepare_packaged_study(recipe)
        comparison = paper_comparison.prepare_comparison(recipe, study, "fixture")
        prepared.append((recipe, study, comparison))
    assert len({s.candidate_configuration_sha256 for _, s, _ in prepared}) == 7
    assert len({c.common_planner_sha256 for _, _, c in prepared}) == 1
    assert all(
        s.domain == prepared[0][1].domain
        and s.observations == prepared[0][1].observations
        for _, s, _ in prepared
    )
    recipe, study, _ = prepared[0]
    original = study.model_dump_json().encode()
    (tmp_path / "input.json").write_bytes(original)
    (tmp_path / "planner.json").write_text(recipe.model_dump_json(), encoding="utf-8")
    main(
        [
            "comparison",
            str(tmp_path / "input.json"),
            str(tmp_path / "planner.json"),
            "--case-id",
            "fixture",
            "--output",
            str(tmp_path / "comparison.json"),
        ]
    )
    assert (
        StudyComparison.model_validate_json((tmp_path / "comparison.json").read_bytes())
        == prepared[0][2]
    )
    assert (tmp_path / "input.json").read_bytes() == original
    bad = recipe.model_copy(
        update={
            "planner": recipe.planner.model_copy(update={"coordination_ablation": "A4"})
        }
    )
    with pytest.raises(ValueError, match="configuration does not match"):
        paper_comparison.prepare_comparison(bad, study, "fixture")

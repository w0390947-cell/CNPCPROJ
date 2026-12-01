"""Full-horizon evidence, independent seed statistics and frozen paper plots."""

import json
from hashlib import sha256

import pytest

from oilfield_energy.bootstrap.adapters.baseline_optimizer import select_library
from oilfield_energy.bootstrap.experiments import main
from oilfield_energy.modules.reporting.adapters.matplotlib_plot import (
    MatplotlibRenderer,
)
from oilfield_energy.modules.reporting.contracts import (
    PlotBand,
    PlotPanel,
    PlotSource,
    PublicationPlot,
)
from oilfield_energy.workflows.baseline_study.api import (
    assess_observations,
    binary_rate_interval,
    paired_paper_metrics,
    paper_run_metrics,
    run_study,
    run_summary,
    service_offers,
)
from oilfield_energy.workflows.baseline_study.constraint_metrics import (
    SPECS,
    constraint_margins,
    sample_margins,
)
from oilfield_energy.workflows.baseline_study.contracts import (
    CandidateProposal,
    PairedPaperMetrics,
    PaperAssessment,
    PaperRunMetrics,
    StudyInput,
)
from oilfield_energy.workflows.paper_reporting.api import (
    deadline_heatmap,
    observation_panels,
    study_trace_plot,
)
from oilfield_energy.workflows.paper_reporting.contracts import HeatmapRequest
from tests.support.baseline_study import small_study


def execute(study):
    return run_study(
        study,
        "P-common",
        select_library,
        lambda frame, seconds: CandidateProposal(commands=study.terminal, source="fixture"),
    )


@pytest.fixture(scope="module")
def observed():
    s = small_study(3)
    s = StudyInput.model_validate(
        s.model_copy(
            update={"tasks": (s.tasks[0].model_copy(update={"deadline_minute": 1}),)}
        ).model_dump()
    )
    r = execute(s)
    a = assess_observations(s, r)
    return s, r, a


def metric(s, r, a):
    return paper_run_metrics(s, r, assessment=a, inventory_value_cny_per_stored_mwh=280)


def test_all_nodes_survive_task_completion_and_endpoint_is_not_extra_minute(observed):
    s, r, a = observed
    assert tuple(n.minute for n in a.nodes) == (0, 1, 2, 3)
    assert a.availability.observed_minutes == a.availability.certified_minutes == 3
    assert a.availability.certified_fraction == 1
    assert a.tasks[0].deadline_minute == 1 and a.tasks[0].observation_end_minute == 3
    assert (
        a.tasks[0].first_energy_minute,
        a.tasks[0].first_power_minute,
        a.tasks[0].first_full_minute,
    ) == (0, 0, 0)
    assert a.task_physical_success == "passed"
    assert PaperAssessment.model_validate_json(a.model_dump_json()) == a
    assert all(n.full_witness_sha256 for n in a.nodes)


def test_unknown_and_late_certificate_do_not_pass_original_deadline(observed, monkeypatch):
    from oilfield_energy.workflows.baseline_study import assessment

    s, r, _ = observed
    original = assessment.certify_full_reserve_box

    def delayed(domain, boxes, minute, terminal, **kwargs):
        if minute < 2:
            raise ValueError("insufficient witness")
        return original(domain, boxes, minute, terminal, **kwargs)

    monkeypatch.setattr(assessment, "certify_full_reserve_box", delayed)
    a = assess_observations(s, r)
    assert a.tasks[0].first_full_minute == 2
    assert a.tasks[0].deadline == a.task_physical_success == "unknown"
    assert a.tasks[0].full_unknown_nodes == 2
    assert a.availability.certified_fraction == pytest.approx(1 / 3)
    assert a.availability.unknown_minutes == 2


def test_independent_object_never_inherits_full_certificate(observed):
    s, r, _ = observed
    a = assess_observations(s, r, independent_object=True)
    assert a.observation_mode == "independent_object"
    assert a.availability.certified_fraction == 0 and a.availability.unknown_minutes == 3
    assert a.tasks[0].first_full_minute is None
    assert a.task_physical_success == "unknown"


def test_readiness_energy_and_power_are_separate(observed):
    from oilfield_energy.modules.resources.api import point_box
    from oilfield_energy.workflows.baseline_study.library import (
        basic_reserve_components,
    )

    s, _, _ = observed
    state = s.domain.regions[0].initial
    assert basic_reserve_components(
        s, (point_box(state.model_copy(update={"energy_mwh": 0.5})),), s.tasks[0]
    ) == (False, True)
    assert basic_reserve_components(
        s, (point_box(state.model_copy(update={"p_mw": (1.99,)})),), s.tasks[0]
    ) == (True, False)


def test_busy_service_counts_in_full_denominator():
    s = small_study(18)
    s = StudyInput.model_validate(
        s.model_copy(
            update={
                "tasks": (),
                "service_requests": service_offers(s.domain, "alternating", s.seed, False, 1),
            }
        ).model_dump()
    )
    r = execute(s)
    a = assess_observations(s, r)
    assert a.availability.observed_minutes == 18
    expected = sum(
        any(
            e.accepted
            and e.start_minute <= k
            and (e.released_minute is None or k < e.released_minute)
            for e in r.service_records
        )
        for k in range(18)
    )
    assert a.availability.occupied_minutes == expected > 0
    assert all(n.accepting_new_request == "failed" for n in a.nodes if n.occupied)
    assert a.e5_relative_1pct_return_success == "failed"  # second external offer rejected
    missing = assess_observations(s, r.model_copy(update={"service_records": ()}))
    assert all(
        n.accepting_new_request == "unknown"
        for n in missing.nodes
        if n.minute >= s.service_requests[0].start_minute
    )


def test_full_capability_does_not_imply_terminal_standby():
    from oilfield_energy.workflows.cluster_execution.api import bind_cluster_domain

    s = small_study(1)
    region = s.domain.regions[0]
    region = region.model_copy(
        update={"initial": region.initial.model_copy(update={"p_mw": (-0.01,)})}
    )
    s = StudyInput.model_validate(
        s.model_copy(
            update={
                "domain": bind_cluster_domain(s.domain.model_copy(update={"regions": (region,)}))
            }
        ).model_dump()
    )
    a = assess_observations(s, execute(s))
    assert a.nodes[0].full == "passed"
    assert a.nodes[0].accepting_new_request == "failed"
    assert a.availability.certified_minutes == 1
    assert a.availability.accepting_minutes == 0
    assert a.version == "paper-observation-assessment-v2"


def test_legacy_assessments_remain_readable_but_cannot_be_pooled(observed):
    s, r, a = observed
    data = a.model_dump()
    data["version"] = "paper-observation-assessment-v1"
    legacy = PaperAssessment.model_validate(data)
    assert PaperAssessment.model_validate_json(legacy.model_dump_json()) == legacy
    current = metric(s, r, a)
    old = metric(s, r, legacy).model_copy(update={"method": "B3-common"})
    with pytest.raises(ValueError, match="assessment versions"):
        paired_paper_metrics((current,), (old,), seed=1, draws=100)
    with pytest.raises(ValueError, match="assessment versions"):
        run_summary(
            (current, old.model_copy(update={"method": "P-common", "seed": 2})), seed=1, draws=100
        )


def test_identity_counts_and_legacy_shapes(observed):
    s, r, a = observed
    with pytest.raises(ValueError, match="identity"):
        metric(s, r, a.model_copy(update={"result_sha256": "0" * 64}))
    data = a.model_dump()
    data["availability"]["certified_minutes"] = 0
    with pytest.raises(ValueError, match="counts"):
        PaperAssessment.model_validate(data)
    legacy = paper_run_metrics(s, r, inventory_value_cny_per_stored_mwh=280)
    assert "assessment" not in legacy.model_dump()
    assert PaperRunMetrics.model_validate_json(legacy.model_dump_json()) == legacy
    modern = metric(s, r, a)
    assert modern.version == "paper-run-metrics-v4"
    assert PaperRunMetrics.model_validate_json(modern.model_dump_json()) == modern


def test_common_success_subset_retains_failed_run_costs_and_missingness(observed):
    s, r, a = observed
    base = metric(s, r, a)
    left, right = [], []
    # Arithmetic-only saved metrics; not evidence of executed seeds.
    for seed, cost_a, cost_b, verdict in (
        (1, 10, 3, "passed"),
        (2, 100, 20, "failed"),
        (3, None, 4, "passed"),
    ):
        for rows, method, cost in (
            (left, "P-common", cost_a),
            (right, "B1-common", cost_b),
        ):
            rows.append(
                base.model_copy(
                    update={
                        "seed": seed,
                        "method": method,
                        "inventory_adjusted_bill_cny": cost,
                        "assessment": a.model_copy(update={"task_physical_success": verdict}),
                    }
                )
            )
    result = paired_paper_metrics(tuple(left), tuple(reversed(right)), seed=7, draws=100)
    assert result.cost_difference_mean_cny == (7 + 80) / 2
    subset = result.success_costs[0]
    assert (
        subset.both_successful,
        subset.complete_cost_pairs,
        subset.missing_cost_pairs,
    ) == (2, 1, 1)
    assert subset.difference_mean_cny == 7 and subset.difference_ci95_cny == (7, 7)
    assert subset.paired_seeds == (1,)
    assert result.success_costs[1].both_successful == 0
    assert result.success_costs[1].difference_ci95_cny is None
    assert PairedPaperMetrics.model_validate_json(result.model_dump_json()) == result
    with pytest.raises(ValueError, match="coverage"):
        paired_paper_metrics(tuple(left), tuple(right[:2]), seed=7, draws=100)


def test_signed_margins_and_missing_ac_are_not_zero(observed):
    s, r, a = observed
    assert {m.constraint for m in a.margins} == set(SPECS) | {"energy_linear_extrema"}
    sample = r.steps[0].samples[0]
    values = sample_margins(s, 0, sample)
    assert values["energy"][0][0] == 1.5
    assert values["device_s"][0][0] == 2
    assert values["voltage"][0][0] == pytest.approx(0.05)
    assert values["regional_pcc"][0][0] == pytest.approx(0.9)
    assert values["cluster_import"][0][0] == 1
    bad = sample.model_copy(
        update={
            "states": (sample.states[0].model_copy(update={"energy_mwh": 0.4, "p_mw": (2.1,)}),)
        }
    )
    residuals = sample_margins(s, 0, bad)
    assert residuals["energy"][0][0] == pytest.approx(-0.1)
    assert residuals["device_p"][0][0] == pytest.approx(-0.1)
    first = r.steps[0].model_copy(update={"samples": (bad, *r.steps[0].samples[1:])})
    margins = {
        m.constraint: m
        for m in constraint_margins(s, r.model_copy(update={"steps": (first, *r.steps[1:])}))
    }
    assert margins["energy"].sampled_violation_seconds == s.settings.sampling_seconds / 2
    assert margins["energy"].worst_minute == 0
    missing = r.model_copy(
        update={
            "steps": tuple(
                t.model_copy(
                    update={
                        "samples": tuple(
                            p.model_copy(update={"networks": (None,)}) for p in t.samples
                        )
                    }
                )
                for t in r.steps
            )
        }
    )
    margins = {m.constraint: m for m in constraint_margins(s, missing)}
    assert margins["voltage"].minimum is None and margins["voltage"].unknown_seconds == 180
    assert margins["energy"].unknown_seconds == 0
    assert (
        margins["branch_sending"].observed_samples == margins["branch_sending"].unknown_samples == 0
    )


def test_summary_uses_runs_not_minutes(observed):
    s, r, a = observed
    base = metric(s, r, a)
    rows = (
        base.model_copy(update={"seed": 1}),
        base.model_copy(
            update={
                "seed": 2,
                "assessment": a.model_copy(update={"task_physical_success": "unknown"}),
            }
        ),
    )
    report = run_summary(rows, seed=9, draws=100)
    assert report.independent_runs == 2 and report.rates[0].fraction == 0.5
    assert report.rates[0].wilson_ci95 == pytest.approx((0.0945312057, 0.9054687943))
    assert report.means[1].observed_runs == 2
    assert len(report.recovery) == 3
    assert binary_rate_interval(0, 0) is None
    with pytest.raises(ValueError, match="distinct"):
        run_summary((base, base), seed=9)


def test_heatmap_distinguishes_missing_unknown_and_invalid_group(observed):
    s, r, a = observed
    base = metric(s, r, a)
    request = HeatmapRequest(
        network_sha256=a.network_sha256,
        variants=("P-common",),
        deadlines=(1, 2),
        total_reserve_mw=(0.05,),
        seeds=(s.seed, s.seed + 1),
    )
    doc = deadline_heatmap((base,), request)
    assert (doc.panels[0].cells[0].passed, doc.panels[0].cells[0].missing) == (1, 1)
    assert doc.panels[0].cells[1].missing == 2
    assert PublicationPlot.model_validate_json(doc.model_dump_json()) == doc
    with pytest.raises(ValueError, match="duplicate"):
        deadline_heatmap((base, base), request)
    second = base.model_copy(
        update={
            "seed": s.seed + 1,
            "assessment": a.model_copy(update={"grid_context_sha256": "other"}),
        }
    )
    with pytest.raises(ValueError, match="conditions"):
        deadline_heatmap((base, second), request)


def test_plot_missing_samples_and_coincident_milestones(observed):
    s, r, a = observed
    damaged = r.model_copy(
        update={"steps": (r.steps[0].model_copy(update={"samples": ()}), *r.steps[1:])}
    )
    doc = study_trace_plot(s, (damaged,))
    assert doc.panels[0].lines[0].y[0] is None
    panel = observation_panels(a, "P")[-1]
    assert {line.y for line in panel.lines[-3:]} == {(1.0,), (2.0,), (3.0,)}


def test_cli_replay_assess_verify_metrics_summary_and_figure_archives(observed, tmp_path):
    s, r, _ = observed
    ip, rp, ap, mp = [
        tmp_path / x for x in ("input.json", "result.json", "assessment.json", "metrics.jsonl")
    ]
    ip.write_text(s.model_dump_json(), encoding="utf-8")
    rp.write_text(r.model_dump_json(), encoding="utf-8")
    main(["assess", str(ip), str(rp), "--output", str(ap)])
    main(
        [
            "assess",
            str(ip),
            str(rp),
            "--verify",
            str(ap),
            "--output",
            str(tmp_path / "verified.json"),
        ]
    )
    main(
        [
            "metrics",
            str(ip),
            str(rp),
            "--assessment",
            str(ap),
            "--inventory-value",
            "280",
            "--output",
            str(mp),
        ]
    )
    main(
        [
            "summarize",
            str(mp),
            "--seed",
            "9",
            "--draws",
            "100",
            "--output",
            str(tmp_path / "summary.json"),
        ]
    )
    main(
        [
            "trace-figures",
            str(ip),
            str(rp),
            "--assessments",
            str(ap),
            "--output",
            str(tmp_path / "trace"),
        ]
    )
    a = PaperAssessment.model_validate_json(ap.read_bytes())
    grid = HeatmapRequest(
        network_sha256=a.network_sha256,
        variants=("P-common",),
        deadlines=(1, 2),
        total_reserve_mw=(0.05, 0.1),
        seeds=(s.seed, s.seed + 1),
    )
    gp = tmp_path / "grid.json"
    gp.write_text(grid.model_dump_json(), encoding="utf-8")
    main(
        [
            "heatmap-figures",
            str(mp),
            "--grid",
            str(gp),
            "--output",
            str(tmp_path / "heatmap"),
        ]
    )
    for name in ("trace", "heatmap"):
        root = tmp_path / name
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        for path, digest in manifest["files_sha256"].items():
            assert sha256((root / path).read_bytes()).hexdigest() == digest
        assert (root / "figure/figure.png").read_bytes().startswith(b"\x89PNG")


def test_single_budget_point_retains_interval_after_serialization(tmp_path):
    band = PlotBand(label="Wilson", x=(1,), y=(0.5,), low=(0.1,), high=(0.9,))
    doc = PublicationPlot(
        title="Isolated budget",
        panels=(
            PlotPanel(title="Success", x_label="Budget (s)", y_label="Fraction", lines=(band,)),
        ),
        sources=(PlotSource(role="fixture", sha256="0" * 64),),
        note="Arithmetic fixture",
    )
    parsed = PublicationPlot.model_validate_json(doc.model_dump_json())
    assert isinstance(parsed.panels[0].lines[0], PlotBand)
    assert len(MatplotlibRenderer(tmp_path / "band")(parsed)) == 3


def test_analytic_energy_keeps_interior_zero_crossing(observed):
    from oilfield_energy.workflows.baseline_study.constraint_metrics import (
        linear_energy_margin,
    )

    s, r, _ = observed
    before = r.steps[0].before[0].model_copy(update={"energy_mwh": 0.50001, "p_mw": (0.1,)})
    after = before.model_copy(update={"p_mw": (-0.2,)})
    step = r.steps[0].model_copy(update={"before": (before,), "after": (after,)})
    margin = linear_energy_margin(s, r.model_copy(update={"steps": (step,)}))
    assert margin.worst_minute == pytest.approx(1 / 3)
    assert margin.minimum == pytest.approx(0.00001 - 0.1 / 2 / 3 / 60 / 0.95)
    assert margin.maximum_violation > 0 and margin.sampled_violation_seconds is None


def test_both_branch_ends_pf_device_and_ramp_residuals(observed):
    from oilfield_energy.modules.power_flow.contracts import (
        ACPointObservation,
        EnvelopeBranch,
    )

    s, r, _ = observed
    region = s.domain.regions[0]
    network = region.network.model_copy(
        update={
            "buses": ("0", "1"),
            "shunt_q_mvar": (0.0, 0.0),
            "branches": (
                EnvelopeBranch(parent=0, child=1, r_pu=0.01, x_pu=0.01, tap=1, rating_mva=1),
            ),
        }
    )
    resource = region.devices.resources[0].model_copy(update={"q_over_p": 0.5})
    devices = region.devices.model_copy(update={"resources": (resource,)})
    s = s.model_copy(
        update={
            "domain": s.domain.model_copy(
                update={
                    "regions": (region.model_copy(update={"network": network, "devices": devices}),)
                }
            )
        }
    )
    sample = r.steps[0].samples[0]
    state = sample.states[0].model_copy(update={"p_mw": (0.0,), "q_mvar": (0.1,)})
    flow = ACPointObservation(
        voltage_pu=(1.0, 0.9),
        sending_mva=(1.2,),
        receiving_mva=(1.1,),
        pcc_p_mw=0,
        pcc_q_mvar=0.2,
    )
    values = sample_margins(
        s, 0, sample.model_copy(update={"states": (state,), "networks": (flow,)})
    )
    assert values["branch_sending"][0][0] == pytest.approx(-0.2)
    assert values["branch_receiving"][0][0] == pytest.approx(-0.1)
    assert values["regional_pf"][0][0] == pytest.approx(-0.18)
    assert values["cluster_pf"][0][0] == pytest.approx(-0.19)
    assert values["device_q"][0][0] == values["device_q_over_p"][0][0] == -0.1
    # Separate endpoint ramp check, with no network samples available.
    after = r.steps[0].after[0].model_copy(update={"p_mw": (1.0,), "q_mvar": (1.0,)})
    step = r.steps[0].model_copy(update={"after": (after,), "samples": ()})
    margins = {
        m.constraint: m for m in constraint_margins(s, r.model_copy(update={"steps": (step,)}))
    }
    assert margins["active_ramp"].minimum == pytest.approx(-0.35)
    assert margins["aggregate_q_ramp"].minimum == pytest.approx(-0.1)
    assert margins["active_ramp"].sampled_violation_seconds == 60
    assert margins["voltage"].unknown_seconds == 60


def test_computation_pairs_and_budget_figures_use_same_observation_criteria(tmp_path):
    from oilfield_energy.workflows.paper_realtime.api import (
        computation_metrics,
        paired_computation_metrics,
        run_asynchronous,
    )
    from oilfield_energy.workflows.paper_realtime.contracts import (
        AsyncSettings,
        ComputationPair,
        ComputationResources,
    )
    from oilfield_energy.workflows.paper_reporting.api import computation_plot
    from tests.support.paper_computation import Clock, Worker, controller

    s = small_study()
    clock = Clock()
    run = run_asynchronous(
        s, controller(s), Worker(clock), clock, AsyncSettings(execution_mode="quality")
    )
    resources = ComputationResources.model_validate(
        {"workers": [{"job_id": d.job_id, "resource_usage": None} for d in run.decisions]}
    )
    a = assess_observations(s, run.trajectory)
    report = computation_metrics(s, run, resources, inventory_value=280, assessment=a)
    other = report.model_copy(
        update={"variant": report.variant + "/arithmetic", "default_budget_seconds": 15}
    )
    paired = paired_computation_metrics((report,), (other,), seed=9, draws=100)
    assert (
        paired.version == "paper-computation-pair-v2"
        and paired.success_costs[0].both_successful == 1
    )
    assert paired.success_costs[0].difference_mean_cny == 0
    assert ComputationPair.model_validate_json(paired.model_dump_json()) == paired
    assert "success_costs" in ComputationPair.model_json_schema(mode="serialization")["properties"]
    plot = computation_plot((report, other))
    success = next(p for p in plot.panels if "success" in p.title)
    assert success.lines[0].high == (1.0, 1.0)
    assert success.lines[0].low[0] == pytest.approx(0.2065493144)
    MatplotlibRenderer(tmp_path / "budget")(plot)
    for name, value in (
        ("input.json", s),
        ("async.json", run),
        ("resources.json", resources),
        ("assessment.json", a),
    ):
        (tmp_path / name).write_text(value.model_dump_json(), encoding="utf-8")
    main(
        [
            "compute-metrics",
            str(tmp_path / "input.json"),
            str(tmp_path / "async.json"),
            str(tmp_path / "resources.json"),
            "--assessment",
            str(tmp_path / "assessment.json"),
            "--inventory-value",
            "280",
            "--physical-output",
            str(tmp_path / "physical.jsonl"),
            "--output",
            str(tmp_path / "compute.json"),
        ]
    )
    assert (
        PaperRunMetrics.model_validate_json((tmp_path / "physical.jsonl").read_bytes()).version
        == "paper-run-metrics-v4"
    )

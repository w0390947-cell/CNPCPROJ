"""Paper service criteria, distinct from controller certification and recovery."""

from hashlib import sha256
import json
import pytest
from oilfield_energy.bootstrap.adapters.baseline_optimizer import select_library
from oilfield_energy.bootstrap.experiments import main
from oilfield_energy.modules.power_flow.contracts import PowerInterval as Interval
from oilfield_energy.workflows.baseline_study.api import (
    run_study,
    replay_study,
    service_offers,
    evaluate_service_delivery,
    paper_run_metrics,
    paired_paper_metrics,
)
from oilfield_energy.workflows.baseline_study.contracts import (
    StudyInput,
    CandidateProposal,
    ServiceRecord,
    PaperRunMetrics,
    PairedPaperMetrics,
)
from oilfield_energy.workflows.baseline_study.contracts_service_metrics import (
    ErrorRange,
)
from oilfield_energy.workflows.baseline_study.service_error_math import error_verdict
from tests.support.baseline_study import small_study


@pytest.fixture(scope="module")
def executed():
    s = small_study(18)
    s = StudyInput.model_validate(
        s.model_copy(
            update={
                "tasks": (),
                "service_requests": service_offers(
                    s.domain, "alternating", s.seed, False, 1
                ),
            }
        ).model_dump()
    )
    r = run_study(
        s,
        "P-common",
        select_library,
        lambda frame, seconds: CandidateProposal(commands=s.terminal, source="fixture"),
    )
    assert r.service_records[0].accepted and not r.service_records[1].accepted
    return s, r


def synthetic_delivery(executed, low, high=None):
    """Synthetic saved error intervals for arithmetic tests, NOT replay evidence."""
    s, r = executed
    amplitude = s.domain.regions[0].required_reserve_mw
    first = r.service_records[0]
    ticks = tuple(
        t.model_copy(
            update={
                "delivery": tuple(
                    d.model_copy(
                        update={
                            "delivered_up_mw": Interval(
                                low=d.requested_pcc_up_mw + low * amplitude,
                                high=d.requested_pcc_up_mw
                                + (low if high is None else high) * amplitude,
                            ),
                            "certified": False,
                        }
                    )
                    for d in t.delivery
                )
            }
        )
        for t in first.ticks
    )
    record = first.model_copy(
        update={"ticks": ticks, "complete_delivery": False, "returned_minute": None}
    )
    return s, r.model_copy(update={"service_records": (record, *r.service_records[1:])})


def test_relative_pass_does_not_rewrite_strict_certification_or_return(executed):
    s, r = synthetic_delivery(executed, 0.0075)
    before = r.model_dump_json()
    assessment = evaluate_service_delivery(s, r)
    first, rejected = assessment.events
    assert first.strict_complete_delivery is False
    assert [t.tracking for t in first.thresholds] == [
        "failed",
        "passed",
        "passed",
        "passed",
    ]
    assert first.thresholds[1].safe_delivery == "passed"
    assert first.thresholds[1].delivery_and_return == "unknown"
    assert first.return_status == "not_observed"
    assert first.regional_errors[0].max_absolute_relative.high == pytest.approx(0.0075)
    assert first.regional_errors[0].rmse_relative.high == pytest.approx(0.0075)
    assert [p.response_minute for p in first.endpoints] == list(range(1, 17))
    assert [p.request_minute for p in first.endpoints] == list(range(16))
    assert first.endpoints[0].requested_mw == s.service_requests[0].requests_mw[0]
    assert rejected.thresholds[1].tracking == "not_applicable"
    summary = assessment.thresholds[1]
    assert summary.accepted == summary.rejected == summary.tracking_passed == 1
    assert summary.accepted_tracking_success_rate == 1
    assert summary.external_tracking_success_rate == summary.acceptance_rate == 0.5
    assert r.model_dump_json() == before
    metrics = paper_run_metrics(s, r, inventory_value_cny_per_stored_mwh=280)
    assert (
        metrics.version == "paper-run-metrics-v3"
        and metrics.service_assessment == assessment
    )
    assert (
        not metrics.service_and_safety_success
    )  # historical strict composite remains strict
    assert PaperRunMetrics.model_validate_json(metrics.model_dump_json()) == metrics


def test_interval_crossing_threshold_is_unknown_not_midpoint_pass(executed):
    s, r = synthetic_delivery(executed, 0.008, 0.012)
    e = evaluate_service_delivery(s, r).events[0]
    assert [t.tracking for t in e.thresholds] == [
        "failed",
        "unknown",
        "passed",
        "passed",
    ]
    assert e.regional_errors[0].rmse_relative.low == pytest.approx(0.008)
    assert e.regional_errors[0].rmse_relative.high == pytest.approx(0.012)


@pytest.mark.parametrize("threshold", [0.005, 0.01, 0.02, 0.05])
@pytest.mark.parametrize("sign", [-1, 1])
def test_closed_threshold_boundary_and_sign(threshold, sign):
    point = sign * threshold
    assert error_verdict((ErrorRange(low=point, high=point),), 1, threshold) == "passed"
    outside = point * 1.0001
    assert (
        error_verdict((ErrorRange(low=outside, high=outside),), 1, threshold)
        == "failed"
    )
    assert (
        error_verdict(
            (ErrorRange(low=-threshold * 2, high=threshold * 2),), 1, threshold
        )
        == "unknown"
    )


def test_error_summary_has_analytic_rms_bounds_without_imputing_missing():
    from math import sqrt
    from oilfield_energy.workflows.baseline_study.service_error_math import (
        summarize_errors,
    )

    summary = summarize_errors(
        (ErrorRange(low=-2, high=3), ErrorRange(low=-4, high=-1), None), 10
    )
    # The two observed absolute-error intervals are [0,3] and [1,4].
    # Thus RMS lies in [sqrt(1/2), sqrt(25/2)], not a three-node zero-filled mean.
    assert (summary.expected_nodes, summary.observed_nodes, summary.missing_nodes) == (
        3,
        2,
        1,
    )
    assert summary.max_absolute_mw == ErrorRange(low=1, high=4)
    assert summary.max_absolute_relative.low == pytest.approx(0.1)
    assert summary.max_absolute_relative.high == pytest.approx(0.4)
    assert summary.rmse_mw.low <= sqrt(0.5)
    assert summary.rmse_mw.high >= sqrt(12.5)
    assert summary.rmse_relative.low == pytest.approx(sqrt(0.5) / 10)
    assert summary.rmse_relative.high == pytest.approx(sqrt(12.5) / 10)


def test_missing_nodes_records_and_reject_all_never_create_success(executed):
    s, r = executed
    first = r.service_records[0]
    incomplete = first.model_copy(update={"ticks": first.ticks[1:]})
    report = evaluate_service_delivery(
        s, r.model_copy(update={"service_records": (incomplete, r.service_records[1])})
    )
    assert report.events[0].thresholds[1].tracking == "unknown"
    assert report.events[0].regional_errors[0].missing_nodes == 1
    empty_tick = first.ticks[0].model_copy(update={"delivery": ()})
    incomplete = first.model_copy(update={"ticks": (empty_tick, *first.ticks[1:])})
    metric = paper_run_metrics(
        s,
        r.model_copy(update={"service_records": (incomplete, r.service_records[1])}),
        inventory_value_cny_per_stored_mwh=280,
    )
    assert metric.service_assessment.events[0].thresholds[1].tracking == "unknown"
    missing = evaluate_service_delivery(s, r.model_copy(update={"service_records": ()}))
    assert missing.thresholds[1].admission_unknown == 2
    assert missing.thresholds[1].accepted_tracking_success_rate is None
    assert missing.thresholds[1].external_tracking_success_rate == 0
    rejected = tuple(
        ServiceRecord(
            call_id=o.call_id,
            start_minute=o.start_minute,
            end_minute=o.start_minute + len(o.requests_mw),
            accepted=False,
        )
        for o in s.service_requests
    )
    summary = evaluate_service_delivery(
        s, r.model_copy(update={"service_records": rejected})
    ).thresholds[1]
    assert summary.rejected == 2 and summary.tracking_failed == 0
    assert (
        summary.accepted_tracking_success_rate is None
        and summary.external_tracking_success_rate == 0
    )


def test_physical_unknown_and_withdrawal_are_separate_from_tracking(executed):
    s, r = synthetic_delivery(executed, 0.0075)
    rows = (r.steps[0].model_copy(update={"physical_verdict": "unknown"}), *r.steps[1:])
    event = evaluate_service_delivery(s, r.model_copy(update={"steps": rows})).events[0]
    assert (
        event.thresholds[1].tracking == "passed"
        and event.thresholds[1].safe_delivery == "unknown"
    )
    rows = (r.steps[0].model_copy(update={"service_withdrawn": True}), *r.steps[1:])
    event = evaluate_service_delivery(s, r.model_copy(update={"steps": rows})).events[0]
    assert event.withdrawn and event.thresholds[1].tracking == "failed"


def test_opposite_regional_errors_do_not_cancel_event_failure(executed):
    s, r = synthetic_delivery(executed, 0.03)
    region = s.domain.regions[0]
    domain = s.domain.model_copy(
        update={"regions": (region, region.model_copy(update={"region": "B"}))}
    )
    offers = tuple(
        o.model_copy(
            update={"requests_mw": tuple((q[0], -q[0]) for q in o.requests_mw)}
        )
        for o in s.service_requests
    )
    s = s.model_copy(update={"domain": domain, "service_requests": offers})
    first = r.service_records[0]
    ticks = []
    for tick in first.ticks:
        a = tick.delivery[0]
        b = a.model_copy(
            update={
                "requested_pcc_up_mw": -a.requested_pcc_up_mw,
                "delivered_up_mw": Interval(
                    low=-a.delivered_up_mw.high, high=-a.delivered_up_mw.low
                ),
            }
        )
        ticks.append(tick.model_copy(update={"delivery": (a, b)}))
    r = r.model_copy(
        update={
            "input_sha256": sha256(s.model_dump_json().encode()).hexdigest(),
            "service_records": (
                first.model_copy(update={"ticks": tuple(ticks)}),
                r.service_records[1],
            ),
        }
    )
    event = evaluate_service_delivery(s, r).events[0]
    assert event.thresholds[1].cluster == "passed"
    assert event.thresholds[1].regions == ("failed", "failed")
    assert event.thresholds[1].tracking == "failed"
    assert event.cluster_errors.amplitude_mw == 2 * region.required_reserve_mw


def test_zero_reserve_is_not_applicable_and_changed_requests_reject(executed):
    s, r = executed
    region = s.domain.regions[0].model_copy(update={"required_reserve_mw": 0})
    s = s.model_copy(
        update={
            "domain": s.domain.model_copy(update={"regions": (region,)}),
            "service_requests": tuple(
                o.model_copy(
                    update={"requests_mw": tuple((0.0,) for _ in o.requests_mw)}
                )
                for o in s.service_requests
            ),
        }
    )
    s = StudyInput.model_validate(s.model_dump())
    first = r.service_records[0]
    first = first.model_copy(
        update={
            "ticks": tuple(
                t.model_copy(
                    update={
                        "delivery": tuple(
                            d.model_copy(update={"requested_pcc_up_mw": 0.0})
                            for d in t.delivery
                        )
                    }
                )
                for t in first.ticks
            )
        }
    )
    r = r.model_copy(
        update={
            "input_sha256": sha256(s.model_dump_json().encode()).hexdigest(),
            "service_records": (first, r.service_records[1]),
        }
    )
    report = evaluate_service_delivery(s, r)
    assert report.events[0].regional_errors[0].rmse_relative is None
    assert report.events[0].thresholds[1].tracking == "not_applicable"
    s, r = executed
    first = r.service_records[0]
    tick = first.ticks[0]
    changed = tick.delivery[0].model_copy(update={"requested_pcc_up_mw": 999})
    bad = first.model_copy(
        update={
            "ticks": (
                tick.model_copy(update={"delivery": (changed,)}),
                *first.ticks[1:],
            )
        }
    )
    with pytest.raises(ValueError, match="external request"):
        evaluate_service_delivery(
            s, r.model_copy(update={"service_records": (bad, r.service_records[1])})
        )
    bad = first.model_copy(update={"ticks": (*first.ticks, first.ticks[0])})
    with pytest.raises(ValueError, match="duplicate"):
        evaluate_service_delivery(
            s, r.model_copy(update={"service_records": (bad, r.service_records[1])})
        )


def test_paired_threshold_statistics_use_runs_and_preserve_strict_scope(executed):
    s, a = synthetic_delivery(executed, 0.0075)
    _, b = synthetic_delivery(executed, 0.03)
    b = b.model_copy(update={"method": "B1-common"})
    left = paper_run_metrics(s, a, inventory_value_cny_per_stored_mwh=280)
    right = paper_run_metrics(s, b, inventory_value_cny_per_stored_mwh=280)
    report = paired_paper_metrics((left,), (right,), seed=9, draws=100)
    assert report.version == "paper-paired-metrics-v3"
    assert report.both_successful == 0  # original strict composite
    primary = report.service_thresholds[1]
    assert primary.independent_runs == 1  # NOT 2 offers or 16 minutes
    assert primary.tracking_rate_difference_mean == 0.5
    assert primary.tracking_rate_difference_ci95 == (0.5, 0.5)
    assert report.service_thresholds[-1].tracking_rate_difference_mean == 0
    assert len(report.comparison_sources) == 1
    assert PairedPaperMetrics.model_validate_json(report.model_dump_json()) == report


def test_actual_service_cli_metrics_figures_and_archive(executed, tmp_path):
    s, r = executed
    assert replay_study(s, r) == 18
    (tmp_path / "input.json").write_text(s.model_dump_json(), encoding="utf-8")
    (tmp_path / "result.json").write_text(r.model_dump_json(), encoding="utf-8")
    original = (tmp_path / "result.json").read_bytes()
    main(
        [
            "metrics",
            str(tmp_path / "input.json"),
            str(tmp_path / "result.json"),
            "--inventory-value",
            "280",
            "--output",
            str(tmp_path / "metrics.json"),
        ]
    )
    metric = PaperRunMetrics.model_validate_json(
        (tmp_path / "metrics.json").read_bytes()
    )
    assert len(metric.service_assessment.thresholds) == 4
    main(
        [
            "trace-figures",
            str(tmp_path / "input.json"),
            str(tmp_path / "result.json"),
            "--output",
            str(tmp_path / "figures"),
        ]
    )
    archive = json.loads((tmp_path / "figures/manifest.json").read_text())
    assert archive["replayed_steps"] == [18] and archive["source_unchanged"]
    saved = tmp_path / "figures/P-common-service-assessment.json"
    assert json.loads(saved.read_text())["primary_threshold"] == 0.01
    for name, digest in archive["files_sha256"].items():
        assert sha256((tmp_path / "figures" / name).read_bytes()).hexdigest() == digest
    assert (tmp_path / "result.json").read_bytes() == original


def test_two_seed_pairing_bootstraps_runs_and_retains_historical_shapes(executed):
    s, pass_result = synthetic_delivery(executed, 0.0075)
    _, fail_result = synthetic_delivery(executed, 0.03)
    left, right = [], []
    for seed, a, b in (
        (10001, pass_result, fail_result),
        (10002, fail_result, pass_result),
    ):
        study = s.model_copy(update={"seed": seed})
        digest = sha256(study.model_dump_json().encode()).hexdigest()
        for rows, result, method in ((left, a, "P-common"), (right, b, "B1-common")):
            result = result.model_copy(
                update={"seed": seed, "method": method, "input_sha256": digest}
            )
            rows.append(
                paper_run_metrics(study, result, inventory_value_cny_per_stored_mwh=280)
            )
    report = paired_paper_metrics(
        tuple(left), tuple(reversed(right)), seed=9, draws=1000
    )
    primary = report.service_thresholds[1]
    assert primary.independent_runs == 2
    assert primary.left.external_offers == primary.right.external_offers == 4
    assert primary.tracking_rate_difference_mean == 0
    assert primary.tracking_rate_difference_ci95 == (-0.5, 0.5)
    # Old metrics are read as old metrics, never silently upgraded to 1% success.
    legacy_data = left[0].model_dump()
    legacy_data.update(version="paper-run-metrics-v1")
    legacy_data.pop("service_assessment")
    legacy_data.pop("comparison")
    legacy = PaperRunMetrics.model_validate(legacy_data)
    assert legacy.model_dump() == legacy_data
    with pytest.raises(ValueError, match="provenance version"):
        paired_paper_metrics((legacy,), (right[0],), seed=9)
    assert (
        PaperRunMetrics.model_json_schema(mode="serialization")["additionalProperties"]
        is False
    )


def test_e5_comparison_provenance_and_missing_relative_curves(executed):
    from oilfield_energy.workflows.baseline_study.contracts import StudyComparison
    from oilfield_energy.workflows.paper_reporting.contracts import ComparisonTrace
    from oilfield_energy.workflows.paper_reporting.api import comparison_trace_plot

    s, r = executed
    comparison = StudyComparison(
        case_id="E5-fixture",
        input_sha256=r.input_sha256,
        profile="full",
        candidate_configuration_sha256="",
        common_planner_sha256=sha256(b"").hexdigest(),
    )
    a = paper_run_metrics(
        s, r, inventory_value_cny_per_stored_mwh=280, comparison=comparison
    )
    a1_study = StudyInput.model_validate(
        s.model_copy(
            update={
                "run_id": "E5-fixture-A1",
                "settings": s.settings.model_copy(update={"profile": "A1"}),
            }
        ).model_dump()
    )
    a1_result = run_study(
        a1_study,
        "P-common",
        select_library,
        lambda frame, seconds: CandidateProposal(commands=s.terminal, source="fixture"),
    )
    assert replay_study(a1_study, a1_result) == 18
    a1_comparison = comparison.model_copy(
        update={"input_sha256": a1_result.input_sha256, "profile": "A1"}
    )
    b = paper_run_metrics(
        a1_study,
        a1_result,
        inventory_value_cny_per_stored_mwh=280,
        comparison=a1_comparison,
    )
    paired = paired_paper_metrics((a,), (b,), seed=9, draws=100)
    assert paired.left == "P-common/full/full" and len(paired.service_thresholds) == 4
    assert paired.right == "P-common/A1/full"
    plot = comparison_trace_plot(
        (
            ComparisonTrace(study=s, result=r, comparison=comparison),
            ComparisonTrace(study=a1_study, result=a1_result, comparison=a1_comparison),
        )
    )
    sensitivity = next(p for p in plot.panels if "sensitivity" in p.title)
    assert sensitivity.lines[0].x == (0.5, 1, 2, 5)
    error_panel = next(p for p in plot.panels if "endpoint error bound" in p.title)
    rejected = next(line for line in error_panel.lines if "second: upper" in line.label)
    assert all(y is None for y in rejected.y)
    assert any(source.role.endswith(":service-assessment") for source in plot.sources)

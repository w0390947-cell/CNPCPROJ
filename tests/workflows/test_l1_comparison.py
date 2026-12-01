"""Same-target comparison, causal inputs, retained proof and independent replay."""

import pytest
from oilfield_energy.workflows.literature_service.api import (
    compare_l1,
    replay_l1,
    run_l1_method,
    assess_l1,
    l1_grid_requests,
)
from oilfield_energy.workflows.literature_service.contracts import (
    L1Request,
    L1NetworkCase,
    DLRACRequest,
)
from oilfield_energy.workflows.paper_reporting.api import l1_trace_plot
from tests.support.baseline_study import small_study
from tests.support.literature_service import dedicated_study
from oilfield_energy.workflows.cluster_execution.api import bind_cluster_domain


def setup(direction="discharge", minutes=8, trace=(0.1, 0.1)):
    study = small_study(minutes).model_copy(update={"tasks": ()})
    request = L1Request(
        direction=direction,
        network_condition="unconstrained",
        search=DLRACRequest(
            discharge_requests_mw=trace,
            reserved_mwh=0.03,
            recovery_minutes=minutes - len(trace),
            scales=(1, 0.5, 0),
            svg_shifts_mvar=(0,),
            projection_budget_seconds=study.settings.decision_budget_seconds,
        ),
    )
    return study, request


@pytest.mark.parametrize("direction", ("discharge", "charge"))
def test_same_target_bidirectional_physical_and_proof_replay(direction):
    study, request = setup(direction)
    result = compare_l1(study, request)
    assert result.both_successful
    assert result.runs[0].target_energy_mwh == result.runs[1].target_energy_mwh
    assert result.runs[0].baseline_commands == result.runs[1].baseline_commands
    assert all(not r.sampled_tracking for r in result.runs)
    assert all(r.complete_bill_cny is not None for r in result.runs)
    assert replay_l1(study, result) == 16
    p = result.runs[1]
    assert p.initial_path_established
    assert all(
        row.decision is not None
        and row.decision.path is not None
        and row.decision.path.start_minute + len(row.decision.path.commands) == 8
        for row in p.steps
    )
    report = assess_l1(study, result)
    assert all(
        r.call_energy_error_mwh is not None and abs(r.call_energy_error_mwh) > 1e-6
        for r in report.runs
    )
    assert {m.constraint for m in report.runs[0].margins} >= {
        "cluster_pf",
        "energy",
        "active_ramp",
    }
    assert len(l1_trace_plot(study, result).panels) == 5


@pytest.mark.parametrize("method", ("DLR-AC-directional-v1", "P-L1-common-target-v1"))
def test_future_requests_and_future_actual_load_cannot_rewrite_first_action(method):
    study, request = setup()
    regions = tuple(
        r.model_copy(
            update={
                "forecasts": tuple(
                    f.model_copy(
                        update={
                            "load_p_mw": tuple(
                                p.model_copy(
                                    update={"low": p.low * 0.9, "high": p.high * 1.1}
                                )
                                for p in f.load_p_mw
                            )
                        }
                    )
                    for f in r.forecasts
                )
            }
        )
        for r in study.domain.regions
    )
    study = study.model_copy(
        update={
            "domain": bind_cluster_domain(
                study.domain.model_copy(update={"regions": regions})
            )
        }
    )
    first = run_l1_method(study, request, method)
    changed = request.model_copy(
        update={
            "search": request.search.model_copy(
                update={"discharge_requests_mw": (0.1, 0.8)}
            )
        }
    )
    second = run_l1_method(study, changed, method)
    assert first.steps[0].command == second.steps[0].command
    assert first.steps[0].physical == second.steps[0].physical
    # Future realization is different but stays inside the same declared domain.
    observations = list(study.observations)
    observations[-1] = tuple(
        f.model_copy(
            update={
                "load_p_mw": tuple(
                    p.model_copy(update={"low": p.low * 1.05, "high": p.high * 1.05})
                    for p in f.load_p_mw
                )
            }
        )
        for f in observations[-1]
    )
    changed_study = study.model_copy(update={"observations": tuple(observations)})
    third = run_l1_method(changed_study, request, method)
    assert first.steps[0].command == third.steps[0].command


def test_p_rejects_unreturnable_action_and_retains_original_deadline():
    study, request = setup(minutes=3, trace=(0.3, 0.3))
    result = compare_l1(study, request)
    p = result.runs[1]
    assert p.initial_path_established
    assert any(row.decision.source == "backup" for row in p.steps)
    assert not p.endpoint_tracking
    assert p.returned_at_deadline
    assert result.common_success_cost_difference_p_minus_dlr_cny is None
    assert result.complete_cost_difference_p_minus_dlr_cny is not None
    assert replay_l1(study, result) == 6


@pytest.mark.parametrize(
    "tamper", ("path", "summary", "physical", "allocation", "identity")
)
def test_replay_rejects_changed_scientific_evidence(tamper):
    study, request = setup()
    result = compare_l1(study, request)
    p = result.runs[1]
    if tamper == "path":
        path = p.steps[0].decision.path
        changed = path.model_copy(update={"terminal_proof_digest": "0" * 64})
        row = p.steps[0].model_copy(
            update={
                "decision": p.steps[0].decision.model_copy(update={"path": changed})
            }
        )
        p = p.model_copy(update={"steps": (row,) + p.steps[1:]})
    elif tamper == "summary":
        p = p.model_copy(update={"sampled_tracking": True})
    elif tamper == "physical":
        row = p.steps[0].model_copy(
            update={
                "physical": p.steps[0].physical.model_copy(update={"purchase_cny": 999})
            }
        )
        p = p.model_copy(update={"steps": (row,) + p.steps[1:]})
    elif tamper == "allocation":
        row = p.steps[0].model_copy(update={"reference_storage_mw": (0.05,)})
        p = p.model_copy(update={"steps": (row,) + p.steps[1:]})
    else:
        p = p.model_copy(update={"input_sha256": "0" * 64})
    with pytest.raises(ValueError):
        replay_l1(study, result.model_copy(update={"runs": (result.runs[0], p)}))


def test_dynamic_cluster_allocation_does_not_prescribe_regional_requests():
    _, request = setup(trace=(0.8, 0.8), minutes=10)
    request = request.model_copy(
        update={"search": request.search.model_copy(update={"reserved_mwh": 0.1})}
    )
    study = dedicated_study(asymmetric=True)
    result = compare_l1(study, request)
    assert all(r.endpoint_tracking for r in result.runs)
    assert all(abs(r.steps[0].physical.after[0].p_mw[0]) < 1e-10 for r in result.runs)
    assert all(
        r.steps[0].physical.after[1].p_mw[0] == pytest.approx(0.8) for r in result.runs
    )


def test_grid_freezes_both_directions_and_explicit_network_settings():
    _, request = setup()
    networks = (
        L1NetworkCase(condition="unconstrained"),
        L1NetworkCase(
            condition="branch_limited",
            branch_region="SC",
            branch_child_bus="SC_FLEX",
            branch_rating_mva=1.21,
        ),
        L1NetworkCase(condition="cluster_pf_limited", cluster_pf_target=0.9928),
    )
    rows = l1_grid_requests(request, networks, (0.1, 0.3))
    assert len(rows) == 12
    assert {r.direction for r, _ in rows} == {"charge", "discharge"}
    assert {r.network_condition for r, _ in rows} == {n.condition for n in networks}
    with pytest.raises(ValueError):
        l1_grid_requests(request, networks, (0.1, 0.1))
    with pytest.raises(ValueError):
        L1NetworkCase(condition="branch_limited")


def test_budget_difference_is_rejected():
    study, request = setup()
    with pytest.raises(ValueError, match="share"):
        compare_l1(
            study,
            request.model_copy(
                update={
                    "search": request.search.model_copy(
                        update={"projection_budget_seconds": 1}
                    )
                }
            ),
        )


def test_p_does_not_inherit_dlr_per_device_virtual_energy_limits():
    _, request = setup(trace=(0.8, 0.8), minutes=10)
    study = dedicated_study(asymmetric=True)
    result = compare_l1(study, request)
    dlr, p = result.runs
    assert dlr.reference_energy_scope == "DLR_virtual_truncation"
    assert p.reference_energy_scope == "physical_bounds_and_P_return_certificate"
    assert not dlr.endpoint_tracking
    assert p.endpoint_tracking and p.returned_at_deadline
    assert (
        p.steps[0].reference_energy_available_mwh[1]
        > dlr.steps[0].reference_energy_available_mwh[1]
    )


def test_cli_archive_replay_and_file_drift_rejection(tmp_path):
    import json
    from oilfield_energy.bootstrap.experiments import main

    study, request = setup()
    source = tmp_path / "input.json"
    configuration = tmp_path / "request.json"
    source.write_text(study.model_dump_json(), encoding="utf-8")
    configuration.write_text(request.model_dump_json(), encoding="utf-8")
    output = tmp_path / "run"
    main(["l1-compare", str(source), str(configuration), "--output", str(output)])
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["source_unchanged"] and manifest["replayed_steps"] == 16
    main(["l1-replay", str(output)])
    assessment = json.loads((output / "assessment.json").read_text(encoding="utf-8"))
    assessment["runs"][0]["sampled_tracking"] = True
    (output / "assessment.json").write_text(json.dumps(assessment), encoding="utf-8")
    with pytest.raises(ValueError, match="artifact differs"):
        main(["l1-replay", str(output)])

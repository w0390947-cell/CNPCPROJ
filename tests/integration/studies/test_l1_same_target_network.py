"""Three actual network regimes, each with a complete cycle in both directions."""

import pytest
from oilfield_energy.bootstrap.adapters.l1_inputs import original_l1_input
from oilfield_energy.workflows.literature_service.api import (
    compare_l1,
    replay_l1,
    assess_l1,
)
from oilfield_energy.workflows.literature_service.contracts import (
    L1Request,
    L1NetworkCase,
    DLRACRequest,
)


@pytest.mark.parametrize("direction", ("discharge", "charge"))
@pytest.mark.parametrize(
    "network",
    (
        L1NetworkCase(condition="unconstrained"),
        L1NetworkCase(
            condition="branch_limited",
            branch_region="SC",
            branch_child_bus="SC_FLEX",
            branch_rating_mva=1.21,
        ),
        L1NetworkCase(condition="cluster_pf_limited", cluster_pf_target=0.9928),
    ),
)
def test_original_network_same_target_cycles_keep_actual_constraint_evidence(
    tmp_path, direction, network
):
    request = L1Request(
        direction=direction,
        network_condition=network.condition,
        search=DLRACRequest(
            discharge_requests_mw=(0.3, 0.3),
            reserved_mwh=0.03,
            recovery_minutes=6,
            scales=(1, 0.5, 0.25, 0),
            transfers=(-1, 1),
            svg_shifts_mvar=(0, 0.1),
            projection_budget_seconds=60,
        ),
    )
    study = original_l1_input(request, network, 1)
    result = compare_l1(study, request)
    report = assess_l1(study, result)
    for name, model in (
        ("input", study),
        ("comparison", result),
        ("assessment", report),
    ):
        (tmp_path / (name + ".json")).write_text(
            model.model_dump_json(), encoding="utf-8"
        )
    assert replay_l1(study, result) == 16
    assert all(r.physical_certified for r in result.runs)
    assert all(not r.sampled_tracking for r in result.runs)
    if network.condition == "unconstrained":
        assert result.both_successful
    else:
        expected = (
            "branch envelope"
            if network.condition == "branch_limited"
            else "joint continuous power factor"
        )
        # Activation belongs to the shared scenario. A controller that avoids
        # the tight branch must not be required to first propose a violation.
        assert any(
            any(expected in reason for reason in r.all_candidate_rejections)
            for r in report.runs
        )
    for run in result.runs:
        for row in run.steps:
            for sample in row.physical.samples:
                for region, initial, state in zip(
                    study.domain.regions, run.baseline_commands, sample.states
                ):
                    for j, device in enumerate(region.devices.resources):
                        if device.kind != "storage":
                            assert state.p_mw[j] == pytest.approx(
                                initial.p_mw[j], abs=1e-10
                            )
                        if device.kind != "svg":
                            assert state.q_mvar[j] == pytest.approx(
                                initial.q_mvar[j], abs=1e-10
                            )

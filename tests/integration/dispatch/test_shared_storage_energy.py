"""Physical SCIP plans must account for a forced within-minute reversal."""

from dataclasses import replace

import pytest

from oilfield_energy.misocp_model import solve_case_misocp
from oilfield_energy.modules.dispatch.api import assess_storage_reachability
from tests.integration.dispatch.test_storage_reachability import case_and_policy


@pytest.mark.parametrize("initial,target", ((0.2, 2.0001), (-0.2, 1.9999)))
def test_forced_reversal_matches_independent_triangles_and_throughput(initial, target):
    case, _ = case_and_policy(initial=initial, terminal=target)
    case = replace(
        case,
        assumptions=replace(case.assumptions, terminal_energy_tolerance_mwh=1e-8),
        storage_reachability={
            name: value.model_copy(update={"terminal_tolerance_mwh": 1e-8})
            for name, value in case.storage_reachability.items()
        },
    )
    result = solve_case_misocp(
        case, ["A"], cluster_coordination=False, time_limit_seconds=15
    )
    assert result.success, result.message
    row = result.microgrids["A"]
    power = float(row["storage_discharge_mw"][0] - row["storage_charge_mw"][0])
    assert power * initial < 0
    positive, negative = max(initial, power), -min(initial, power)
    discharged = positive**2 / (120 * (positive + negative))
    charged = negative**2 / (120 * (positive + negative))
    expected = 2 + 0.95 * charged - discharged / 0.95
    assert row["storage_energy_mwh"][-1] == pytest.approx(expected, abs=1e-7)
    assert row["storage_trajectory_charge_mwh"][0] == pytest.approx(charged, abs=1e-7)
    assert row["storage_trajectory_discharge_mwh"][0] == pytest.approx(
        discharged, abs=1e-7
    )
    proof = assess_storage_reachability(
        case.storage_reachability["A"],
        p_mw=(power,),
        energy_mwh=tuple(row["storage_energy_mwh"]),
    )
    assert proof.status == "passed"

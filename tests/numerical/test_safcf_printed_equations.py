"""Literal-equation diagnostics; no attribution of an unreported repair to Hu.

Source mapping and local equation-image hashes belong to the E0 report. These
small analytic fixtures need neither the external article nor a network call.
"""

import json

import pytest

from oilfield_energy.modules.dispatch.api import (
    original_soft_bounds,
    printed_safcf_slope_update,
)


def test_printed_difference_sign_and_learning_rate_are_preserved(tmp_path):
    # V(E) = 100*(2-E): derivative is -100, independent of sampled trajectory.
    common = dict(
        current_energy_mwh=1.5,
        cost_cny=50,
        plus_cost_cny=25,
        minus_cost_cny=75,
        interval_width_mwh=0.25,
        previous_slope_cny_per_mwh=-40,
        learning_rate=0.25,
    )
    rows = []
    for previous, expected in ((2, (-100, -55)), (1, (100, -5)), (1.5, (100, -5))):
        request = dict(common, previous_energy_mwh=previous)
        result = printed_safcf_slope_update(**request)
        rows.append({"request": request, "estimate_and_update": result})
        assert result == expected
    (tmp_path / "printed-slopes.json").write_text(
        json.dumps(
            {
                "interpretation": "positive partition width, literal numerators",
                "conventional_derivative": -100,
                "observations": rows,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    for rate, expected in ((0, -40), (1, -100)):
        assert (
            printed_safcf_slope_update(
                **(common | {"previous_energy_mwh": 2, "learning_rate": rate})
            )[1]
            == expected
        )


@pytest.mark.parametrize(
    "changes",
    [
        {"interval_width_mwh": 0},
        {"learning_rate": 1.1},
        {"plus_cost_cny": float("inf")},
        {"current_energy_mwh": float("nan")},
    ],
)
def test_unknown_or_infeasible_perturbed_values_are_not_training_samples(changes):
    request = dict(
        previous_energy_mwh=2,
        current_energy_mwh=1.5,
        cost_cny=50,
        plus_cost_cny=25,
        minus_cost_cny=75,
        interval_width_mwh=0.25,
        previous_slope_cny_per_mwh=-40,
        learning_rate=0.25,
    )
    with pytest.raises(ValueError):
        printed_safcf_slope_update(**(request | changes))


def test_fixed_plan_point_domain_excludes_both_training_perturbations():
    # Printed (14)-(16), eta=1 and signed increments fix every feasible node.
    bounds = original_soft_bounds(0, 4, 2, (0.25, -0.5, 0.25))
    assert bounds.lower_mwh == bounds.upper_mwh == (2, 2.25, 1.75, 2)
    for low, high in zip(bounds.lower_mwh, bounds.upper_mwh, strict=True):
        assert not low <= low - 0.25 <= high
        assert not low <= high + 0.25 <= high

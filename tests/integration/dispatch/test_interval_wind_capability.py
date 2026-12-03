"""Check renewable direction and Q/P bounds at dispatched power through SCIP."""

from math import hypot

import pytest

from oilfield_energy.modules.dispatch.adapters.interval_scip import solve_intervals
from oilfield_energy.modules.dispatch.contracts import (
    IntervalDispatchInput, IntervalNoSolution, IntervalPccTarget, IntervalRenewable,
)


@pytest.mark.parametrize("p,q,injection_only,feasible", [
    (0, 0, True, True),
    (0, 0.01, True, False),
    (3, 0.999, True, True),
    (3, 1.0, True, False),
    (3, -0.1, True, False),
    (3, -0.1, False, True),
    (5, 1.665, True, True),
])
def test_wind_capability_at_dispatched_power(p, q, injection_only, feasible):
    wind = IntervalRenewable(
        "wind", "pcc", (5,), apparent_mva=hypot(5, 1.665),
        reactive_limit_mvar=1.665, reactive_over_active=0.333,
        reactive_injection_only=injection_only,
    )
    # At one bus a fixed interchange gives an exact required device P and Q.
    study = IntervalDispatchInput(
        buses=("pcc",), pcc="pcc", base_mva=10, branches=(), storage=(), renewables=(wind,),
        p_load_mw=((6,),), q_load_mvar=((q,),), purchase_price=(100,), step_minutes=15,
        min_voltage_pu=0.95, max_voltage_pu=1.05, pcc_max_mw=10, min_power_factor=0.95,
        storage_throughput_price=0, solver_seconds=5, pcc_target=IntervalPccTarget(6 - p, 0),
    )
    if feasible:
        solution = solve_intervals(study)
        assert solution.wind_pv_mw["wind"] == pytest.approx((p,), abs=1e-7)
        assert solution.resource_q_mvar["wind"] == pytest.approx((q,), abs=1e-7)
    else:
        with pytest.raises(IntervalNoSolution, match="infeasible"):
            solve_intervals(study)

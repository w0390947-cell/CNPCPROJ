"""Inward limits also apply when the nominal network is the only scenario."""

from dataclasses import replace

import pytest

from oilfield_energy.modules.dispatch.adapters.interval_scip import solve_intervals
from oilfield_energy.modules.dispatch.contracts import (
    IntervalBranch,
    IntervalDispatchInput,
    IntervalNetworkReserve,
    IntervalNoSolution,
)


def fixed_feeder():
    return IntervalDispatchInput(
        buses=("pcc", "load"), pcc="pcc", base_mva=10,
        branches=(IntervalBranch("pcc", "load", 0.01, 0.02, 1.0, 2.0),),
        renewables=(), storage=(), p_load_mw=((0, 1),), q_load_mvar=((0, 0),),
        purchase_price=(100,), step_minutes=15, min_voltage_pu=.95, max_voltage_pu=1.05,
        pcc_max_mw=5, min_power_factor=.9, storage_throughput_price=0, solver_seconds=5,
    )


@pytest.mark.parametrize("reserve", [
    IntervalNetworkReserve(voltage_low_pu=(0, .05)),
    IntervalNetworkReserve(voltage_high_pu=(0, .06)),
    IntervalNetworkReserve(branch_mva=(1.1,)),
])
def test_nonzero_offsets_cannot_be_dropped_without_load_corners(reserve):
    base = fixed_feeder()
    assert 1 < solve_intervals(base).pcc_p_mw[0] < 1.01
    with pytest.raises(IntervalNoSolution):
        solve_intervals(replace(base, network_reserve=(reserve,)))

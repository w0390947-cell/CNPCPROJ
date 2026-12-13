"""Independent necessary ramp checks across lag, settling and active power floors."""

from fractions import Fraction as F

import pytest

from experiments.optimization_goal.audit_wind_braking import output_floor


def test_unavoidable_drop_and_marginally_possible_drop():
    floor = output_floor(1., .125, 1., 0., .0001, 3)
    assert floor == F(5, 8)
    assert output_floor(1., .125, 1., 0., .0001, 8) == 0


def test_braking_bound_includes_lag_and_settling():
    assert output_floor(.5, 1., .5, 0., 1/1024, 1) == F(255, 1024)
    assert output_floor(.5, 1., .5, .125, 1/1024, 16) == F(1, 8)
    assert output_floor(1/1024, 1., .5, 0., 1/1024, 1) == 0


@pytest.mark.parametrize("ramp,alpha", [(-1., 1.), (.1, 1.1), (.1, 0.)])
def test_reject_invalid_actuator_data(ramp, alpha):
    with pytest.raises(ValueError):
        output_floor(.5, ramp, alpha, 0., .0001, 3)

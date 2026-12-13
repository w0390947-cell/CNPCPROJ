"""Bound complementary regional load paths and retain jump-side checks."""

import pytest

from experiments.optimization_goal.certify_joined_cluster_native_ac import NativeAcSummary
from experiments.optimization_goal.cluster_native_ac import NativeDemandPath, NodalPoint
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyDomain
from tests.support.ac_envelope import network
from tests.support.cluster_safety import safety_domain


def _point(megawatts: float) -> NodalPoint:
    zero = PowerInterval(low=0, high=0)
    return (zero, PowerInterval(low=megawatts, high=megawatts)), (zero, zero)


def _domain() -> ClusterSafetyDomain:
    domain = safety_domain(reserve=False)
    return domain.model_copy(
        update={
            "regions": tuple(
                region.model_copy(update={"network": network()}) for region in domain.regions[:2]
            ),
            "import_limit_mw": 2.55,
            "pf_target": 0.9,
        }
    )


def test_native_group_subdivision_keeps_the_full_minute_covered() -> None:
    rise = tuple(_point(0.5 + second / 60) for second in range(61))
    fall = rise[::-1]
    summary = NativeAcSummary()
    summary.certify_minute(
        _domain(), (NativeDemandPath(rise, rise[-1]), NativeDemandPath(fall, fall[-1])), 0, 60
    )
    assert summary.group_widths == {30: 2}
    assert summary.regional_checks == 6
    assert summary.opening_checks == 0


def test_native_group_rejects_an_unsafe_right_side_of_a_load_step() -> None:
    continuous = (_point(1.0),) * 61
    above_capacity = _point(1.5)
    with pytest.raises(ValueError, match="unproven right boundary at second 60"):
        NativeAcSummary().certify_minute(
            _domain(), (NativeDemandPath(continuous, above_capacity),) * 2, 0, 30
        )

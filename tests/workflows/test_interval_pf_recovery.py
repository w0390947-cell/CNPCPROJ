"""Recovery only spends the remaining window budget on isolated numerical PF misses."""

import pytest

from oilfield_energy.bootstrap.adapters import interval_pf_recovery as recovery
from oilfield_energy.modules.dispatch.contracts import IntervalNetworkReserve, UncertifiedIntervalPlan
from oilfield_energy.modules.power_flow.contracts import (
    ACBoxCertificate,
    NetworkEnvelopeFailure,
    PowerFactorEnvelopeFailure,
    PowerInterval,
)
from oilfield_energy.workflows.cluster_execution.api import ForecastReplan, ForecastReview


def failure(q: float) -> PowerFactorEnvelopeFailure:
    return PowerFactorEnvelopeFailure(
        "power factor envelope", "area", 15, 0.8,
        PowerInterval(low=1, high=1), PowerInterval(low=q, high=q),
    )


def test_repeated_numerical_failure_stops_with_the_original_limit():
    attempts = []
    ticks = iter([10.0, 11.0, 12.0])

    def solve(margins, seconds):
        attempts.append((dict(margins), seconds))
        raise failure(0.75000001)

    with pytest.raises(ValueError, match="已重算 1 次") as error:
        recovery.certified_interval_plan(solve, {"area": 10}, 5, clock=lambda: next(ticks))
    assert len(attempts) == 2
    assert attempts[0] == ({}, 5)
    assert attempts[1][0][("area", 15)] > 1e-8
    assert attempts[1][1] == 4
    assert "要求 0.8" in str(error.value)


@pytest.mark.parametrize(("q", "elapsed"), [(0.81, 0.1), (0.75000001, 5.0)])
def test_real_violation_or_exhausted_budget_does_not_retry(q, elapsed):
    ticks = iter([0, elapsed])

    def solve(margins, seconds):
        assert not margins
        raise failure(q)

    with pytest.raises(ValueError, match="已重算 0 次"):
        recovery.certified_interval_plan(solve, {"area": 10}, 5, clock=lambda: next(ticks))


def test_infeasible_tightened_model_reports_unresolved_original_plan():
    def solve(margins, seconds):
        if not margins:
            raise failure(0.75000001)
        raise ValueError("interval dispatch returned no solution (infeasible)")

    with pytest.raises(ValueError, match="未取得通过校核的计划.*重算返回.*infeasible"):
        recovery.certified_interval_plan(solve, {"area": 10}, 5)


def test_forecast_and_numerical_repairs_share_one_deadline():
    times = iter((10, 11, 13))
    key = ("area", 0)
    reserves = {key: IntervalNetworkReserve()}
    update = IntervalNetworkReserve(pf_positive_mvar=0.05)
    budgets = []

    def solve(margins, seconds):
        budgets.append(seconds)
        if reserves[key] != update:
            raise ForecastReplan(["minute 7 forecast PF"], {key: update})
        if not margins:
            raise failure(0.75000001)
        return "checked"

    plan, checks = recovery.certified_interval_plan(solve, {"area": 10}, 5, reserves=reserves,
                                                   clock=lambda: next(times))
    assert plan == "checked" and budgets == [5, 4, 2]
    assert [c.code for c in checks] == ["FORECAST_REPLAN", "PF_REPLAN"]


def test_forecast_budget_exhaustion_retains_minute_and_constraint():
    times = iter((10, 15))
    def solve(margins, seconds):
        raise ForecastReplan(["第 7 分钟，支路容量"], {("area", 0): IntervalNetworkReserve()})

    with pytest.raises(UncertifiedIntervalPlan, match=r"第 7 分钟，支路容量.*规划时间已用尽"):
        recovery.certified_interval_plan(solve, {"area": 10}, 5, reserves={}, clock=lambda: next(times))


@pytest.mark.parametrize("p_low", [1.5e-9, -1.5e-9])
def test_near_zero_pf_replan_tightens_both_pcc_axes_only_in_affected_period(p_low):
    p = PowerInterval(low=p_low, high=2e-9)
    q = PowerInterval(low=-2e-9, high=2.2e-9)
    if p_low >= 0:
        failure = PowerFactorEnvelopeFailure("power factor envelope", "area", 15, 0.95, p, q)
    else:
        cert = ACBoxCertificate(
            certified=False, reason="PCC import envelope, power factor envelope",
            pcc_p_mw=p, pcc_q_mvar=q,
        )
        failure = NetworkEnvelopeFailure(cert.reason, "area", 15, cert)
    earlier, affected = ("area", 0), ("area", 1)
    untouched = IntervalNetworkReserve()
    reserves = {earlier: untouched, affected: untouched}
    times = iter((5, 6))

    def solve(margins, seconds):
        assert not margins
        assert reserves[earlier] == untouched
        row = reserves[affected]
        if not row.import_low_mw:
            review = ForecastReview(reserves, feasibility_tolerance=1e-8)
            review.reject(1, failure, None, base=10, maximum_p=25, minimum_pf=.95,
                          model_p=2e-9, model_q=0)
            review.finish()
        assert seconds == 4
        assert row.import_low_mw >= 2e-7
        assert row.pf_positive_mvar > 0 and row.pf_negative_mvar > 0
        return "independently certified"

    result, checks = recovery.certified_interval_plan(
        solve, {"area": 10}, 5, reserves=reserves, clock=lambda: next(times),
    )
    assert result == "independently certified"
    assert [c.code for c in checks] == ["FORECAST_REPLAN"]
    assert "时段 2" in checks[0].reason
    assert "受电下限裕量" in checks[0].reason and "正、负无功裕量" in checks[0].reason

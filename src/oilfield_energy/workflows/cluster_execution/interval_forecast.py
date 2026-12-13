"""Translate minute AC evidence into bounded proposals for the interval solver."""

from collections.abc import Sequence
from dataclasses import replace
from fractions import Fraction
from math import acos, hypot, tan

from oilfield_energy.kernel.enclosures import lower
from oilfield_energy.modules.dispatch.contracts import (
    IntervalLoadPoint,
    IntervalNetworkReserve,
    LoadDeviation,
    UncertifiedIntervalPlan,
)
from oilfield_energy.modules.power_flow.api import downstream_buses
from oilfield_energy.modules.power_flow.contracts import (
    NetworkEnvelopeFailure,
    PowerFactorEnvelopeFailure,
    PowerInterval,
    RadialEnvelope,
)
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.resources.contracts import (
    DeviceBox,
    DeviceModel,
    MultiDeviceState,
)

from .contracts import ClusterRegionDomain, ExecutionCheck, RegionalExecution


def require_parent_import_capacity(region: ClusterRegionDomain, start: int, stop: int) -> None:
    """Reject only a strict deficiency even before nonnegative series losses.

    Give every device its maximum active power throughout. This is a necessary
    check on the fixed forecast and topology, never evidence of feasibility.
    """
    if not region.required_parent_receiving_branches:
        return
    if not 0 <= start < stop <= len(region.forecasts):
        raise ValueError("station direction window exceeds the declared forecasts")
    grid = region.network
    if any(line.r_pu < 0 for line in grid.branches):
        raise ValueError("station import screen requires nonnegative series resistance")
    trees = downstream_buses(grid)
    for index in region.required_parent_receiving_branches:
        buses = trees[index]
        names = {grid.buses[i] for i in buses}
        supply = sum(
            (Fraction(d.p.high) for d in region.devices.resources if d.bus in names), Fraction()
        )
        for minute in range(start, stop):
            forecast = region.forecasts[minute]
            deficit = sum((Fraction(forecast.load_p_mw[i].low) for i in buses), Fraction()) - supply
            if deficit > 0:
                branch = grid.branches[index]
                raise UncertifiedIntervalPlan(
                    f"{region.region} 第 {minute} 分钟支路 {index} 父端 {grid.buses[branch.parent]} "
                    f"受电不可行。下游最小负荷超过全部设备出力上限，未计线路损耗已需送出 "
                    f"{lower(deficit)!r} MW。",
                    ac_assessed=False,
                )


def load_deviation(
    nominal_p: float,
    nominal_q: float,
    p: Sequence[PowerInterval],
    q: Sequence[PowerInterval],
) -> LoadDeviation:
    return LoadDeviation(
        sum(x.low for x in p) - nominal_p,
        sum(x.high for x in p) - nominal_p,
        sum(x.low for x in q) - nominal_q,
        sum(x.high for x in q) - nominal_q,
    )


def scheduled_box(
    devices: DeviceModel, plan: RegionalExecution, period: int
) -> DeviceBox:
    return point_box(
        MultiDeviceState(
            p_mw=tuple(
                plan.resource_p_mw[r.resource_id][period] for r in devices.resources
            ),
            q_mvar=tuple(
                plan.resource_q_mvar[r.resource_id][period] for r in devices.resources
            ),
            storage_energy_mwh={
                key: row[period]
                for key, row in (plan.storage_energy_by_id_mwh or {}).items()
            },
        )
    )


ReserveKey = tuple[str | None, int]


def forecast_ac_check(
    start: int,
    bounds: Sequence[tuple[PowerInterval, PowerInterval]],
    minimum_pf: float | None,
    *,
    includes_load_hull: bool = False,
) -> ExecutionCheck:
    """Summarize minute evidence only after all original engineering checks pass."""
    factors: list[float] = []
    for p, q in bounds:
        apparent = hypot(p.low, max(abs(q.low), abs(q.high)))
        factors.append(p.low / apparent if apparent else 1.0)
    worst = min(factors)
    detail = (
        "所报功率因数下界适用于整个覆盖时段。"
        if includes_load_hull
        else f"功率因数下界最低出现在第 {start + factors.index(worst)} 分钟。"
    )
    return ExecutionCheck(
        code="FORECAST_AC",
        label="逐分钟预测范围独立 AC 校核",
        status="passed",
        actual=worst,
        limit=minimum_pf,
        reason=(
            f"第 {start} 至 {start + len(bounds) - 1} 分钟共 {len(bounds)} 分钟通过。"
            + detail
        ),
    )


class ForecastReplan(ValueError):
    """Each requested tightening belongs to the failing dispatch interval."""

    def __init__(
        self, failures: list[str], reserves: dict[ReserveKey, IntervalNetworkReserve]
    ) -> None:
        super().__init__("；".join(failures))
        self.reserves = reserves


def _axis_offsets(
    old: tuple[float, ...],
    current: tuple[float, ...],
    excesses: list[float],
    tolerance: float,
) -> tuple[float, ...]:
    offsets = list(current or (0.0,) * len(excesses))
    for i, excess in enumerate(excesses):
        if excess > 0:
            prior = old[i] if old else 0.0
            offsets[i] = max(offsets[i], prior + excess + tolerance)
    return tuple(offsets)


class ForecastReview:
    """Collect the strongest correction per limit from one full candidate replay."""

    def __init__(
        self,
        reserves: dict[ReserveKey, IntervalNetworkReserve],
        feasibility_tolerance: float,
    ) -> None:
        self.reserves = reserves
        self.feasibility_tolerance = feasibility_tolerance
        self.updates: dict[ReserveKey, IntervalNetworkReserve] = {}
        self.failures: dict[ReserveKey, str] = {}

    def reject(
        self,
        period: int,
        failure: PowerFactorEnvelopeFailure | NetworkEnvelopeFailure,
        network: RadialEnvelope | None,
        *,
        base: float,
        maximum_p: float,
        minimum_pf: float,
        model_p: float,
        model_q: float,
        loads: tuple[Sequence[PowerInterval], Sequence[PowerInterval]] | None = None,
    ) -> None:
        key = failure.region, period
        prior = self.reserves[key]
        row = self.updates.get(key, prior)
        if isinstance(failure, PowerFactorEnvelopeFailure):
            cert = None
            p, q = failure.p, failure.q
        else:
            cert = failure.certificate
            p = cert.pcc_p_mw if cert else failure.p
            q = cert.pcc_q_mvar if cert else None
        minimum_p = network.pcc_min_mw if network else 0.0
        # Offsets guide the next search only. Guard against the solver's own
        # feasibility residual (in pu or network-base MW/Mvar).
        pu_guard = 2 * self.feasibility_tolerance
        guard = pu_guard * max(1.0, base)
        branch_or_voltage = cert is not None and (
            "branch envelope" in cert.reason or "voltage envelope" in cert.reason
        )
        if p is not None and not branch_or_voltage:
            lower_margin = p.low - minimum_p
            if lower_margin < guard:
                # A PF rejection at this boundary also needs an active-power
                # guard. Q-only tightening can send the next AC point into export.
                needed = max(prior.import_low_mw - lower_margin, model_p - p.low, 0.0) + guard
                row = replace(row, import_low_mw=max(row.import_low_mw, needed))
            if p.high > maximum_p:
                needed = max(
                    prior.import_high_mw + p.high - maximum_p, p.high - model_p
                )
                row = replace(
                    row, import_high_mw=max(row.import_high_mw, needed + guard)
                )
            slope = tan(acos(minimum_pf))
            if q is not None:
                positive = q.high - slope * p.low
                negative = -q.low - slope * p.low
                pf_guard = guard * (1 + slope)
                if positive > 0 or positive == 0 and q.high > 0:
                    slack = max(prior.pf_positive_mvar, slope * model_p - model_q)
                    row = replace(
                        row,
                        pf_positive_mvar=max(
                            row.pf_positive_mvar, slack + positive + pf_guard
                        ),
                    )
                if negative > 0 or negative == 0 and q.low < 0:
                    slack = max(prior.pf_negative_mvar, slope * model_p + model_q)
                    row = replace(
                        row,
                        pf_negative_mvar=max(
                            row.pf_negative_mvar, slack + negative + pf_guard
                        ),
                    )
        if branch_or_voltage and cert and network and loads:
            # Use the failing bus loads with the same device variables. Flow
            # can reverse between the nominal and the critical minute, so
            # tightening the nominal branch magnitude can move dispatch in
            # exactly the wrong direction. Corners guide the search only.
            p_loads, q_loads = loads
            corners = tuple(
                dict.fromkeys(
                    IntervalLoadPoint(active, reactive)
                    for active in (
                        tuple(v.low for v in p_loads),
                        tuple(v.high for v in p_loads),
                    )
                    for reactive in (
                        tuple(v.low for v in q_loads),
                        tuple(v.high for v in q_loads),
                    )
                )
            )
            if any(point not in prior.load_scenarios for point in corners):
                # Add one offending box per period and replay the entire
                # horizon before expanding the network model again.
                if row.load_scenarios == prior.load_scenarios:
                    row = replace(
                        row,
                        load_scenarios=tuple(
                            dict.fromkeys((*prior.load_scenarios, *corners))
                        ),
                    )
                self.failures.setdefault(key, str(failure))
                self.updates[key] = row
                return

            row = replace(
                row,
                voltage_low_pu=_axis_offsets(
                    prior.voltage_low_pu,
                    row.voltage_low_pu,
                    [network.voltage_min_pu - x.low for x in cert.voltage_bounds],
                    pu_guard,
                ),
                voltage_high_pu=_axis_offsets(
                    prior.voltage_high_pu,
                    row.voltage_high_pu,
                    [x.high - network.voltage_max_pu for x in cert.voltage_bounds],
                    pu_guard,
                ),
                branch_mva=_axis_offsets(
                    prior.branch_mva,
                    row.branch_mva,
                    [
                        x - line.rating_mva
                        for x, line in zip(
                            cert.branch_mva_upper, network.branches, strict=True
                        )
                    ],
                    guard,
                ),
            )
        if row == prior and key not in self.updates:
            raise UncertifiedIntervalPlan(
                f"{failure}。独立交流校核未能给出可用于重算的界限。"
            ) from failure
        self.failures.setdefault(key, str(failure))
        self.updates[key] = row

    def finish(self) -> None:
        if self.failures:
            raise ForecastReplan(list(self.failures.values()), self.updates)

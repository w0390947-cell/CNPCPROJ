"""Aggregate actual line-terminal AC observations into Beijing calendar days."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from math import fsum, hypot, isclose, isfinite

from .application_exchange import SampledExchangeMonitor
from .contracts_daily_pf import (
    DailyPowerFactorAssessment,
    DailyPowerFactorLine,
    DailyPowerFactorResult,
)
from .contracts_envelope import ACPointObservation, RadialEnvelope

_BEIJING = timezone(timedelta(hours=8))
_EPS = 1e-8
_THRESHOLD = 0.9


def metered_receiving_branches(
    network: RadialEnvelope,
    branch_ids: tuple[str, ...],
    lines: tuple[DailyPowerFactorLine, ...],
) -> tuple[int, ...]:
    """Identify modeled root feeders metered at their in-region receiving end."""
    terminals = {(line.flow_branch_id, line.station_bus) for line in lines}
    return tuple(
        i for i, (key, branch) in enumerate(zip(branch_ids, network.branches, strict=True))
        if branch.parent == network.slack and (key, network.buses[branch.child]) in terminals
    )


def station_import_branches(
    network: RadialEnvelope,
    branch_ids: tuple[str, ...],
    lines: tuple[DailyPowerFactorLine, ...],
) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """Map expressly required station imports to active child and parent ends."""
    if len(branch_ids) != len(network.branches) or len(set(branch_ids)) != len(branch_ids):
        raise ValueError("station import requires unique active branch identifiers")
    if len({m.branch_id for m in lines}) != len(lines):
        raise ValueError("duplicate station meter identifier")
    children: set[int] = set()
    parents: set[int] = set()
    for meter in lines:
        if meter.flow_branch_id not in branch_ids:
            raise ValueError(f"station import meter outside active network: {meter.branch_id}")
        index = branch_ids.index(meter.flow_branch_id)
        branch = network.branches[index]
        if meter.station_bus == network.buses[branch.child]:
            children.add(index)
        elif meter.station_bus == network.buses[branch.parent]:
            parents.add(index)
        else:
            raise ValueError(f"station is not a terminal of meter {meter.branch_id}")
    if parents & children:
        raise ValueError("conflicting terminal obligations on the same active branch")
    return tuple(sorted(children)), tuple(sorted(parents))


@dataclass
class _LineDay:
    imported: float = 0.0
    exported: float = 0.0
    reactive_in: float = 0.0
    reactive_out: float = 0.0
    minimum: float | None = None
    warnings: int = 0

    def add_minute(self, samples: Sequence[tuple[float, float, float]]) -> None:
        warning = False
        for p, q, hours in samples:
            self.imported += max(p, 0) * hours
            self.exported += max(-p, 0) * hours
            self.reactive_in += max(q, 0) * hours
            self.reactive_out += max(-q, 0) * hours
            if (apparent := hypot(p, q)) > _EPS:
                pf = abs(p) / apparent
                self.minimum = pf if self.minimum is None else min(self.minimum, pf)
                warning |= pf < _THRESHOLD - _EPS
        self.warnings += warning


class DailyLineMeter:
    def __init__(
        self,
        lines: tuple[DailyPowerFactorLine, ...],
        network: RadialEnvelope,
        branch_ids: tuple[str, ...],
        start: datetime,
        requested_minutes: int,
        *,
        exchange: dict[str | None, tuple[SampledExchangeMonitor, ...]] | None = None,
    ) -> None:
        self.lines = lines
        self.start = start.astimezone(_BEIJING)
        self.axes: dict[str, tuple[str, str]] = {}
        for key, branch in zip(branch_ids, network.branches, strict=True):
            self.axes[key] = (network.buses[branch.parent], network.buses[branch.child])
        self.index = {key: i for i, key in enumerate(branch_ids)}
        # None denotes the aggregate PCC. Open terminals have no artificial zero series.
        self.exchange = dict(exchange or {})
        active = {line.branch_id for line in lines if line.flow_branch_id in self.index}
        monitors = [monitor for group in self.exchange.values() for monitor in group]
        if (
            any(key is not None and key not in active for key in self.exchange)
            or len({id(m) for m in monitors}) != len(monitors)
        ):
            raise ValueError("exchange monitors require distinct instances and active terminals")
        if any(
            line.flow_branch_id in self.axes and line.station_bus not in self.axes[line.flow_branch_id]
            for line in lines
        ):
            raise ValueError("line meter station is not a terminal of its modeled branch")
        self.days = dict.fromkeys(self._day(i) for i in range(requested_minutes))
        self.coverage: dict[date, set[int]] = {day: set() for day in self.days}
        self.totals = {
            (day, line.branch_id): _LineDay()
            for day in self.days
            for line in self.lines
        }
        self.pcc_warning_minutes = 0

    def _day(self, minute: int) -> date:
        return (self.start + timedelta(minutes=minute)).date()

    def record(
        self, minute: int, observations: Sequence[tuple[ACPointObservation, float]]
    ) -> None:
        day = self._day(minute)
        if minute in self.coverage[day]:
            raise ValueError("duplicate line-meter minute")
        if not isclose(fsum(hours for _, hours in observations), 1 / 60, abs_tol=1e-12):
            raise ValueError("line meter requires one complete minute of samples")
        collected: dict[str, list[tuple[float, float, float]]] = {}
        for line in self.lines:
            key = line.flow_branch_id
            if key not in self.index:
                continue  # The declared tie is open in the selected network.
            i = self.index[key]
            receiving = self.axes[key][1] == line.station_bus
            samples = [
                (flow.receiving_p_mw[i], flow.receiving_q_mvar[i], hours)
                if receiving
                else (-flow.sending_p_mw[i], -flow.sending_q_mvar[i], hours)
                for flow, hours in observations
            ]
            if not samples or not all(
                isfinite(x) for sample in samples for x in sample
            ):
                raise ValueError("missing line-meter observation")
            if line.parallel_meter:
                share = line.parallel_meter.power_fraction
                samples = [(share * p, share * q, hours) for p, q, hours in samples]
            collected[line.branch_id] = samples
        if self.exchange:
            if len(observations) != 60 or any(hours != 1 / 3600 for _, hours in observations):
                raise ValueError("exchange monitoring requires one-second measurements")
            updates: list[tuple[SampledExchangeMonitor, tuple[float, ...]]] = []
            for terminal, group in self.exchange.items():
                powers = (
                    tuple(flow.pcc_p_mw for flow, _ in observations)
                    if terminal is None else tuple(p for p, _, _ in collected[terminal])
                )
                for monitor in group:
                    monitor.validate(minute, powers)
                    updates.append((monitor, powers))
            for monitor, powers in updates:
                monitor.record(minute, powers)
        for key, samples in collected.items():
            self.totals[day, key].add_minute(samples)
        self.pcc_warning_minutes += any(
            abs(flow.pcc_p_mw)
            < (_THRESHOLD - _EPS) * hypot(flow.pcc_p_mw, flow.pcc_q_mvar)
            for flow, _ in observations
        )
        self.coverage[day].add(minute)

    def result(self) -> DailyPowerFactorAssessment:
        rows: list[DailyPowerFactorResult] = []
        for day in self.days:
            covered = len(self.coverage[day])
            for line in self.lines:
                energized = line.flow_branch_id in self.index
                total = self.totals[day, line.branch_id]
                reactive = total.reactive_in + total.reactive_out
                apparent = hypot(total.imported, reactive)
                pf = None
                if not energized:
                    status = "open"
                elif covered != 1440:
                    status = "incomplete"
                elif apparent <= _EPS:
                    status = "no_import" if total.exported > _EPS else "no_exchange"
                else:
                    pf = total.imported / apparent
                    status = "passed" if pf >= _THRESHOLD - 1e-12 else "violated"
                rows.append(
                    DailyPowerFactorResult(
                        day=day,
                        line=line,
                        energized=energized,
                        metered_minutes=covered if energized else 0,
                        import_mwh=total.imported,
                        export_mwh=total.exported,
                        reactive_import_mvarh=total.reactive_in,
                        reactive_export_mvarh=total.reactive_out,
                        average_power_factor=pf,
                        minimum_power_factor=total.minimum,
                        warning_minutes=total.warnings,
                        status=status,
                    )
                )
        return DailyPowerFactorAssessment(
            rows=tuple(rows), pcc_warning_minutes=self.pcc_warning_minutes
        )

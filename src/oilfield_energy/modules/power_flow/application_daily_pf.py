"""Aggregate actual line-terminal AC observations into Beijing calendar days."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from math import fsum, hypot, isclose, isfinite

from .contracts_daily_pf import (
    DailyPowerFactorAssessment,
    DailyPowerFactorLine,
    DailyPowerFactorResult,
)
from .contracts_envelope import ACPointObservation, RadialEnvelope

_BEIJING = timezone(timedelta(hours=8))
_EPS = 1e-8
_THRESHOLD = 0.9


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
    ) -> None:
        self.lines = lines
        self.start = start.astimezone(_BEIJING)
        self.axes = {}
        for key, branch in zip(branch_ids, network.branches, strict=True):
            self.axes[key] = (network.buses[branch.parent], network.buses[branch.child])
        self.index = {key: i for i, key in enumerate(branch_ids)}
        self.days = dict.fromkeys(self._day(i) for i in range(requested_minutes))
        self.coverage = {day: set() for day in self.days}
        self.totals = {
            (day, line.branch_id): _LineDay()
            for day in self.days
            for line in self.lines
        }
        self.pcc_warning_minutes = 0

    def _day(self, minute: int):
        return (self.start + timedelta(minutes=minute)).date()

    def record(
        self, minute: int, observations: Sequence[tuple[ACPointObservation, float]]
    ) -> None:
        day = self._day(minute)
        if minute in self.coverage[day]:
            raise ValueError("duplicate line-meter minute")
        if not isclose(fsum(hours for _, hours in observations), 1 / 60, abs_tol=1e-12):
            raise ValueError("line meter requires one complete minute of samples")
        collected = {}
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
        for key, samples in collected.items():
            self.totals[day, key].add_minute(samples)
        self.pcc_warning_minutes += any(
            abs(flow.pcc_p_mw)
            < (_THRESHOLD - _EPS) * hypot(flow.pcc_p_mw, flow.pcc_q_mvar)
            for flow, _ in observations
        )
        self.coverage[day].add(minute)

    def result(self) -> DailyPowerFactorAssessment:
        rows = []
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

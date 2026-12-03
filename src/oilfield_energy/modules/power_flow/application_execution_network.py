"""Judge actual AC operating points on the same sampling clock in either run mode."""

from math import hypot, isfinite

from .contracts_envelope import ACPointObservation, RadialEnvelope
from .contracts_execution_network import (
    EXECUTION_CHECKS,
    ExecutionCheckKind,
    ExecutionNetworkAssessment,
    ExecutionNetworkCheck,
    ExecutionNetworkFinding,
    ExecutionNetworkStop,
)

# Point checks retain the current local-operation numerical tolerances. The
# branch limit is compared as a ratio so that the tolerance is dimensionless.
_POWER_TOLERANCE_MW = 1e-8
_VOLTAGE_TOLERANCE_PU = 1e-8
_LOADING_TOLERANCE = 1e-8
_POWER_FACTOR_TOLERANCE = 1e-8


class ExecutionNetworkMonitor:
    def __init__(
        self,
        network: RadialEnvelope,
        branch_ids: tuple[str, ...],
        *,
        sample_seconds: int,
        power_factor_warning: float,
    ) -> None:
        self.network = network
        self.branch_ids = branch_ids
        self.sample_seconds = sample_seconds
        self.power_factor_warning = power_factor_warning
        self.complete: set[int] = set()
        self.confirmed: dict[ExecutionCheckKind, dict[int, ExecutionNetworkFinding]] = {
            kind: {} for kind in EXECUTION_CHECKS
        }
        self.missing: dict[int, ExecutionNetworkFinding] = {}
        self.unproven: dict[int, ExecutionNetworkFinding] = {}

    def finish_minute(self, minute: int) -> None:
        self.complete.add(minute)

    def record_gap(self, finding: ExecutionNetworkFinding) -> None:
        self.missing.setdefault(finding.minute, finding)

    def record_noncertification(self, finding: ExecutionNetworkFinding) -> None:
        self.unproven.setdefault(finding.minute, finding)

    def record(self, minute: int, second: float, point: ACPointObservation) -> None:
        net = self.network
        p, q = point.pcc_p_mw, point.pcc_q_mvar
        if not all(
            isfinite(x)
            for x in (p, q, *point.voltage_pu, *point.sending_mva, *point.receiving_mva)
        ):
            raise ValueError("实际交流潮流包含无效量")

        def violation(
            kind: ExecutionCheckKind, component: str, value: float, limit: float
        ):
            if minute not in self.confirmed[kind]:
                self.confirmed[kind][minute] = ExecutionNetworkFinding(
                    minute=minute,
                    sample_second=second,
                    component=component,
                    value=value,
                    limit=limit,
                )

        pcc = net.buses[net.slack]
        if p < -_POWER_TOLERANCE_MW:
            violation("reverse_flow", pcc, p, 0)
        elif net.pcc_min_mw > 0 and p < net.pcc_min_mw - _POWER_TOLERANCE_MW:
            violation("import_below_minimum", pcc, p, net.pcc_min_mw)
        if p > net.pcc_max_mw + _POWER_TOLERANCE_MW:
            violation("import_above_maximum", pcc, p, net.pcc_max_mw)
        for bus, value in zip(net.buses, point.voltage_pu, strict=True):
            if value < net.voltage_min_pu - _VOLTAGE_TOLERANCE_PU:
                violation("voltage", bus, value, net.voltage_min_pu)
            elif value > net.voltage_max_pu + _VOLTAGE_TOLERANCE_PU:
                violation("voltage", bus, value, net.voltage_max_pu)
        for label, branch, s, r in zip(
            self.branch_ids,
            net.branches,
            point.sending_mva,
            point.receiving_mva,
            strict=True,
        ):
            peak = max(s, r)
            if peak / branch.rating_mva > 1 + _LOADING_TOLERANCE:
                violation("branch_capacity", label, peak, branch.rating_mva)
        if apparent := hypot(p, q):
            factor = abs(p) / apparent
            if factor < self.power_factor_warning - _POWER_FACTOR_TOLERANCE:
                violation("power_factor", pcc, factor, self.power_factor_warning)

    def result(
        self,
        requested: int,
        completed: int,
        stop: ExecutionNetworkStop | None,
        *,
        certification_performed: bool = False,
    ) -> ExecutionNetworkAssessment:
        checks = tuple(
            ExecutionNetworkCheck(
                kind=kind,
                assessed_minutes=len(self.complete),
                violation_minutes=len(rows),
                first=rows[min(rows)] if rows else None,
            )
            for kind, rows in self.confirmed.items()
        )
        return ExecutionNetworkAssessment(
            basis="sampled_ac_points",
            requested_minutes=requested,
            completed_minutes=completed,
            sample_seconds=self.sample_seconds,
            checks=checks,
            missing_point_minutes=len(self.missing),
            first_missing_point=self.missing[min(self.missing)]
            if self.missing
            else None,
            unproven_minutes=len(self.unproven) if certification_performed else None,
            first_unproven=self.unproven[min(self.unproven)] if self.unproven else None,
            stop=stop,
        )

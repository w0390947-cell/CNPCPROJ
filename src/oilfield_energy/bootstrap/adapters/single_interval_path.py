"""Independently price the nominal dispatch trajectory and check its minute sweeps."""

from collections.abc import Callable
from fractions import Fraction
from functools import lru_cache

from oilfield_energy.modules.dispatch.api import nominal_pq_nodes
from oilfield_energy.modules.dispatch.contracts import (
    IntervalDispatchInput,
    PQPlanningWitness,
)
from oilfield_energy.modules.power_flow.api import radial_point_observation
from oilfield_energy.modules.power_flow.contracts import ACBoxCertificate, ACPointObservation
from oilfield_energy.modules.resources.contracts import TubeCommand
from oilfield_energy.workflows.cluster_execution.contracts import ExecutionCheck
from oilfield_energy.workflows.single_execution.api import linear_dispatch_network_box
from oilfield_energy.workflows.single_execution.contracts import (
    SingleForecastEnvelope,
    UnifiedDomain,
)


def assess_nominal_path(
    domain: UnifiedDomain,
    profile: IntervalDispatchInput,
    witness: PQPlanningWitness,
    certified_held_points: tuple[TubeCommand, ...],
    reject: Callable[[int, int, ACBoxCertificate, float, float], None],
) -> tuple[float, float, ExecutionCheck]:
    indices = [profile.buses.index(r.bus) for r in domain.devices.resources]
    width = profile.step_minutes
    linear_load = domain.research.forecast_interpolation == "linear"

    def nominal_load(
        series: tuple[tuple[float, ...], ...],
        period: int,
        offset: int,
    ) -> tuple[float, ...]:
        if not linear_load or offset == 0 or period + 1 == len(series):
            return series[period]
        weight = offset / width
        return tuple(
            (1 - weight) * a + weight * b
            for a, b in zip(series[period], series[period + 1], strict=True)
        )

    @lru_cache(maxsize=256)
    def point_flow(
        p_load: tuple[float, ...],
        q_load: tuple[float, ...],
        node: TubeCommand,
    ) -> ACPointObservation:
        p, q = list(p_load), list(q_load)
        for i, bus in enumerate(indices):
            p[bus] -= node.p_mw[i]
            q[bus] -= node.q_mvar[i]
        return radial_point_observation(domain.network, tuple(p), tuple(q))

    @lru_cache(maxsize=512)
    def sweep(
        first: TubeCommand,
        last: TubeCommand,
        forecast: SingleForecastEnvelope,
        begin: Fraction = Fraction(0),
        end: Fraction = Fraction(1),
        depth: int = 0,
    ) -> tuple[ACBoxCertificate, float] | None:
        cert = linear_dispatch_network_box(domain, first, last, forecast, begin, end)
        if cert.certified or depth == 5 or first == last:
            return None if cert.certified else (cert, float((begin + end) / 2))
        if depth == 0:
            for at in (begin, end):
                point = linear_dispatch_network_box(domain, first, last, forecast, at, at)
                if not point.certified:
                    return point, float(at)
        middle = (begin + end) / 2
        return sweep(first, last, forecast, begin, middle, depth + 1) or sweep(
            first, last, forecast, middle, end, depth + 1
        )

    cost = 0.0
    purchased = 0.0
    certified = 0
    first_failure = ""
    for t, nodes in enumerate(nominal_pq_nodes(witness)):
        end_node = witness.endpoints[t]
        period = witness.inputs.start_step // width + t
        start = witness.inputs.start_step + witness.inputs.clock.boundary(t)
        for offset in range(witness.inputs.clock.duration(t)):
            minute = start + offset
            source_offset = minute % width
            first = nodes[offset] if offset < len(nodes) else end_node
            last = nodes[offset + 1] if offset + 1 < len(nodes) else end_node
            a, b = (
                point_flow(
                    nominal_load(profile.p_load_mw, period, pos),
                    nominal_load(profile.q_load_mvar, period, pos),
                    node,
                )
                for pos, node in ((source_offset, first), (source_offset + 1, last))
            )
            cost += profile.purchase_price[period] * (a.pcc_p_mw + b.pcc_p_mw) / 120
            purchased += (max(0.0, a.pcc_p_mw) + max(0.0, b.pcc_p_mw)) / 120
            # The held endpoint already passed this exact minute's independent forecast check.
            failure = (
                None
                if first == last == certified_held_points[t]
                else sweep(first, last, domain.forecasts[minute])
            )
            if failure is None:
                certified += 1
            else:
                cert, fraction = failure
                reject(
                    t,
                    offset,
                    cert,
                    a.pcc_p_mw + fraction * (b.pcc_p_mw - a.pcc_p_mw),
                    a.pcc_q_mvar + fraction * (b.pcc_q_mvar - a.pcc_q_mvar),
                )
                if not first_failure:
                    first_failure = (
                        f"第 {minute}～{minute + 1} 分钟的名义过渡未获交流认证：{cert.reason}"
                    )
    return (
        cost,
        purchased,
        ExecutionCheck(
            code="NOMINAL_PATH_AC",
            label="参考计划名义过渡轨迹 AC 校核",
            status="unknown" if first_failure else "passed",
            actual=certified,
            limit=witness.inputs.clock.boundary(len(witness.endpoints)),
            unit="min",
            reason=first_failure or "逐分钟复核名义设备过渡及保持轨迹，覆盖声明的母线负荷范围。",
        ),
    )

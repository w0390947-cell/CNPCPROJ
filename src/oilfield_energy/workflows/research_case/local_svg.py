"""Standalone SVG voltage-side measurement and steady-state PF control."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from math import acos, hypot, tan

from oilfield_energy.modules.power_flow.contracts import (
    ACPointObservation,
    RadialEnvelope,
)
from oilfield_energy.modules.resources.contracts import MultiDeviceModel

from .contracts_fleet import ProfileSvg, SvgPowerFactorControl
from .contracts_operating import SvgPowerFactorEvidence

_POWER_EPS = 1e-5
_Q_EPS = 1e-4
_PF_EPS = 1e-5


def power_factor(p: float, q: float) -> float:
    apparent = hypot(p, q)
    return abs(p) / apparent if apparent else 1.0


@dataclass(frozen=True)
class _MeteredSvg:
    resource: int
    bus: int
    low: float
    high: float
    control: SvgPowerFactorControl
    branch: int | None
    receiving: bool

    def read(self, flow: ACPointObservation) -> tuple[float, float] | None:
        if self.branch is None:
            return None
        if self.receiving:
            return flow.receiving_p_mw[self.branch], flow.receiving_q_mvar[self.branch]
        return flow.sending_p_mw[self.branch], flow.sending_q_mvar[self.branch]

    def evidence(self, flow: ACPointObservation, q: float) -> SvgPowerFactorEvidence:
        reading = self.read(flow)
        factor = power_factor(*reading) if reading is not None else None
        if reading is None:
            status = "unmeasured"
        elif hypot(*reading) < _POWER_EPS:
            status = "no_load"
        elif factor is not None and factor >= self.control.target - _PF_EPS:
            status = "met"
        elif min(abs(q - self.low), abs(q - self.high)) <= _Q_EPS:
            status = "limited"
        else:
            status = "not_met"
        return SvgPowerFactorEvidence(
            target=self.control.target,
            meter=self.control.branch_id,
            meter_source=self.control.meter_source,
            meter_p_mw=reading[0] if reading is not None else None,
            meter_q_mvar=reading[1] if reading is not None else None,
            power_factor=factor,
            output_mvar=q,
            status=status,
        )


class LocalSvgController:
    """Solve the local points against actual signed AC terminal P/Q, within Q limits."""

    def __init__(
        self,
        network: RadialEnvelope,
        model: MultiDeviceModel,
        svgs: tuple[ProfileSvg, ...],
        branch_ids: tuple[str, ...],
    ) -> None:
        indexes = {key: index for index, key in enumerate(branch_ids)}
        equipment = {row.id: row.power_factor_control for row in svgs}
        self.meters: list[_MeteredSvg] = []
        for i, device in enumerate(model.resources):
            control = equipment.get(device.resource_id)
            if device.kind != "svg" or control is None:
                continue
            branch = indexes.get(control.branch_id) if control.branch_id is not None else None
            receiving = (
                branch is not None
                and network.buses[network.branches[branch].child] == control.bus_id
            )
            self.meters.append(
                _MeteredSvg(
                    i,
                    network.buses.index(device.bus),
                    device.q.low,
                    device.q.high,
                    control,
                    branch,
                    receiving,
                )
            )
        self.resource_ids = tuple(r.resource_id for r in model.resources)

    def adjust(
        self,
        observe: Callable[[tuple[float, ...], tuple[float, ...]], ACPointObservation],
        p: tuple[float, ...],
        q: tuple[float, ...],
        outputs: tuple[float, ...],
    ) -> tuple[ACPointObservation, tuple[float, ...], dict[str, SvgPowerFactorEvidence]]:
        flow = observe(p, q)
        net_q = list(q)
        actual = list(outputs)

        # Two passes account for interactions between stations without prescribing
        # an unbounded iteration or inventing a perfect low-side response.
        for _ in range(2):
            changed = False
            for meter in self.meters:
                reading = meter.read(flow)
                if reading is None or power_factor(*reading) >= meter.control.target - _PF_EPS:
                    continue
                old = actual[meter.resource]
                best, replacement = _adjust_one(meter, reading, observe, p, net_q, old, flow)
                if best != old:
                    net_q[meter.bus] += old - best
                    actual[meter.resource] = best
                    flow = replacement
                    changed = True
            if not changed:
                break
        return (
            flow,
            tuple(actual),
            {
                self.resource_ids[meter.resource]: meter.evidence(flow, actual[meter.resource])
                for meter in self.meters
            },
        )


def _adjust_one(
    meter: _MeteredSvg,
    reading: tuple[float, float],
    observe: Callable[[tuple[float, ...], tuple[float, ...]], ACPointObservation],
    p: tuple[float, ...],
    net_q: Sequence[float],
    initial: float,
    flow: ACPointObservation,
) -> tuple[float, ACPointObservation]:
    direction = 1 if reading[1] >= 0 else -1
    slope = tan(acos(meter.control.target))

    def excess(reading: tuple[float, float]) -> float:
        p_mw, q_mvar = reading
        return max(0.0, abs(q_mvar) - abs(p_mw) * slope)

    initial_error = excess(reading)
    best = (initial_error, 0.0, initial, flow)
    proposed = list(net_q)

    def evaluate(value: float) -> float | None:
        nonlocal best
        proposed[meter.bus] = net_q[meter.bus] + initial - value
        try:
            point = observe(p, tuple(proposed))
        except (ValueError, ArithmeticError):
            return None
        result = meter.read(point)
        assert result is not None
        error = excess(result)
        if error < initial_error - _Q_EPS or error <= 1e-9:
            score = (error, abs(value - initial))
            if score < best[:2]:
                best = (*score, value, point)
        return direction * result[1] - abs(result[0]) * slope

    for endpoint in (meter.low, meter.high):
        endpoint_error = evaluate(endpoint)
        if endpoint_error is None or endpoint_error > 0:
            continue
        start, stop = initial, endpoint
        for attempt in range(28):
            value = (
                initial + (endpoint - initial) * initial_error / (initial_error - endpoint_error)
                if attempt == 0
                else (start + stop) / 2
            )
            residual = evaluate(value)
            if residual is None or abs(residual) <= 1e-9 or abs(start - stop) <= 1e-8:
                break
            if residual > 0:
                start = value
            else:
                stop = value
    return best[2], best[3]

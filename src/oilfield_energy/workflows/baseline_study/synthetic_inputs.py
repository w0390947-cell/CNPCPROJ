# pyright: strict
"""Paper §12 nominal-centred actuals; never supplied to the economic planner."""

from math import isfinite
from random import Random

from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterForecast,
    ClusterSafetyDomain,
)


def nominal_disturbances(
    domain: ClusterSafetyDomain,
    nominal_availability: tuple[tuple[tuple[float, ...], ...], ...],
    *,
    seed: int,
    family: int,
) -> tuple[tuple[ClusterForecast, ...], ...]:
    """Bounded AR(1), distinct P/Q/wind/PV streams, .6 common + .4 regional.

    Nominal, firm lower bounds and physical caps have different roles. Clipping
    happens only at physical zero/nameplate, never by shifting the forecast mean
    to the midpoint of a clipped interval. Nighttime PV stays exactly zero.
    """
    if seed < 0 or family < 0 or not nominal_availability:
        raise ValueError("invalid synthetic random stream")
    n = len(domain.regions)
    common = [Random(f"paper-ar1-v1:{seed}:{family}:common:{c}") for c in range(4)]
    local = [
        [Random(f"paper-ar1-v1:{seed}:{family}:{r.region}:{c}") for c in range(4)]
        for r in domain.regions
    ]
    zc = [0.0] * 4
    zr = [[0.0] * 4 for _ in range(n)]
    output: list[tuple[ClusterForecast, ...]] = []
    for minute, nominal in enumerate(nominal_availability):
        if len(nominal) != n or any(minute >= len(r.forecasts) for r in domain.regions):
            raise ValueError("nominal series lacks declared forecast coverage")
        if minute:
            zc = [
                0.8 * z + 0.2 * rng.uniform(-1, 1)
                for z, rng in zip(zc, common, strict=True)
            ]
            zr = [
                [
                    0.8 * z + 0.2 * rng.uniform(-1, 1)
                    for z, rng in zip(old, streams, strict=True)
                ]
                for old, streams in zip(zr, local, strict=True)
            ]
        row: list[ClusterForecast] = []
        for i, r in enumerate(domain.regions):
            f = r.forecasts[minute]
            if len(nominal[i]) != len(r.devices.resources):
                raise ValueError("nominal resource axis differs")
            z = [0.6 * a + 0.4 * b for a, b in zip(zc, zr[i], strict=True)]
            loads = [
                tuple(
                    PowerInterval(low=v, high=v)
                    for v in (
                        (x.low + x.high) / 2 + z[channel] * (x.high - x.low) / 2
                        for x in axis
                    )
                )
                for channel, axis in enumerate((f.load_p_mw, f.load_q_mvar))
            ]
            available: list[float] = []
            for j, resource in enumerate(r.devices.resources):
                mean = nominal[i][j]
                if not isfinite(mean) or mean < 0:
                    raise ValueError("invalid nominal availability")
                if resource.kind not in ("wind", "pv"):
                    available.append(f.available_mw[j])
                    continue
                if mean > resource.p.high:
                    raise ValueError("nominal exceeds nameplate")
                error = (
                    domain.policy.wind_nameplate_error
                    if resource.kind == "wind"
                    else domain.policy.pv_nameplate_error
                )
                expected_lower = max(0.0, mean - error * resource.p.high)
                if abs(expected_lower - f.available_mw[j]) > 1e-10:
                    raise ValueError("nominal and declared firm lower bound differ")
                actual = max(
                    0.0,
                    min(
                        resource.p.high,
                        mean
                        + error
                        * resource.p.high
                        * z[2 if resource.kind == "wind" else 3],
                    ),
                )
                if resource.kind == "pv" and mean == 0:
                    actual = 0.0
                available.append(actual)
            row.append(
                ClusterForecast(
                    load_p_mw=loads[0],
                    load_q_mvar=loads[1],
                    available_mw=tuple(available),
                )
            )
        output.append(tuple(row))
    return tuple(output)

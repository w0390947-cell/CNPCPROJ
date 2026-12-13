# pyright: strict
"""Frozen seed schedules and bounded minute-held trajectories, never future feedback."""

from math import pi, sin
from random import Random

from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterForecast,
    ClusterSafetyDomain,
)


def daily_shapes(hour: float, region_index: int) -> tuple[float, float, float, float]:
    """Load multiplier, PV/wind nameplate fractions, synthetic CNY/MWh."""
    h = hour % 24
    phase = (0, 2, 4)[region_index % 3]
    load = 0.9 + 0.1 * sin(2 * pi * (h - 7) / 24)
    pv = 0.8 * max(0.0, sin(pi * (h - 6) / 12)) if 6 <= h <= 18 else 0.0
    wind = max(0.1, min(0.7, 0.35 + 0.1 * sin(2 * pi * (h + phase) / 24)))
    price = 200.0 if h < 7 else 280.0 if h < 17 else 400.0 if h < 21 else 280.0
    return load, pv, wind, price


def held_disturbances(
    domain: ClusterSafetyDomain,
    minutes: int,
    *,
    seed: int,
    family: int,
    availability_upper: tuple[tuple[tuple[float, ...], ...], ...] | None = None,
) -> tuple[tuple[ClusterForecast, ...], ...]:
    """AR(1), .6 common + .4 regional; fixed absolute envelopes, seed-separated families.

    Uses only declared bounds. Renewable actual availability interpolates from
    its guaranteed lower bound toward its cap; it never falls below that bound.
    This helper does not reinterpret firm lower bounds as forecast means.
    """
    if minutes < 1 or seed < 0 or family < 0:
        raise ValueError("invalid trajectory specification")
    if availability_upper is not None and (
        len(availability_upper) != minutes
        or any(
            len(row) != len(domain.regions)
            or any(
                len(cap) != len(r.devices.resources)
                for cap, r in zip(row, domain.regions, strict=True)
            )
            for row in availability_upper
        )
    ):
        raise ValueError("availability upper axes differ")
    common = [Random(f"{seed}:{family}:common:{channel}") for channel in range(3)]
    regional = [
        [Random(f"{seed}:{family}:{i}:{channel}") for channel in range(3)]
        for i in range(len(domain.regions))
    ]
    zc = [0.0] * 3
    zr = [[0.0] * 3 for _ in domain.regions]
    rows: list[tuple[ClusterForecast, ...]] = []
    for minute in range(minutes):
        if minute:
            zc = [
                0.8 * z + 0.2 * r.uniform(-1, 1)
                for z, r in zip(zc, common, strict=True)
            ]
            zr = [
                [
                    0.8 * z + 0.2 * r.uniform(-1, 1)
                    for z, r in zip(old, streams, strict=True)
                ]
                for old, streams in zip(zr, regional, strict=True)
            ]
        regions: list[ClusterForecast] = []
        for i, r in enumerate(domain.regions):
            f = r.forecasts[min(minute, len(r.forecasts) - 1)]
            z = [0.6 * a + 0.4 * b for a, b in zip(zc, zr[i], strict=True)]
            values: dict[str, object] = {}
            for channel, key in enumerate(("load_p_mw", "load_q_mvar")):
                points = tuple(
                    (x.low + x.high) / 2 + z[channel] * (x.high - x.low) / 2
                    for x in getattr(f, key)
                )
                values[key] = tuple(PowerInterval(low=x, high=x) for x in points)
            values["available_mw"] = tuple(
                low
                + (
                    (
                        availability_upper[minute][i][j]
                        if availability_upper is not None
                        else resource.p.high
                    )
                    - low
                )
                * (z[2] + 1)
                / 2
                if resource.kind in ("wind", "pv")
                else low
                for j, (low, resource) in enumerate(
                    zip(f.available_mw, r.devices.resources, strict=True)
                )
            )
            if availability_upper is not None and any(
                not low <= cap <= resource.p.high
                for low, cap, resource in zip(
                    f.available_mw,
                    availability_upper[minute][i],
                    r.devices.resources,
                    strict=True,
                )
                if resource.kind in ("wind", "pv")
            ):
                raise ValueError("renewable upper bound outside firm/nameplate domain")
            regions.append(f.model_copy(update=values))
        rows.append(tuple(regions))
    return tuple(rows)


def recovery_scan() -> tuple[tuple[int, float, int], ...]:
    """25 cells x 30 paired seeds; two network conditions produce 1500 inputs."""
    return tuple(
        (deadline, scale, seed)
        for deadline in (5, 10, 15, 20, 30)
        for scale in (0.5, 0.75, 1.0, 1.25, 1.5)
        for seed in range(10001, 10031)
    )

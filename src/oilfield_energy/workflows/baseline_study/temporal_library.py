# pyright: strict
"""Explicit sparse multi-channel, two-block family; no continuous coverage claim."""

from itertools import product
from typing import Literal

from oilfield_energy.modules.resources.contracts import TubeCommand
from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyDomain

from .contracts import Commands
from .contracts_experiment import TemporalPrefixFamily


def temporal_prefixes(
    domain: ClusterSafetyDomain,
    spec: TemporalPrefixFamily,
    *,
    storage_strategy: Literal["cartesian", "axis-star"] = "cartesian",
) -> tuple[tuple[Commands, ...], ...]:
    anchor = tuple(
        TubeCommand(p_mw=r.initial.p_mw, q_mvar=r.initial.q_mvar)
        for r in domain.regions
    )
    directions: list[Commands] = [anchor]
    slots = tuple(
        (ri, i)
        for ri, r in enumerate(domain.regions)
        for i, x in enumerate(r.devices.resources)
        if x.kind == "storage"
    )
    upper_count = (
        (
            len(spec.storage_fractions) ** len(slots)
            if storage_strategy == "cartesian"
            else len(spec.storage_fractions) * (len(slots) + 1)
        )
        + 1
        + sum(
            len(spec.reactive_fractions)
            + (len(spec.renewable_fractions) if x.kind in ("pv", "wind") else 0)
            for r in domain.regions
            for x in r.devices.resources
        )
    )
    if 1 + 3 * upper_count * len(spec.block_minutes) > spec.max_prefixes:
        raise ValueError("temporal family exceeds declared cap; no silent truncation")
    if storage_strategy not in {"cartesian", "axis-star"}:
        raise ValueError("unsupported joint storage prefix strategy")
    levels_iter = (
        product(spec.storage_fractions, repeat=len(slots))
        if storage_strategy == "cartesian"
        else iter(
            tuple((level,) * len(slots) for level in spec.storage_fractions)
            + tuple(
                tuple(level if i == slot else 0.0 for i in range(len(slots)))
                for slot in range(len(slots))
                for level in spec.storage_fractions
            )
        )
    )
    for levels in levels_iter:
        p = [list(u.p_mw) for u in anchor]
        for (ri, i), level in zip(slots, levels, strict=True):
            x = domain.regions[ri].devices.resources[i]
            p[ri][i] = level * (x.p.high if level >= 0 else -x.p.low)
        directions.append(
            tuple(
                TubeCommand(p_mw=tuple(v), q_mvar=u.q_mvar)
                for v, u in zip(p, anchor, strict=True)
            )
        )
    for ri, region in enumerate(domain.regions):
        for i, x in enumerate(region.devices.resources):
            for axis, levels in (
                ("q_mvar", spec.reactive_fractions),
                ("p_mw", spec.renewable_fractions if x.kind in ("wind", "pv") else ()),
            ):
                for level in levels:
                    values = list(getattr(anchor[ri], axis))
                    values[i] = (
                        level * min(f.available_mw[i] for f in region.forecasts)
                        if axis == "p_mw"
                        else level * (x.q.high if level >= 0 else -x.q.low)
                    )
                    command = list(anchor)
                    command[ri] = command[ri].model_copy(update={axis: tuple(values)})
                    directions.append(tuple(command))
    prefixes: list[tuple[Commands, ...]] = [()]
    for command in dict.fromkeys(directions):
        for length in spec.block_minutes:
            prefixes.extend(
                (
                    (command,) * length,
                    (command,) * length + (anchor,) * length,
                    (anchor,) * length + (command,) * length,
                )
            )
    return tuple(dict.fromkeys(prefixes))

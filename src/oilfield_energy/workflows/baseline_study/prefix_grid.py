# pyright: strict
"""Predeclared nested storage command grids; no scenario-dependent screening."""

import json
from hashlib import sha256
from itertools import product

from oilfield_energy.modules.resources.contracts import TubeCommand
from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyDomain

from .contracts import Commands, PrefixGridManifest, StoragePrefixGrid


def prefixes_digest(prefixes: tuple[tuple[Commands, ...], ...]) -> str:
    data = [
        [[u.model_dump(mode="json") for u in command] for command in prefix]
        for prefix in prefixes
    ]
    return sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def storage_prefix_grid(
    domain: ClusterSafetyDomain, anchor: Commands | None, grid: StoragePrefixGrid
) -> tuple[tuple[tuple[Commands, ...], ...], PrefixGridManifest]:
    """Cartesian storage levels, held for declared durations, plus empty prefix.

    Other channels equal the supplied anchor (initial observed P/Q when None). Device/network
    constraints are checked downstream; invalid prefixes are never pre-screened.
    """
    if anchor is None:
        anchor = tuple(
            TubeCommand(p_mw=r.initial.p_mw, q_mvar=r.initial.q_mvar)
            for r in domain.regions
        )
    if len(anchor) != len(domain.regions) or any(
        len(u.p_mw) != len(r.devices.resources)
        or len(u.q_mvar) != len(r.devices.resources)
        for r, u in zip(domain.regions, anchor, strict=True)
    ):
        raise ValueError("anchor axes differ from physical domain")
    axes = tuple(
        (ri, i, r.region, x.resource_id)
        for ri, r in enumerate(domain.regions)
        for i, x in enumerate(r.devices.resources)
        if x.kind == "storage"
    )
    if not axes:
        raise ValueError("storage prefix grid requires at least one storage resource")
    count = 1 + len(grid.fractions) ** len(axes) * len(grid.durations_minutes)
    if count > grid.max_prefixes:
        raise ValueError(
            f"requested {count} prefixes exceed declared cap {grid.max_prefixes}; no truncation"
        )
    prefixes: list[tuple[Commands, ...]] = [()]
    for levels in product(grid.fractions, repeat=len(axes)):
        powers = [list(u.p_mw) for u in anchor]
        for (ri, i, _, _), level in zip(axes, levels, strict=True):
            resource = domain.regions[ri].devices.resources[i]
            if resource.p.low > 0 or resource.p.high < 0:
                raise ValueError("storage range must contain zero")
            powers[ri][i] = (
                level * resource.p.high if level >= 0 else (-level) * resource.p.low
            )
        command = tuple(
            TubeCommand(p_mw=tuple(p), q_mvar=u.q_mvar)
            for p, u in zip(powers, anchor, strict=True)
        )
        prefixes.extend((command,) * duration for duration in grid.durations_minutes)
    unique = tuple(dict.fromkeys(prefixes))
    return unique, PrefixGridManifest(
        grid=grid,
        domain_id=domain.context_id,
        anchor=anchor,
        storage_axes=tuple((region, resource) for _, _, region, resource in axes),
        requested_count=count,
        distinct_count=len(unique),
        prefixes_sha256=prefixes_digest(unique),
    )

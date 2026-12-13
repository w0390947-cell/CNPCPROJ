"""Validate forecast availability and apply resource active-power nameplates."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import ArrayLike, NDArray


def renewable_active_power_limits(
    available_mw: Mapping[str, ArrayLike],
    rated_capacity_mw: Mapping[str, float],
    time_steps: int,
    *,
    label: str,
) -> dict[str, NDArray[np.float64]]:
    """Return schedulable MW by bus without modifying the supplied forecast."""
    # Import only when forecasting runs. Device contracts and control use the same API.
    import numpy as np

    limits: dict[str, NDArray[np.float64]] = {}
    for bus, available in available_mw.items():
        if bus not in rated_capacity_mw:
            raise ValueError(f"{label}:{bus} requires rated active capacity in MW")
        rated = float(rated_capacity_mw[bus])
        if not np.isfinite(rated) or rated < 0.0:
            raise ValueError(f"{label}:{bus} rated MW capacity must be finite and nonnegative")
        profile = np.asarray(available, dtype=np.float64)
        if profile.shape != (time_steps,):
            raise ValueError(f"{label}:{bus} availability must contain {time_steps} time steps")
        if not np.all(np.isfinite(profile)) or np.any(profile < 0.0):
            raise ValueError(f"{label}:{bus} availability must be finite and nonnegative")
        limits[bus] = np.minimum(profile, rated)
    return limits

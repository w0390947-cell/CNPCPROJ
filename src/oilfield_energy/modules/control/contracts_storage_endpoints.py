"""Storage command tracking evidence on the declared control clock."""

from dataclasses import dataclass


@dataclass(frozen=True)
class StorageEndpointFailure:
    minute: int
    reason: str


@dataclass(frozen=True)
class StorageEndpointTracking:
    recovery_minutes: int
    maximum_prefix_error_mw: float
    terminal_mwh: dict[str, float]
    commands_mw: dict[str, tuple[float, ...]] | None
    failure: StorageEndpointFailure | None

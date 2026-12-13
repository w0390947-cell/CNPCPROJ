"""Compatibility exports for control contracts."""

from .modules.control.contracts import (
    ArbitratedStationCap,
    CapIntentAction,
    HardProtectionStatus,
    PccSafetyConstraint,
    SafetyAllocationResult,
    SignalValidity,
    StationActuationFeedback,
    StationCapIntent,
)

__all__ = [
    "ArbitratedStationCap",
    "CapIntentAction",
    "HardProtectionStatus",
    "PccSafetyConstraint",
    "SafetyAllocationResult",
    "SignalValidity",
    "StationActuationFeedback",
    "StationCapIntent",
]

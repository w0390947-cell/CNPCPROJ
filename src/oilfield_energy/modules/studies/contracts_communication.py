"""Settings and counters for the deterministic research transport."""

from dataclasses import dataclass


@dataclass(frozen=True)
class CommunicationConfig:
    stale_limit_iterations: int = 4


@dataclass
class CommunicationMetrics:
    sent: int = 0
    delivered: int = 0
    stale_uses: int = 0
    fallback_uses: int = 0
    rejected_stale_messages: int = 0

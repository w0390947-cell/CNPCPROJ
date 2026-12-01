"""Elapsed minutes on the economic grid when a solve starts inside its first period."""

from dataclasses import dataclass


@dataclass(frozen=True)
class IntervalClock:
    width: int
    elapsed_first: int = 0

    def __post_init__(self) -> None:
        if not 0 <= self.elapsed_first < self.width:
            raise ValueError("invalid economic interval offset")

    def boundary(self, period: int) -> int:
        return max(0, period * self.width - self.elapsed_first)

    def duration(self, period: int) -> int:
        return self.width if period else self.width - self.elapsed_first

    def locate(self, minute: int) -> tuple[int, int]:
        period, offset = divmod(self.elapsed_first + minute, self.width)
        return period, offset if period else minute

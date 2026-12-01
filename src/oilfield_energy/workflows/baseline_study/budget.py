# pyright: strict
"""One monotonic budget for library construction, verification and selection."""

from time import perf_counter
from collections.abc import Callable


class Budget:
    def __init__(
        self, seconds: float, clock: Callable[[], float] = perf_counter
    ) -> None:
        if seconds <= 0:
            raise ValueError("budget must be positive")
        self.clock = clock
        self.start = clock()
        self.seconds = seconds

    @property
    def elapsed(self) -> float:
        return self.clock() - self.start

    @property
    def remaining(self) -> float:
        return max(0.0, self.seconds - self.elapsed)

    def check(self) -> None:
        if not self.remaining:
            raise TimeoutError("end-to-end decision budget exhausted")

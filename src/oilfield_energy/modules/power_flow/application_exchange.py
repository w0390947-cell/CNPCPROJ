"""Signed terminal exchange and rolling changes on the native one-second clock."""

from collections import deque
from math import isfinite

from .contracts_exchange import ExchangeBounds, ExchangeSummary


class SampledExchangeMonitor:
    """Positive MW means import. Changes are differences of samples, not derivatives."""

    def __init__(self, start_minute: int, minutes: int, window_seconds: int, limits: ExchangeBounds | None = None):
        if any(type(x) is not int for x in (start_minute, minutes, window_seconds)) or (
            start_minute < 0 or minutes <= 0 or not 1 <= window_seconds < minutes * 60
        ):
            raise ValueError("exchange monitoring requires a nonempty, aligned sample window")
        if limits is not None and limits.window_seconds != window_seconds:
            raise ValueError("exchange rate window differs from the dispatch agreement")
        self.start = start_minute * 60
        self.expected = minutes * 60
        self.window = window_seconds
        self.limits = limits
        self.history: deque[float] = deque(maxlen=window_seconds)
        self.count = 0
        self.minimum = self.maximum = 0.0
        self.rise = self.fall = 0.0
        self.first_violation: int | None = None
        self.rise_second: int | None = None
        self.fall_second: int | None = None
        self.violations = 0

    def validate(self, minute: int, powers: tuple[float, ...]) -> None:
        if (
            type(minute) is not int or minute * 60 != self.start + self.count
            or self.count + 60 > self.expected or len(powers) != 60 or not all(map(isfinite, powers))
        ):
            raise ValueError("exchange samples must cover contiguous complete native minutes")

    def record(self, minute: int, powers: tuple[float, ...]) -> None:
        self.validate(minute, powers)
        limits = self.limits
        for p in powers:
            second = self.start + self.count
            self.minimum = min(self.minimum, p) if self.count else p
            self.maximum = max(self.maximum, p) if self.count else p
            failed = limits is not None and not limits.minimum_import_mw <= p <= limits.maximum_import_mw
            if len(self.history) == self.window:
                change = (p - self.history[0]) * 60 / self.window
                if change > self.rise:
                    self.rise, self.rise_second = change, second
                if -change > self.fall:
                    self.fall, self.fall_second = -change, second
                if limits is not None and not -limits.fall_mw_per_min <= change <= limits.rise_mw_per_min:
                    failed = True
            if failed:
                self.violations += 1
                if self.first_violation is None:
                    self.first_violation = second
            self.history.append(p)
            self.count += 1

    def result(self) -> ExchangeSummary:
        return ExchangeSummary(
            start_second=self.start, samples=self.count, expected_samples=self.expected,
            window_seconds=self.window, pairs=max(0, self.count - self.window), limits=self.limits,
            minimum_import_mw=self.minimum if self.count else None,
            maximum_import_mw=self.maximum if self.count else None,
            rise_mw_per_min=self.rise if self.count > self.window else None,
            fall_mw_per_min=self.fall if self.count > self.window else None,
            rise_end_second=self.rise_second, fall_end_second=self.fall_second,
            first_violation_second=self.first_violation, violating_samples=self.violations,
            status=("violated" if self.violations else "incomplete" if self.count != self.expected
                    else "unrated" if self.limits is None else "passed"),
        )

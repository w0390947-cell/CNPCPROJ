"""Declared ARIMA(1,0,0) conditional scenarios for the scalar SAFCF adaptation.

The article does not specify an ARIMA order. This fixed-order conditional least
squares model is an explicit experiment choice, not a recovered author setting.
"""

from math import isfinite, sqrt
from random import Random

from oilfield_energy.modules.dispatch.contracts import SAFCFPriceForecastSettings


class AutoregressivePrices:
    def __init__(self, settings: SAFCFPriceForecastSettings):
        self.settings = settings

    def __call__(
        self, observed: tuple[float, ...], horizon: int, count: int, seed: int
    ) -> tuple[tuple[float, ...], ...]:
        if (
            len(observed) < 3
            or any(not isfinite(x) or x < 0 for x in observed)
            or horizon < 0
            or count < 1
        ):
            raise ValueError(
                "finite nonnegative observed price history and forecast dimensions required"
            )
        history = observed[-self.settings.history_steps :]
        xs, ys = history[:-1], history[1:]
        xbar, ybar = sum(xs) / len(xs), sum(ys) / len(ys)
        variance = sum((x - xbar) ** 2 for x in xs)
        phi = (
            sum((x - xbar) * (y - ybar) for x, y in zip(xs, ys, strict=True)) / variance
            if variance
            else 0.0
        )
        phi = max(-self.settings.maximum_abs_ar, min(self.settings.maximum_abs_ar, phi))
        intercept = ybar - phi * xbar
        sigma = sqrt(
            sum((y - intercept - phi * x) ** 2 for x, y in zip(xs, ys, strict=True))
            / len(xs)
        )
        scenarios: list[tuple[float, ...]] = []
        for i in range(count):
            random = Random(f"safcf-arima100-v1:{seed}:{i}")
            current = observed[-1]
            values: list[float] = []
            for _ in range(horizon):
                current = max(0.0, intercept + phi * current + random.gauss(0, sigma))
                values.append(current)
            scenarios.append(tuple(values))
        return tuple(scenarios)

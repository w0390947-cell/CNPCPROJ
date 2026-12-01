# pyright: strict
"""Experiment-owned absolute-clock events, not controller mutable state."""

from .contracts import Frame, StudyInput
from .contracts_experiment import ForecastRelease


def released_forecast(study: StudyInput, minute: int) -> ForecastRelease | None:
    return next(
        (r for r in reversed(study.forecast_releases) if r.minute <= minute), None
    )


def with_released_forecast(study: StudyInput, frame: Frame) -> Frame:
    return frame.model_copy(
        update={"forecast_release": released_forecast(study, frame.minute)}
    )

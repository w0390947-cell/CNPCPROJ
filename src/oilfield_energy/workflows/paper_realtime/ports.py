# pyright: strict
"""Clock and owned worker ports; wall time and process management are injected."""

from typing import Protocol

from oilfield_energy.workflows.baseline_study.contracts import Decision

from .contracts import DecisionJob


class Clock(Protocol):
    def now(self) -> float: ...
    def wait(self, seconds: float) -> None: ...


class DecisionWorker(Protocol):
    def start(self, job: DecisionJob) -> None: ...
    def poll(self) -> Decision | None: ...
    def finish(self) -> None: ...
    def stop(self) -> None: ...

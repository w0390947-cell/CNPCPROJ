"""Window and region metadata shared by the interval planner and its AC replay."""

from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass

from oilfield_energy.kernel.observability import ExecutionObserver


@dataclass(frozen=True)
class IntervalTrace:
    observer: ExecutionObserver | None = None
    minute: int | None = None
    region: str | None = None

    def span(self, node: str) -> AbstractContextManager[None]:
        if self.observer is None:
            return nullcontext()
        return self.observer.span(node, minute=self.minute, region=self.region)

    def handoff(self, source: str, target: str, data: str) -> None:
        if self.observer is not None:
            self.observer.handoff(source, target, data, minute=self.minute, region=self.region)

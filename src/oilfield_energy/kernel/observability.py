"""Optional observation port for the numerical and orchestration boundaries."""

from typing import ContextManager, Protocol


class ExecutionObserver(Protocol):
    def span(
        self, node: str, *, minute: int | None = None, region: str | None = None
    ) -> ContextManager[None]: ...

    def handoff(
        self,
        source: str,
        target: str,
        data: str,
        *,
        minute: int | None = None,
        region: str | None = None,
    ) -> None: ...

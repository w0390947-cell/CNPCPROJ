"""Readiness evidence for constructing an operational case from source workbooks."""

from dataclasses import dataclass


class FieldDataNotReadyError(RuntimeError):
    pass


@dataclass(frozen=True)
class FieldCaseReadiness:
    ready: bool
    blockers: tuple[str, ...]
    warnings: tuple[str, ...]

    def require_ready(self) -> None:
        if not self.ready:
            raise FieldDataNotReadyError("现场算例输入尚未就绪：" + "；".join(self.blockers))

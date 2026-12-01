"""Versioned, read-only observations from one simulation attempt."""

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from itertools import count
from time import monotonic_ns
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

logger = logging.getLogger(__name__)

TraceNode = Literal[
    "inputs", "baseline", "reference", "misocp", "milp", "scip", "highs",
    "admm", "regional", "ac_check", "ac_recovery", "execution", "rolling", "targets",
    "devices", "feedback", "publish",
]
TraceData = Literal[
    "case_inputs", "model_inputs", "optimization_model", "solver_status",
    "candidate_plan", "reference_calibration", "reference_plan", "initial_state",
    "cycle_feedback", "pq_candidate", "target_policy", "retained_policy",
    "regional_requests", "regional_plans", "execution_inputs", "committed_evidence",
]
TraceOutcome = Literal["returned", "error"]


class _TracePoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal["algorithm-trace-v1"] = "algorithm-trace-v1"
    sequence: int = Field(gt=0)
    elapsed_ms: int = Field(ge=0)
    minute: int | None = Field(default=None, ge=0)
    region: str | None = None


class TraceStart(_TracePoint):
    kind: Literal["start"]
    node: TraceNode
    operation_id: int = Field(gt=0)


class TraceFinish(_TracePoint):
    kind: Literal["finish"]
    node: TraceNode
    operation_id: int = Field(gt=0)
    outcome: TraceOutcome


class TraceTransfer(_TracePoint):
    kind: Literal["transfer"]
    source: TraceNode
    target: TraceNode
    data: TraceData


AlgorithmEvent = Annotated[TraceStart | TraceFinish | TraceTransfer, Field(discriminator="kind")]


class AlgorithmTraceBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stream: str | None
    cursor: int = Field(ge=0)
    more: bool
    events: list[AlgorithmEvent]


class AlgorithmTrace:
    """Emit metadata only. The job worker owns the serialized journal writer."""

    def __init__(self, publish: Callable[[dict[str, JsonValue]], None]):
        self._publish: Callable[[dict[str, JsonValue]], None] | None = publish
        self._started = monotonic_ns()
        self._ids = count(1)
        self._stage: tuple[str, int] | None = None
        self._scope: tuple[int | None, str | None] = (None, None)

    def _emit(self, kind: str, values: dict[str, JsonValue]) -> None:
        if self._publish is None:
            return
        try:
            self._publish({
                "version": "algorithm-trace-v1",
                "kind": kind,
                "elapsed_ms": (monotonic_ns() - self._started) // 1_000_000,
                **values,
            })
        except OSError:
            logger.warning("Algorithm observation journal stopped", exc_info=True)
            self._publish = None

    def handoff(
        self,
        source: str,
        target: str,
        data: str,
        *,
        minute: int | None = None,
        region: str | None = None,
    ) -> None:
        self._emit("transfer", {
            "source": source, "target": target, "data": data,
            "minute": self._scope[0] if minute is None else minute,
            "region": self._scope[1] if region is None else region,
        })

    @contextmanager
    def span(
        self, node: str, *, minute: int | None = None, region: str | None = None
    ) -> Iterator[None]:
        previous = self._scope
        minute = previous[0] if minute is None else minute
        region = previous[1] if region is None else region
        fields: dict[str, JsonValue] = {
            "node": node, "operation_id": next(self._ids),
            "minute": minute, "region": region,
        }
        self._emit("start", fields)
        self._scope = (minute, region)
        outcome: TraceOutcome = "error"
        try:
            yield
            outcome = "returned"
        finally:
            self._scope = previous
            self._emit("finish", {**fields, "outcome": outcome})

    def stage(self, node: TraceNode) -> None:
        if self._stage is not None and self._stage[0] == node:
            return
        self.finish_stage()
        operation = next(self._ids)
        self._stage = (node, operation)
        self._emit("start", {"node": node, "operation_id": operation})

    def finish_stage(self, outcome: TraceOutcome = "returned") -> None:
        if self._stage is None:
            return
        node, operation = self._stage
        self._stage = None
        self._emit("finish", {"node": node, "operation_id": operation, "outcome": outcome})

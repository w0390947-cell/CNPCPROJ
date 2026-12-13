"""Execute SCIP MISOCP models and read incumbent values with original trace events."""

from collections.abc import Callable, Iterable
from contextlib import nullcontext
from typing import cast

from pyscipopt import Expr, Model, Variable, quicksum
from pyscipopt.scip import Solution

from oilfield_energy.kernel.observability import ExecutionObserver

# The SDK's published stub does not specify scalar expression sums.
sum_scalar_expressions = cast(Callable[[Iterable[Expr | float]], Expr], quicksum)


def incumbent_value(model: Model, solution: Solution, variable: Expr | Variable) -> float:
    return float(model.getSolVal(solution, variable))


def optimize_misocp_model(model: Model, trace: ExecutionObserver | None, source: str) -> None:
    """Normalize only SDK solve failures; cancellation still propagates."""
    if trace is not None:
        trace.handoff(source, "scip", "optimization_model")
    with trace.span("scip") if trace is not None else nullcontext():
        try:
            model.optimizeNogil()
        except Exception as exc:
            raise RuntimeError(f"SCIP numerical solve failed: {exc}") from exc
    if trace is not None:
        trace.handoff("scip", source, "solver_status")

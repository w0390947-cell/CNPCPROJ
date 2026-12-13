"""A numeric starting point for retries of the same interval model."""

from __future__ import annotations

from array import array
from collections.abc import Iterable
from dataclasses import dataclass, field

from pyscipopt import Model, Variable
from pyscipopt.scip import Solution


def _original_variables(model: Model) -> list[Variable]:
    return sorted(model.getVars(transformed=False), key=lambda var: var.getIndex())


def submit_original_point(model: Model, variables: list[Variable], values: Iterable[float]) -> bool:
    candidate = model.createOrigSol()
    try:
        for var, value in zip(variables, values, strict=True):
            model.setSolVal(candidate, var, float(value))
        return model.checkSol(candidate, original=True, printreason=False) and model.addSol(
            candidate, free=False
        )
    finally:
        model.freeSol(candidate)


@dataclass
class IntervalIncumbent:
    model_digest: str
    _values: array[float] = field(default_factory=lambda: array("d"), init=False)

    def capture(self, model: Model, solution: Solution) -> None:
        self._values = array(
            "d", (model.getSolVal(solution, var) for var in _original_variables(model))
        )

    def submit(self, model: Model) -> None:
        if not self._values:
            return
        variables = _original_variables(model)
        if len(variables) != len(self._values):
            return
        submit_original_point(model, variables, self._values)

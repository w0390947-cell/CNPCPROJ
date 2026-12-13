"""SCIP selector over certified common trajectories; no continuous optimum claim."""

from math import isfinite

from pyscipopt import Model, quicksum

from oilfield_energy.workflows.baseline_study.contracts import Selection


def select_library(
    costs: tuple[float, ...], allowed: tuple[bool, ...], seconds: float
) -> Selection:
    if len(costs) != len(allowed) or any(not isfinite(c) for c in costs):
        raise ValueError("invalid finite selection problem")
    if seconds <= 0:
        return Selection(status="budget_exhausted")
    if not any(allowed):
        return Selection(status="no_certified_member_not_physical_infeasibility")
    model = Model("common_certified_path_selection")
    model.hideOutput()
    model.setIntParam("parallel/maxnthreads", 1)
    model.setRealParam("limits/time", seconds)
    variables = [
        model.addVar(vtype="B", ub=int(ok), name=f"path_{i}")
        for i, ok in enumerate(allowed)
    ]
    model.addCons(quicksum(variables) == 1)
    model.setObjective(
        quicksum(c * x for c, x in zip(costs, variables, strict=True)), "minimize"
    )
    model.optimize()
    status = str(model.getStatus())
    if model.getNSols() == 0:
        return Selection(status=status)
    solution = model.getBestSol()
    index = next(
        i for i, x in enumerate(variables) if model.getSolVal(solution, x) > 0.5
    )
    bound = float(model.getDualbound())
    return Selection(
        index=index,
        status=status,
        upper_bound=costs[index],
        lower_bound=bound if isfinite(bound) and abs(bound) < 1e19 else None,
    )

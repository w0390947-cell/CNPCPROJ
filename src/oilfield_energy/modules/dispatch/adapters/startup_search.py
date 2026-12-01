"""Bounded SLSQP proposal for continuous startup P/Q controls."""

from scipy.optimize import minimize


def search_startup_point(seed, bounds, margins):
    # Maximize the minimum normalized planning margin. A negative slack allows
    # an infeasible starting guess; a zero slack permits boundary solutions.
    settings = {"max_iterations": 100, "ftol": 1e-10, "normalized_slack_cap": 1e-4}
    result = minimize(
        lambda x: -x[-1],
        [*seed, 0.0],
        method="SLSQP",
        bounds=[*bounds, (None, settings["normalized_slack_cap"])],
        constraints=[{"type": "ineq", "fun": lambda x: margins(x[:-1]) - x[-1]}],
        options={"maxiter": settings["max_iterations"], "ftol": settings["ftol"]},
    )
    return result.x[:-1], str(result.message), settings

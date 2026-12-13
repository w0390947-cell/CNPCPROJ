"""Registered CVXPY adapter entry for numerical dispatch assembly."""

from .adapters.cluster_projection import ClusterProjection as ClusterProjection
from .adapters.cvxpy_solver import installed_solvers as installed_solvers
from .adapters.cvxpy_solver import solve_convex_problem as solve_convex_problem
from .adapters.regional_cvxpy import RegionalConvexController as RegionalConvexController

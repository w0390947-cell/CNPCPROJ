"""Compatibility imports for the configured regional dispatch controllers."""

from .bootstrap.adapters.cluster_projection import (
    ClusterProjectionController as ClusterProjectionController,
)
from .bootstrap.adapters.reference_regional import (
    RegionalConvexController as RegionalConvexController,
)
from .modules.dispatch.convex import (
    installed_solvers as _installed_solvers,  # noqa: F401  # pyright: ignore[reportUnusedImport] Legacy controller alias.
)
from .modules.dispatch.convex import (
    solve_convex_problem as _solve_problem,  # noqa: F401  # pyright: ignore[reportUnusedImport] Legacy controller alias.
)

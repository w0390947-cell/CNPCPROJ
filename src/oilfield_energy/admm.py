"""Compatibility exports for configured regional ADMM coordination."""

from .bootstrap.adapters.admm_coordination import (
    CoordinationWorkspace as CoordinationWorkspace,
)
from .bootstrap.adapters.admm_coordination import (
    run_admm_coordination as run_admm_coordination,
)
from .bootstrap.adapters.cluster_projection import (
    ClusterProjectionController as ClusterProjectionController,
)
from .bootstrap.adapters.reference_regional import (
    RegionalConvexController as RegionalConvexController,
)
from .modules.studies.api import SimulatedCommunicationChannel as SimulatedCommunicationChannel

"""Single formal execution entry; archived implementations are regression-only."""

from .single_planning import (
    prepare_single_case as prepare_single_case,
)
from .single_planning import (
    single_execution_policy as single_execution_policy,
)
from .single_unified import describe_single_initial as describe_single_initial
from .single_unified import prepare_joint_reference as prepare_joint_reference
from .single_unified import run_unified_single as run_single_execution
from .single_unified import verify_joint_reference as verify_joint_reference

__all__ = ["describe_single_initial", "prepare_single_case", "single_execution_policy", "run_single_execution"]

from oilfield_energy.workflows.single_execution.api import (
    network_execution_stop as network_execution_stop,
)
from oilfield_energy.workflows.single_execution.api import (
    optimized_execution_bill as optimized_execution_bill,
)

from .fleet_energy_evidence import single_energy_history as single_energy_history
from .local_operation import run_local_operation as run_local_operation
from .recipe_fleet import packaged_single_profile as packaged_single_profile
from .single_fleet_execution import execute_fleet as execute_fleet
from .single_fleet_input import FleetProfile as FleetProfile
from .single_fleet_input import fleet_economic_objective as fleet_economic_objective
from .single_fleet_input import profile_load_events as profile_load_events

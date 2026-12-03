"""Single formal execution entry; archived implementations are regression-only."""

from .single_planning import (
    prepare_single_case as prepare_single_case,
)
from .single_planning import (
    single_execution_policy as single_execution_policy,
)
from .single_unified import describe_single_initial as describe_single_initial
from .single_unified import prepare_joint_reference as prepare_joint_reference
from .single_unified import verify_joint_reference as verify_joint_reference
from .single_unified import run_unified_single as run_single_execution

__all__ = ["describe_single_initial", "prepare_single_case", "single_execution_policy", "run_single_execution"]

from .single_fleet_input import FleetProfile as FleetProfile
from .single_fleet_input import profile_load_events as profile_load_events
from .single_fleet_execution import execute_fleet as execute_fleet
from .fleet_energy_evidence import single_energy_history as single_energy_history
from .recipe_fleet import packaged_single_profile as packaged_single_profile
from .local_operation import run_local_operation as run_local_operation
from .local_operation import local_execution_bill as local_execution_bill
from .local_operation import archived_local_network_assessment as archived_local_network_assessment
from .single_archive_view import archived_execution_bill as archived_execution_bill
from oilfield_energy.workflows.single_execution.api import optimized_execution_bill as optimized_execution_bill
from oilfield_energy.workflows.single_execution.api import archived_network_assessment as archived_network_assessment
from oilfield_energy.workflows.single_execution.api import network_execution_stop as network_execution_stop

# pyright: strict
"""Explicit supported offline experiment entry points."""

from .adverse import adverse_proposal as adverse_proposal
from .assessment import assess_observations as assess_observations
from .assessment import verify_assessment_identity as verify_assessment_identity
from .boundary_scan import scan_network_boundary as scan_network_boundary
from .catalog import experiment_catalog as experiment_catalog
from .catalog import resolve_preparation as resolve_preparation
from .catalog import service_scenario as service_scenario
from .comparison import comparison_identity as comparison_identity
from .constraint_metrics import (
    physical_constraint_margins as physical_constraint_margins,
)
from .controller import LibraryController as LibraryController
from .coverage import paper_coverage as paper_coverage
from .evaluation import evaluate_run as evaluate_run
from .events import with_released_forecast as with_released_forecast
from .independent_object import IndependentObject as IndependentObject
from .ledger import DEADLINE_RESULT_POLICY as DEADLINE_RESULT_POLICY
from .ledger import TaskLedger as TaskLedger
from .library import basic_deadline as basic_deadline
from .library import build_path as build_path
from .library import commands_match as commands_match
from .library import task_proofs as task_proofs
from .library_audit import audit_library as audit_library
from .object_refinement import verify_object_refinement as verify_object_refinement
from .paper_matrix import paper_ablation_matrix as paper_ablation_matrix
from .paper_matrix import paper_budget_matrix as paper_budget_matrix
from .paper_matrix import paper_independent_objects as paper_independent_objects
from .paper_matrix import paper_main_cases as paper_main_cases
from .paper_matrix import paper_normal_reference as paper_normal_reference
from .paper_matrix import paper_recovery_matrix as paper_recovery_matrix
from .paper_matrix import paper_service_matrix as paper_service_matrix
from .paper_metrics import paired_paper_metrics as paired_paper_metrics
from .paper_metrics import paper_run_metrics as paper_run_metrics
from .paper_metrics import successful_cost_subsets as successful_cost_subsets
from .paper_summary import run_summary as run_summary
from .phase_one import phase_one_catalog as phase_one_catalog
from .physical_scope import (
    single_storage_boxes as single_storage_boxes,
)
from .physical_scope import (
    single_storage_model as single_storage_model,
)
from .physical_scope import (
    single_storage_states as single_storage_states,
)
from .plant import advance_object as advance_object
from .plant import advance_physical_object as advance_physical_object
from .plant import emergency_commands as emergency_commands
from .prefix_grid import storage_prefix_grid as storage_prefix_grid
from .replay import replay_study as replay_study
from .replay import verify_candidate_record as verify_candidate_record
from .replay import verify_path as verify_path
from .replay import verify_task_proofs as verify_task_proofs
from .runner import audit_tasks as audit_tasks
from .runner import run_study as run_study
from .runner import validate_observations as validate_observations
from .scenarios import daily_shapes as daily_shapes
from .scenarios import held_disturbances as held_disturbances
from .scenarios import recovery_scan as recovery_scan
from .service_metrics import evaluate_service_delivery as evaluate_service_delivery
from .service_scenarios import compare_service_claims as compare_service_claims
from .service_scenarios import service_offers as service_offers
from .service_scenarios import service_state_frames as service_state_frames
from .statistics import binary_rate_interval as binary_rate_interval
from .statistics import paired_mean_interval as paired_mean_interval
from .statistics import zero_failure_upper_bound as zero_failure_upper_bound
from .strength import verify_common_strength as verify_common_strength
from .synthetic_inputs import nominal_disturbances as nominal_disturbances
from .temporal_library import temporal_prefixes as temporal_prefixes

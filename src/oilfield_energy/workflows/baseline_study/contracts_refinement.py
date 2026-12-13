# pyright: strict
"""Independent-object numerical refinement; no closed-loop safety inference."""

from typing import Literal

from pydantic import Field

from oilfield_energy.modules.resources.contracts import ValidationObjectSettings

from .contracts_experiment import ExperimentValue


class RefinementComparison(ExperimentValue):
    coarse_seconds: float
    fine_seconds: float
    maximum_p_error_mw: float = Field(ge=0)
    maximum_q_error_mvar: float = Field(ge=0)
    maximum_energy_error_mwh: float = Field(ge=0)
    maximum_voltage_error_pu: float = Field(ge=0)
    maximum_branch_error_mva: float = Field(ge=0)
    missing_network_observations: int = Field(ge=0)
    within_tolerances: bool


class ObjectRefinementResult(ExperimentValue):
    version: Literal["independent-object-refinement-v1"] = (
        "independent-object-refinement-v1"
    )
    scope: Literal["fixed_executed_commands_independent_numerical_replay"] = (
        "fixed_executed_commands_independent_numerical_replay"
    )
    input_sha256: str
    commands_sha256: str
    object_settings: ValidationObjectSettings
    integration_seconds: tuple[float, ...]
    power_tolerance_mw: float = Field(gt=0)
    reactive_tolerance_mvar: float = Field(gt=0)
    apparent_tolerance_mva: float = Field(gt=0)
    energy_tolerance_mwh: float = Field(gt=0)
    voltage_tolerance_pu: float = Field(gt=0)
    comparisons: tuple[RefinementComparison, ...]
    converged: bool
    sampled_violating_minutes: tuple[int, ...]
    safety_certified: Literal[False] = False
    observation_seconds: Literal[1] = 1

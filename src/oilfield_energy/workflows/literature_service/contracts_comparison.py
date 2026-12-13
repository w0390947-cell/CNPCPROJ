"""Same-target L1 experiment contract; independent of the old DLR-only artifacts."""

from typing import Literal

from pydantic import Field, model_validator

from oilfield_energy.modules.dispatch.contracts import DirectionalPacket
from oilfield_energy.workflows.baseline_study.contracts import (
    Commands,
    ConstraintMarginSummary,
    Decision,
    PhysicalStep,
    TrialPath,
)

from .contracts_dlr_ac import DLRACRequest, ProjectionAttempt, Value

L1Method = Literal["DLR-AC-directional-v1", "P-L1-common-target-v1"]


class L1NetworkCase(Value):
    """Absolute, frozen network changes; labels alone do not prove activation."""

    condition: Literal["unconstrained", "branch_limited", "cluster_pf_limited"]
    branch_region: str | None = None
    branch_child_bus: str | None = None
    branch_rating_mva: float | None = Field(default=None, gt=0)
    cluster_pf_target: float | None = Field(default=None, gt=0, le=1)

    @model_validator(mode="after")
    def changes(self) -> "L1NetworkCase":
        branch = (self.branch_region, self.branch_child_bus, self.branch_rating_mva)
        if self.condition == "branch_limited":
            if any(x is None for x in branch) or self.cluster_pf_target is not None:
                raise ValueError("branch case requires one explicit branch rating only")
        elif any(x is not None for x in branch) or (
            (self.cluster_pf_target is not None)
            != (self.condition == "cluster_pf_limited")
        ):
            raise ValueError("network condition and explicit changes differ")
        return self


class L1Request(Value):
    version: Literal["l1-same-target-v1"] = "l1-same-target-v1"
    direction: Literal["discharge", "charge"]
    network_condition: Literal["unconstrained", "branch_limited", "cluster_pf_limited"]
    search: DLRACRequest
    response_minutes: Literal[1] = 1
    p_candidate: Literal["rated_power_reference; finite_AC_economic_selection"] = (
        "rated_power_reference; finite_AC_economic_selection"
    )
    return_deadline: Literal["call_length_plus_recovery_minutes"] = (
        "call_length_plus_recovery_minutes"
    )

    @model_validator(mode="after")
    def raw_reference_first(self) -> "L1Request":
        if self.search.scales[0] != 1 or self.search.svg_shifts_mvar[0] != 0:
            raise ValueError(
                "L1 first candidate must retain the unscaled reference and baseline SVG"
            )
        return self


class L1Step(Value):
    minute: int = Field(ge=0)
    requested_mw: float | None
    reference_storage_mw: tuple[float, ...]
    reference_energy_available_mwh: tuple[float, ...]
    reference_reason: str
    attempts: tuple[ProjectionAttempt, ...]
    selected_index: int | None = Field(ge=0)
    candidate_exhausted: bool
    candidate_seconds: float = Field(ge=0)
    decision: Decision | None
    command: Commands
    physical: PhysicalStep
    delivered_mw: tuple[float | None, ...]
    endpoint_error_mw: float | None
    maximum_sampled_error_mw: float | None
    delivered_energy_mwh: float | None
    energy_error_mwh: tuple[float, ...]
    returned: bool


class L1Run(Value):
    version: Literal["l1-same-target-run-v1"] = "l1-same-target-run-v1"
    method: L1Method
    input_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    request: L1Request
    packet: DirectionalPacket
    reference_energy_scope: Literal[
        "DLR_virtual_truncation", "physical_bounds_and_P_return_certificate"
    ]
    target_energy_mwh: tuple[float, ...]
    baseline_commands: Commands
    initial_path_established: bool | None
    initial_path: TrialPath | None
    initialization_seconds: float = Field(ge=0)
    steps: tuple[L1Step, ...] = Field(min_length=1)
    endpoint_tracking: bool
    sampled_tracking: bool
    physical_certified: bool
    returned_at_deadline: bool
    first_return_minute: int | None
    complete_bill_cny: float | None
    known_bill_cny: float
    missing_bill_minutes: int
    maximum_endpoint_error_mw: float | None
    maximum_sampled_error_mw: float | None
    storage_correction_fraction: float | None
    pcc_minus_storage_energy_mwh: float | None
    endpoint_physical_return_success: bool
    publication_ready: Literal[False] = False
    guarantee_scope: Literal[
        "P: certified_abort_to_initial_energy_by_deadline; DLR: integrator_reference_with_local_AC_adapter; neither_guarantees_all_unknown_future_calls"
    ] = "P: certified_abort_to_initial_energy_by_deadline; DLR: integrator_reference_with_local_AC_adapter; neither_guarantees_all_unknown_future_calls"

    @model_validator(mode="after")
    def axes(self) -> "L1Run":
        expected = (
            "DLR_virtual_truncation"
            if self.method == "DLR-AC-directional-v1"
            else "physical_bounds_and_P_return_certificate"
        )
        if (
            self.reference_energy_scope != expected
            or self.packet.direction != self.request.direction
        ):
            raise ValueError("L1 algorithm energy scope or direction differs")
        if len(self.steps) != len(
            self.request.search.discharge_requests_mw
        ) + self.request.search.recovery_minutes or tuple(
            row.minute for row in self.steps
        ) != tuple(range(len(self.steps))):
            raise ValueError("L1 full call/return observation clock required")
        n = len(self.packet.devices)
        if (
            len(self.target_energy_mwh) != n
            or len(self.baseline_commands) != n
            or any(
                len(row.reference_storage_mw) != n
                or len(row.reference_energy_available_mwh) != n
                for row in self.steps
            )
        ):
            raise ValueError("L1 device axes differ")
        return self


class L1Comparison(Value):
    version: Literal["l1-same-target-comparison-v1"] = "l1-same-target-comparison-v1"
    input_sha256: str
    request: L1Request
    runs: tuple[L1Run, L1Run]
    both_successful: bool
    complete_cost_difference_p_minus_dlr_cny: float | None
    common_success_cost_difference_p_minus_dlr_cny: float | None

    @model_validator(mode="after")
    def same_target(self) -> "L1Comparison":
        if (
            tuple(r.method for r in self.runs)
            != ("DLR-AC-directional-v1", "P-L1-common-target-v1")
            or any(
                r.input_sha256 != self.input_sha256 or r.request != self.request
                for r in self.runs
            )
            or self.runs[0].target_energy_mwh != self.runs[1].target_energy_mwh
            or self.runs[0].baseline_commands != self.runs[1].baseline_commands
        ):
            raise ValueError(
                "L1 requires distinct methods, same input, baseline and per-device target"
            )
        return self


class L1RunAssessment(Value):
    method: L1Method
    endpoint_tracking: bool
    sampled_tracking: bool
    physical_certified: bool
    returned_at_deadline: bool
    composite_success: bool
    first_return_minute: int | None
    recovery_minutes: int | None
    maximum_endpoint_error_mw: float | None
    maximum_sampled_error_mw: float | None
    call_energy_error_mwh: float | None
    storage_correction_fraction: float | None
    pcc_minus_storage_energy_mwh: float | None
    complete_bill_cny: float | None
    known_bill_cny: float
    missing_bill_minutes: int
    raw_reference_rejections: dict[str, int]
    all_candidate_rejections: dict[str, int]
    exhausted_minutes: int
    p_fallback_minutes: int
    margins: tuple[ConstraintMarginSummary, ...]


class L1Assessment(Value):
    version: Literal["l1-assessment-v1"] = "l1-assessment-v1"
    input_sha256: str
    comparison_sha256: str
    direction: Literal["discharge", "charge"]
    network_condition: Literal["unconstrained", "branch_limited", "cluster_pf_limited"]
    seed: int
    request_peak_mw: float
    runs: tuple[L1RunAssessment, ...]
    complete_cost_difference_p_minus_dlr_cny: float | None
    common_success_cost_difference_p_minus_dlr_cny: float | None
    scope: Literal[
        "observed_finite_grid; no_continuous_capacity_or_original_DLR_guarantee"
    ] = "observed_finite_grid; no_continuous_capacity_or_original_DLR_guarantee"

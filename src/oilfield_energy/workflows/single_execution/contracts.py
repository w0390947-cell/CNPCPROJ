"""Versioned evidence for the sole formal unified single-microgrid execution."""

import json
from typing import Literal, cast

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

from oilfield_energy.modules.control.contracts import (
    DeviceCheckpoint,
    PlantInputs,
)
from oilfield_energy.modules.resources.contracts import MultiDeviceState, TubeState
from oilfield_energy.workflows.cluster_execution.contracts import (
    ExecutionPolicy,
    ExecutionStatus,
)

from .contracts_billing import ExecutionBill as ExecutionBill
from .contracts_billing import ExecutionCharges as ExecutionCharges
from .contracts_domain import (
    BoundedBusLoad as BoundedBusLoad,
)
from .contracts_domain import (
    FirmGeneration as FirmGeneration,
)
from .contracts_domain import (
    SingleBoundaryRequest as SingleBoundaryRequest,
)
from .contracts_example import SingleExampleInputs as SingleExampleInputs
from .contracts_initial import InitialBranch as InitialBranch
from .contracts_initial import SingleInitialization as SingleInitialization
from .contracts_initial import SingleInitialNetwork as SingleInitialNetwork
from .contracts_initial import SingleInitialPreview as SingleInitialPreview
from .contracts_preparation import PreparedUnifiedCycle as PreparedUnifiedCycle
from .contracts_provenance import SingleInputCapture as SingleInputCapture
from .contracts_provenance import SingleInputRecord as SingleInputRecord
from .contracts_renewable_forecast import (
    RENEWABLE_RESPONSE_TOLERANCE as RENEWABLE_RESPONSE_TOLERANCE,
)
from .contracts_renewable_forecast import ForecastAdmissionProof as ForecastAdmissionProof
from .contracts_renewable_forecast import PowerRows as PowerRows
from .contracts_renewable_forecast import PublishedMinuteBounds as PublishedMinuteBounds
from .contracts_renewable_forecast import RenewableMeasurementBasis as RenewableMeasurementBasis
from .contracts_renewable_forecast import RenewablePacketAdmission as RenewablePacketAdmission
from .contracts_renewable_forecast import RenewablePacketProposal as RenewablePacketProposal
from .contracts_renewable_forecast import RenewableRevisionDecision as RenewableRevisionDecision
from .contracts_renewable_forecast import RenewableRevisionInput as RenewableRevisionInput
from .contracts_renewable_forecast import RenewableRevisionSlot as RenewableRevisionSlot
from .contracts_renewable_forecast import ValueRows as ValueRows
from .contracts_tasks import (
    HardTaskAssessment as HardTaskAssessment,
)
from .contracts_tasks import (
    TaskContinuation as TaskContinuation,
)
from .contracts_tasks import (
    TerminalEnergyTask as TerminalEnergyTask,
)
from .contracts_unified import (
    FiniteBackup as FiniteBackup,
)
from .contracts_unified import (
    OpeningRenewableAvailability as OpeningRenewableAvailability,
)
from .contracts_unified import (
    SingleEconomicProposal as SingleEconomicProposal,
)
from .contracts_unified import (
    SingleForecastEnvelope as SingleForecastEnvelope,
)
from .contracts_unified import (
    SingleResearchPolicy as SingleResearchPolicy,
)
from .contracts_unified import (
    TargetAdmission as TargetAdmission,
)
from .contracts_unified import (
    TargetTrackingCertificate as TargetTrackingCertificate,
)
from .contracts_unified import (
    UnifiedDomain as UnifiedDomain,
)
from .contracts_unified import (
    UnifiedExecution as UnifiedExecution,
)
from .contracts_unified import (
    UnifiedPlanCertificate as UnifiedPlanCertificate,
)
from .contracts_unified import (
    UnifiedStep as UnifiedStep,
)


class FleetCheckpoint(BaseModel, frozen=True):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    minute: int = Field(ge=0)
    storage_energy_by_id_mwh: dict[str, float]
    reactive_power_mvar: dict[str, float]
    active_power_mw: dict[str, float]


class SingleExecution(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    version: Literal["single-execution-v9"]
    scope: Literal["synthetic_execution"] = "synthetic_execution"
    region: str
    status: ExecutionStatus
    reason: str = ""
    storage_enabled: bool
    policy: ExecutionPolicy
    input_basis: str | None = Field(default=None, exclude=True)
    initialization: SingleInitialization = "declared_safe_state"
    startup_transition_assessed: Literal[False] = False
    initial_state: DeviceCheckpoint | FleetCheckpoint | None = None
    initial_network: SingleInitialNetwork | None = Field(
        default=None, exclude_if=lambda evidence: evidence is None
    )
    last_completed_state: DeviceCheckpoint | FleetCheckpoint | None = None
    total_minutes: int = Field(gt=0)
    completed_minutes: int = Field(default=0, ge=0)
    unified: UnifiedExecution | None = None
    # Display provenance only; absent in historical records. Never reconstructed
    # from an uncertainty envelope or from future plant observations.
    input_forecast: PlantInputs | None = None
    input_record: SingleInputRecord | None = None
    resource_labels: dict[str, str] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    profile_assumptions: dict[str, str] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    storage_terminal_targets_mwh: dict[str, float] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @field_validator("input_forecast", mode="before")
    @classmethod
    def forecast_json(cls, value: object, info: ValidationInfo) -> object:
        # A surrounding before-validator materializes JSON arrays as Python
        # lists. Restore the strict model's JSON semantics without weakening
        # validation of ordinary Python callers.
        if isinstance(value, dict):
            fields = cast(dict[object, object], value)
            if info.mode == "json" or isinstance(fields.get("start"), str):
                return PlantInputs.model_validate_json(json.dumps(fields))
            return fields
        return value

    @model_validator(mode="after")
    def causal_evidence(self) -> "SingleExecution":
        if self.unified is not None:
            evidence = self.unified
            if self.initial_network is not None:
                self.initial_network.check_axes(
                    evidence.domain.network, evidence.domain.devices
                )
                if (
                    evidence.steps
                    and self.initial_network.observation != evidence.steps[0].observed
                ):
                    raise ValueError(
                        "initial network observation differs from the first control observation"
                    )
            if self.policy.single_execution_version != evidence.version:
                raise ValueError("unified execution requires its own policy")
            if (
                self.completed_minutes != len(evidence.steps)
                or self.total_minutes != evidence.requested_steps
            ):
                raise ValueError("unified execution clock differs")
            if self.status == "passed" and (
                evidence.status != "passed"
                or not evidence.pcc_requirements_satisfied
                or evidence.hard_task.guarantee not in ("maintained", "not_required")
                or evidence.hard_task.outcome not in ("met", "not_required")
            ):
                raise ValueError(
                    "execution success requires both safety and tracking evidence"
                )
            resources = evidence.domain.devices.resources
            if self.storage_terminal_targets_mwh is not None and (
                not isinstance(evidence.initial, MultiDeviceState)
                or not self.storage_terminal_targets_mwh.keys() <= evidence.initial.storage_energy_mwh.keys()
            ):
                raise ValueError("terminal targets must refer to recorded storage devices")
            last = evidence.steps[-1].after if evidence.steps else evidence.initial
            for checkpoint, state, minute in (
                (self.initial_state, evidence.initial, 0),
                (self.last_completed_state, last, len(evidence.steps)),
            ):
                p = {
                    r.resource_id: v for r, v in zip(resources, state.p_mw, strict=True)
                }
                q = {
                    r.resource_id: v
                    for r, v in zip(resources, state.q_mvar, strict=True)
                }
                if (
                    checkpoint is None
                    or checkpoint.minute != minute
                    or checkpoint.reactive_power_mvar != q
                ):
                    raise ValueError("unified checkpoint differs from executed state")
                if isinstance(checkpoint, FleetCheckpoint) and isinstance(
                    state, MultiDeviceState
                ):
                    if (
                        checkpoint.storage_energy_by_id_mwh != state.storage_energy_mwh
                        or checkpoint.active_power_mw != p
                    ):
                        raise ValueError(
                            "fleet checkpoint differs from the executed state"
                        )
                elif isinstance(checkpoint, DeviceCheckpoint) and isinstance(
                    state, TubeState
                ):
                    (storage,) = (
                        r.resource_id for r in resources if r.kind == "storage"
                    )
                    if (
                        checkpoint.storage_energy_mwh != state.energy_mwh
                        or checkpoint.storage_power_mw != p[storage]
                    ):
                        raise ValueError(
                            "legacy PCS checkpoint differs from executed state"
                        )
                else:
                    raise ValueError(
                        "checkpoint and executed device representations differ"
                    )
            return self
        if (
            self.status != "not_computed"
            or self.completed_minutes
            or self.initial_state is not None
            or self.initial_network is not None
            or self.last_completed_state is not None
        ):
            raise ValueError("executed results require the unified certificate chain")
        return self

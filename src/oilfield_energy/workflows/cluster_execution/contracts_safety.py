"""Explicit research domain and replayable joint continuation certificates."""

# pyright: strict
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from oilfield_energy.modules.dispatch.contracts import (
    ReserveDeliveryPolicy,
    ReserveRecoveryTask,
    StorageReservePolicy,
)
from oilfield_energy.modules.power_flow.contracts import (
    ACBoxCertificate,
    ACPathCertificate,
    PowerInterval,
    RadialEnvelope,
)
from oilfield_energy.modules.resources.contracts import (
    DeviceBox,
    DeviceModel,
    DeviceState,
    MultiDeviceModel,
    MultiDeviceState,
    StartupAssessment,
    TubeCommand,
)
from oilfield_energy.modules.studies.contracts import (
    DeviceCommandEvent,
    DeviceCommandReceipt,
    ExecutionTrace,
)

from .contracts_reserve import (
    ReserveActivationCommand,
    ReserveClusterCertificate,
    ReserveDeliveryObservation,
)


class SafetyValue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class ClusterSafetyPolicy(SafetyValue):
    version: Literal["cluster-continuation-v1"] = "cluster-continuation-v1"
    load_relative_error: float = Field(default=0.025, ge=0, lt=1)
    wind_nameplate_error: float = Field(default=0.05, ge=0, lt=1)
    pv_nameplate_error: float = Field(default=0.15, ge=0, lt=1)
    maximum_return_minutes: int = Field(default=90, ge=1, le=240)
    recover_storage_schedule: bool = Field(default=False, exclude_if=lambda value: not value)
    group_native_ac: bool = Field(default=False, exclude_if=lambda value: not value)
    loss_recovery_minutes: int = Field(default=2, ge=1, le=10, exclude_if=lambda value: value == 2)
    within_minute: Literal["zero_order_hold"] = "zero_order_hold"
    replay_external_excursions: bool = Field(default=False, exclude_if=lambda value: not value)
    finite_affine_ac: bool = Field(default=False, exclude_if=lambda value: not value)
    finite_affine_ac_bisections: int = Field(
        default=0, ge=0, le=5, exclude_if=lambda value: value == 0,
    )
    device_intersample: Literal["linear_all_channels"] = "linear_all_channels"
    initial_condition: Literal[
        "case_energy_idle_resources", "case_energy_declared_resources"
    ] = "case_energy_idle_resources"
    terminal_boundary: Literal["last_declared_envelope_persists", "study_end"] = (
        "last_declared_envelope_persists"
    )
    source: str = (
        "可配置软件研究边界：负荷±2.5%，风电/光伏可用下界扣除额定5%/15%；非现场定值"
    )

    @model_validator(mode="after")
    def affine_proof_scope(self) -> "ClusterSafetyPolicy":
        if self.recover_storage_schedule and self.terminal_boundary != "study_end":
            raise ValueError("storage recovery requires a finite study")
        if self.finite_affine_ac_bisections and not self.finite_affine_ac:
            raise ValueError("AC bisection requires finite affine AC verification")
        return self


class ClusterForecast(SafetyValue):
    load_p_mw: tuple[PowerInterval, ...]
    load_q_mvar: tuple[PowerInterval, ...]
    available_mw: tuple[float, ...]


class ClusterRegionDomain(SafetyValue):
    startup: StartupAssessment | None = Field(default=None, exclude_if=lambda x: x is None)
    region: str
    network: RadialEnvelope
    devices: DeviceModel
    forecasts: tuple[ClusterForecast, ...]
    initial: DeviceState
    required_reserve_mw: float = Field(ge=0)
    recovery_deadline_minute: int = Field(ge=0)
    required_receiving_branches: tuple[int, ...] = Field(default=(), exclude_if=lambda value: not value)

    required_parent_receiving_branches: tuple[int, ...] = Field(default=(), exclude_if=lambda value: not value)

    @property
    def receiving_scope(self) -> tuple[int, ...]:
        return self.required_receiving_branches + self.required_parent_receiving_branches

    @model_validator(mode="after")
    def axes(self) -> "ClusterRegionDomain":
        n, b = len(self.devices.resources), len(self.network.buses)
        if (
            self.startup is not None and self.startup.sources.keys() != {r.resource_id for r in self.devices.resources}
            or not self.forecasts
            or self.devices.version not in ("cluster-device-v1", "unified-multi-device-v1")
            or isinstance(self.devices, MultiDeviceModel) != isinstance(self.initial, MultiDeviceState)
            or self.devices.step_minutes != 1
            or any(x.bus not in self.network.buses for x in self.devices.resources)
            or len(self.initial.p_mw) != n
            or len(self.initial.q_mvar) != n
            or any(
                len(f.load_p_mw) != b
                or len(f.load_q_mvar) != b
                or len(f.available_mw) != n
                for f in self.forecasts
            )
        ):
            raise ValueError("cluster safety domain axes/model differ")
        if any(a < 0 for f in self.forecasts for a in f.available_mw):
            raise ValueError("negative generation availability")
        branches = self.receiving_scope
        if len(set(branches)) != len(branches) or any(
            not 0 <= index < len(self.network.branches) for index in branches
        ):
            raise ValueError("regional receiving scope must name distinct in-service branches")
        return self


class ClusterEnergyTarget(SafetyValue):
    region: str
    device_id: str
    minute: int = Field(gt=0)
    low_mwh: float = Field(ge=0)
    high_mwh: float = Field(ge=0)


class ClusterSafetyDomain(SafetyValue):
    policy: ClusterSafetyPolicy
    regions: tuple[ClusterRegionDomain, ...]
    import_limit_mw: float = Field(gt=0)
    pf_target: float = Field(gt=0, le=1)
    reserve_policy: StorageReservePolicy | None = None
    delivery_policy: ReserveDeliveryPolicy | None = None
    context_id: str
    device_command_events: tuple[DeviceCommandEvent, ...] = Field(default=(), exclude_if=lambda value: not value)
    energy_targets: tuple[ClusterEnergyTarget, ...] = Field(default=(), exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def identities(self) -> "ClusterSafetyDomain":
        if (
            not self.regions
            or len({r.region for r in self.regions}) != len(self.regions)
            or len({len(r.forecasts) for r in self.regions}) != 1
        ):
            raise ValueError("cluster domain requires aligned unique regions")
        if (self.reserve_policy is None) != (self.delivery_policy is None):
            raise ValueError("reserve product and delivery policy must be paired")
        if self.reserve_policy is not None and any(
            isinstance(r.devices, MultiDeviceModel) for r in self.regions
        ):
            raise ValueError("the reserve delivery certificate requires an explicit PCS product")
        if self.policy.terminal_boundary == "study_end":
            if self.reserve_policy is not None or not all(isinstance(r.devices, MultiDeviceModel) for r in self.regions):
                raise ValueError("finite cluster backup requires independent fleet devices without a reserve product")
        elif self.energy_targets:
            raise ValueError("cluster backup energy targets require the finite study boundary")
        if self.policy.terminal_boundary != "study_end" and any(r.receiving_scope for r in self.regions):
            raise ValueError("cluster receiving scope requires the finite study boundary")
        if self.policy.finite_affine_ac and self.policy.terminal_boundary != "study_end":
            raise ValueError("affine cluster AC verification requires a finite study")
        storage = {
            (r.region, item.resource_id): item.energy_mwh for r in self.regions
            if isinstance(r.devices, MultiDeviceModel) for item in r.devices.storages
        }
        for target in self.energy_targets:
            band = storage.get((target.region, target.device_id))
            if (band is None or target.minute > len(self.regions[0].forecasts)
                    or not band.low <= target.low_mwh <= target.high_mwh <= band.high):
                raise ValueError("cluster backup energy target is outside its device or study bounds")
        return self


class JointPathCertificate(SafetyValue):
    minute: int = Field(ge=0)
    endpoints: tuple[DeviceBox, ...]
    paths: tuple[DeviceBox, ...]
    networks: tuple[ACBoxCertificate | ACPathCertificate, ...]
    pcc_p_mw: PowerInterval
    pcc_q_mvar: PowerInterval
    receiving_lower_mw_by_region: dict[str, dict[int, float]] = Field(
        default_factory=dict, exclude_if=lambda value: not value,
    )

    parent_receiving_branches_by_region: dict[str, tuple[int, ...]] = Field(
        default_factory=dict, exclude_if=lambda value: not value,
    )

    @model_validator(mode="after")
    def complete(self) -> "JointPathCertificate":
        if (
            not self.paths
            or len(self.paths) != len(self.endpoints)
            or len(self.networks) != len(self.paths)
            or any(not x.certified for x in self.networks)
        ):
            raise ValueError("joint path requires every regional network certificate")
        if any(
            not name or not bounds or any(index < 0 or value < 0 for index, value in bounds.items())
            for name, bounds in self.receiving_lower_mw_by_region.items()
        ):
            raise ValueError("joint path receiving bounds must be nonnegative on identified lines")
        for name, parents in self.parent_receiving_branches_by_region.items():
            receiving = self.receiving_lower_mw_by_region.get(name, {})
            if not parents or len(set(parents)) != len(parents) or not set(parents).issubset(receiving):
                raise ValueError("parent terminal identity must match its receiving evidence")
        return self


class ClusterContinuation(SafetyValue):
    context_id: str
    start_minute: int
    initial: tuple[DeviceBox, ...]
    commands: tuple[tuple[TubeCommand, ...], ...]
    steps: tuple[JointPathCertificate, ...]
    terminal: tuple[DeviceBox, ...]
    terminal_commands: tuple[TubeCommand, ...]
    terminal_proof_digest: str
    valid_until_minute: int | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def axes(self) -> "ClusterContinuation":
        if (
            len(self.commands) != len(self.steps)
            or len(self.initial) != len(self.terminal)
            or any(len(c) != len(self.initial) for c in self.commands)
        ):
            raise ValueError("continuation axes differ")
        if any(s.minute != self.start_minute + i for i, s in enumerate(self.steps)):
            raise ValueError("continuation clock differs")
        if self.valid_until_minute is not None and (
            self.valid_until_minute != self.start_minute + len(self.steps)
            or self.terminal_commands or self.terminal_proof_digest
        ):
            raise ValueError("finite continuation requires explicit proof through its study boundary")
        return self


class ClusterSafetyStep(SafetyValue):
    forecast_excursion: bool = Field(default=False, exclude_if=lambda value: not value)
    actual_reserve_delivery: tuple[ReserveDeliveryObservation, ...] = ()
    minute: int
    source: Literal["economic", "backup", "terminal", "reserve", "scheduled_command"]
    reason: str = ""
    before: tuple[DeviceState, ...]
    after: tuple[DeviceState, ...]
    commands: tuple[TubeCommand, ...]
    observed: tuple[ClusterForecast, ...]
    path: JointPathCertificate
    reserve: ReserveClusterCertificate | None = None
    activation: tuple[ReserveActivationCommand, ...] = ()
    simulation: tuple[ExecutionTrace, ...] = ()
    external_continuation: Literal["not_required", "certified", "unproven"] = (
        "not_required"
    )
    external_failure: str = ""
    device_command_receipts: tuple[DeviceCommandReceipt, ...] = Field(default=(), exclude_if=lambda value: not value)
    command_base_proposal: tuple[TubeCommand, ...] | None = Field(default=None, exclude_if=lambda value: value is None)
    command_energy_bounds: dict[str, dict[str, tuple[float, float]]] = Field(default_factory=dict, exclude_if=lambda value: not value)


class ClusterReserveEvent(SafetyValue):
    """Acceptance binds a full call envelope to its pre-certified return."""

    number: int = Field(ge=1)
    start_minute: int = Field(ge=0)
    end_minute: int = Field(gt=0)
    certificate: ReserveClusterCertificate
    successor: ClusterContinuation


class ClusterSafetyEvidence(SafetyValue):
    domain: ClusterSafetyDomain
    initial_continuation: ClusterContinuation | None = None
    continuations: tuple[ClusterContinuation, ...] = ()
    steps: tuple[ClusterSafetyStep, ...] = ()
    reserve_events: tuple[ClusterReserveEvent, ...] = ()
    # None means a legacy record without a stored task journal, not an empty one.
    task_history: tuple[ReserveRecoveryTask, ...] | None = None
    failure: str = ""

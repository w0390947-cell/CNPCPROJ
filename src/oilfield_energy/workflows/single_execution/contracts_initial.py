"""Read-only network evidence at the start of a single-grid simulation."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from oilfield_energy.modules.power_flow.contracts import (
    ACBoxCertificate,
    PowerInterval,
    RadialEnvelope,
)
from oilfield_energy.modules.resources.contracts import DeviceModel, DeviceState, StartupAssessment

from .contracts_unified import SingleForecastEnvelope

SingleInitialization = Literal["declared_actual_state", "declared_safe_state", "computed_state", "mixed_state"]


class InitialBranch(BaseModel, frozen=True):
    model_config = ConfigDict(extra="forbid")
    id: str
    branch_kind: Literal["line", "transformer"]


class SingleInitialNetwork(BaseModel, frozen=True):
    model_config = ConfigDict(extra="forbid")
    startup: StartupAssessment | None = Field(default=None, exclude_if=lambda x: x is None)
    start: datetime
    observation: SingleForecastEnvelope
    branches: tuple[InitialBranch, ...]
    certificate: ACBoxCertificate
    # Sending-end MW follows the directed branch axis, positive from parent to child.
    branch_sending_p_mw_bounds: tuple[PowerInterval, ...] | None = Field(
        default=None, exclude_if=lambda bounds: bounds is None
    )
    active_loss_mw: PowerInterval | None = None

    def check_axes(self, network: RadialEnvelope, devices: DeviceModel) -> None:
        if (
            self.startup is not None and self.startup.sources.keys() != {r.resource_id for r in devices.resources}
            or tuple(item.bus for item in self.observation.loads) != network.buses
            or tuple(item.resource_id for item in self.observation.generation)
            != tuple(
                r.resource_id for r in devices.resources if r.kind in ("wind", "pv")
            )
            or len(self.branches) != len(network.branches)
            or len({branch.id for branch in self.branches}) != len(self.branches)
            or len(self.certificate.voltage_bounds) not in (0, len(network.buses))
            or len(self.certificate.branch_current_pu_bounds)
            not in (0, len(network.branches))
            or len(self.certificate.branch_mva_upper) not in (0, len(network.branches))
            or (
                self.branch_sending_p_mw_bounds is not None
                and len(self.branch_sending_p_mw_bounds)
                != (len(network.branches) if self.certificate.voltage_bounds else 0)
            )
        ):
            raise ValueError(
                "initial network evidence axes differ from the execution model"
            )


class SingleInitialPreview(BaseModel, frozen=True):
    model_config = ConfigDict(extra="forbid")
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    region: str
    initialization: SingleInitialization
    initial: DeviceState
    network: RadialEnvelope
    devices: DeviceModel
    initial_network: SingleInitialNetwork

    @model_validator(mode="after")
    def verify_axes(self) -> "SingleInitialPreview":
        self.initial_network.check_axes(self.network, self.devices)
        if len(self.initial.p_mw) != len(self.devices.resources) or len(
            self.initial.q_mvar
        ) != len(self.devices.resources):
            raise ValueError("initial device state does not match the resource axis")
        return self

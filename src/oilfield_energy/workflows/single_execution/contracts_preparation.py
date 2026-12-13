"""Immutable mathematical prediction, separate from confirmed execution."""

from pydantic import BaseModel, ConfigDict

from oilfield_energy.modules.power_flow.contracts import ACBoxCertificate, ACPathCertificate
from oilfield_energy.modules.resources.contracts import (
    DeviceBox,
    DeviceState,
    DeviceTransition,
    TubeCommand,
)


class PreparedUnifiedCycle(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    command: TubeCommand
    predicted_endpoint: DeviceState
    transition: DeviceTransition
    path_network: ACBoxCertificate | ACPathCertificate
    endpoint_network: ACBoxCertificate
    expected_next: DeviceBox
    feedback_policy: bool
    energy_feedback: bool

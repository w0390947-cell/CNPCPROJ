"""Evidence returned by the installed single-fleet executor."""

from dataclasses import dataclass

from ...modules.dispatch.contracts import OptimizationQuality
from ...modules.power_flow.contracts import ACBoxCertificate
from ..single_execution.contracts import SingleEconomicProposal, SingleExecution
from .prepared_fleet import FleetNetworkIdentity


@dataclass(frozen=True)
class FleetExecution:
    execution: SingleExecution
    reference: SingleEconomicProposal | None
    network: FleetNetworkIdentity
    reference_network: tuple[tuple[ACBoxCertificate, ...], ...]
    reference_ac_assessed: bool
    reference_quality: dict[str, tuple[OptimizationQuality, ...]]
    rolling_quality: dict[int, OptimizationQuality]
    reference_failure: str = ""

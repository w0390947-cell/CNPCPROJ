"""Offline subcycle evidence, separate from control admission certificates."""

from typing import Literal

from pydantic import Field, model_validator

from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.contracts import DevicePathTrace, MultiDevicePathTrace, TubeValue
from .contracts_external import ExternalCycle


class SampledNetworkMetrics(TubeValue, frozen=True):
    elapsed_seconds: float = Field(ge=0)
    status: Literal["certified", "unproven"]
    reason: str
    pcc_p_mw: PowerInterval | None
    pcc_q_mvar: PowerInterval | None
    voltage_bounds_pu: tuple[PowerInterval, ...]
    branch_mva_upper: tuple[float, ...]


class ExecutionTrace(TubeValue, frozen=True):
    version: Literal["linear-subcycle-v1", "external-subcycle-v2", "external-subcycle-v3"] = (
        "linear-subcycle-v1"
    )
    external: ExternalCycle | None = None
    failure: str = ""
    interval_certified: tuple[bool, ...] = ()
    interval_network: tuple[SampledNetworkMetrics, ...] = ()
    context_id: str
    start_seconds: float = Field(ge=0)
    method: Literal["analytic_linear_segments"] = "analytic_linear_segments"
    disturbance: Literal["control_cycle_zero_order_hold", "native_second_linear", "sampled_linear"] = (
        "control_cycle_zero_order_hold"
    )
    device: DevicePathTrace | MultiDevicePathTrace
    network: tuple[SampledNetworkMetrics, ...]
    closing_network: SampledNetworkMetrics | None = Field(default=None, exclude_if=lambda value: value is None)

    @property
    def tracking_endpoint(self) -> SampledNetworkMetrics:
        return self.closing_network or self.network[-1]

    @model_validator(mode="after")
    def clock(self) -> "ExecutionTrace":
        if (self.closing_network is not None) != (self.external is not None and self.external.closing_load is not None):
            raise ValueError("closing network evidence must correspond to a recorded closing load")
        if self.closing_network is not None and self.closing_network.elapsed_seconds != self.device.duration_seconds:
            raise ValueError("closing network evidence must use the endpoint clock")
        if tuple(s.elapsed_seconds for s in self.device.samples) != tuple(
            s.elapsed_seconds for s in self.network
        ):
            raise ValueError("device and network sampling clocks differ")
        if self.external is not None and (
            self.version != self.external.trace_version
            or self.disturbance != self.external.disturbance
            or self.external.start_second != self.start_seconds
            or self.device.step_seconds != self.external.policy.step_seconds
            or self.device.duration_seconds != 60
            or tuple(s.elapsed_seconds for s in self.device.samples)
            != tuple(range(0, 61, self.external.policy.step_seconds))
            or tuple(m.elapsed_seconds for m in self.interval_network)
            != tuple(range(self.external.policy.step_seconds, 61, self.external.policy.step_seconds))
            or self.interval_certified
            != tuple(m.status == "certified" for m in self.interval_network)
        ):
            raise ValueError("external cycle clocks or interval certificates differ")
        if self.external is None and self.version != "linear-subcycle-v1":
            raise ValueError("external execution requires its forcing inputs")
        return self

"""Offline subcycle evidence, separate from control admission certificates."""

from typing import Literal

from pydantic import Field, model_validator

from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.contracts import (
    DevicePathTrace,
    MultiDevicePathTrace,
    RenewableHeldMinuteTrace,
    TubeValue,
)

from .contracts_external import ExternalCycle


class SampledNetworkMetrics(TubeValue, frozen=True):
    elapsed_seconds: float = Field(ge=0)
    status: Literal["certified", "unproven"]
    reason: str
    pcc_p_mw: PowerInterval | None
    pcc_q_mvar: PowerInterval | None
    voltage_bounds_pu: tuple[PowerInterval, ...]
    branch_mva_upper: tuple[float, ...]


class RenewableHeldNetworkEvidence(TubeValue, frozen=True):
    """Measured-input network assessment for one reconstructed held-command minute."""

    version: Literal["renewable-held-network-v1"] = "renewable-held-network-v1"
    start_second: int = Field(ge=0)
    samples: tuple[SampledNetworkMetrics, ...]
    intervals: tuple[SampledNetworkMetrics, ...]
    closing_sample: SampledNetworkMetrics | None
    feeder_receiving_lower_mw: dict[int, float]
    failure: str = ""

    @model_validator(mode="after")
    def clock(self) -> "RenewableHeldNetworkEvidence":
        if (
            self.start_second % 60
            or tuple(sample.elapsed_seconds for sample in self.samples) != tuple(range(61))
            or tuple(interval.elapsed_seconds for interval in self.intervals) != tuple(range(1, 61))
            or (self.closing_sample is not None and self.closing_sample.elapsed_seconds != 60)
        ):
            raise ValueError("renewable held network evidence must cover an aligned native minute")
        return self

    @property
    def certified(self) -> bool:
        return (
            not self.failure
            and bool(self.feeder_receiving_lower_mw)
            and all(bound > 0 for bound in self.feeder_receiving_lower_mw.values())
            and all(sample.status == "certified" for sample in self.samples)
            and all(interval.status == "certified" for interval in self.intervals)
            and (self.closing_sample is None or self.closing_sample.status == "certified")
        )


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
    method: Literal["analytic_linear_segments", "renewable_held_affine_segments"] = "analytic_linear_segments"
    disturbance: Literal["control_cycle_zero_order_hold", "native_second_linear", "sampled_linear"] = (
        "control_cycle_zero_order_hold"
    )
    device: DevicePathTrace | MultiDevicePathTrace | RenewableHeldMinuteTrace
    network: tuple[SampledNetworkMetrics, ...]
    closing_network: SampledNetworkMetrics | None = Field(default=None, exclude_if=lambda value: value is None)
    feeder_receiving_lower_mw: dict[int, float] | None = Field(default=None, exclude_if=lambda value: value is None)

    parent_receiving_branches: tuple[int, ...] = Field(default=(), exclude_if=lambda value: not value)

    @property
    def tracking_endpoint(self) -> SampledNetworkMetrics:
        return self.closing_network or self.network[-1]

    @model_validator(mode="after")
    def clock(self) -> "ExecutionTrace":
        held = isinstance(self.device, RenewableHeldMinuteTrace)
        if (
            held != (self.method == "renewable_held_affine_segments")
            or held and self.feeder_receiving_lower_mw is None
            or isinstance(self.device, RenewableHeldMinuteTrace) and (
                self.external is None or self.device.resource_ids != self.external.resource_ids
            )
        ):
            raise ValueError("renewable held execution requires its native inputs and receiving evidence")
        receiving = self.feeder_receiving_lower_mw
        parents = self.parent_receiving_branches
        if parents and (
            held or receiving is None or len(set(parents)) != len(parents)
            or any(i < 0 for i in parents) or not self.failure and not set(parents).issubset(receiving)
        ):
            raise ValueError("parent terminals require explicit native feeder evidence")
        if receiving is not None and (
            self.external is None or any(i < 0 for i in receiving)
            or not self.failure and (not receiving or any(value < 0 for value in receiving.values()))
        ):
            raise ValueError("observed receiving bounds must accompany matching external execution evidence")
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

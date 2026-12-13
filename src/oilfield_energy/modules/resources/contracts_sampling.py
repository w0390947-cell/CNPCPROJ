"""Sampling a declared device path does not change its control period."""

from typing import Literal

from pydantic import Field, model_validator

from .contracts_device import MultiDeviceState, TubeState, TubeValue


class CapabilityIntervention(TubeValue, frozen=True):
    cause: Literal["availability", "limited_recovery", "reactive_capability"]
    elapsed_seconds: float = Field(gt=0)
    resource_id: str
    nominal_p_mw: float
    actual_p_mw: float
    available_mw: float
    forced_drop_mw: float = Field(ge=0)
    forced_q_change_mvar: float = Field(ge=0)


class DevicePathSample(TubeValue, frozen=True):
    elapsed_seconds: float = Field(ge=0)
    state: TubeState


class DevicePathTrace(TubeValue, frozen=True):
    response_model: Literal["cluster-device-v1", "availability-limited-v1"] = (
        "cluster-device-v1"
    )
    interventions: tuple[CapabilityIntervention, ...] = ()
    step_seconds: float = Field(gt=0)
    duration_seconds: float = Field(gt=0)
    samples: tuple[DevicePathSample, ...]
    minimum_energy_mwh: float
    maximum_energy_mwh: float
    zero_crossing_seconds: float | None = None
    endpoint_energy_error_mwh: float = Field(ge=0)

    @model_validator(mode="after")
    def clock(self) -> "DevicePathTrace":
        if (
            len(self.samples) < 2
            or self.samples[0].elapsed_seconds != 0
            or self.samples[-1].elapsed_seconds != self.duration_seconds
            or any(
                a.elapsed_seconds >= b.elapsed_seconds
                for a, b in zip(self.samples, self.samples[1:])
            )
            or self.minimum_energy_mwh > self.maximum_energy_mwh
            or self.zero_crossing_seconds is not None
            and not 0 < self.zero_crossing_seconds < self.duration_seconds
        ):
            raise ValueError("invalid sampled path clock or extrema")
        return self


class MultiDevicePathSample(TubeValue, frozen=True):
    elapsed_seconds: float = Field(ge=0)
    state: MultiDeviceState


class StoragePathEvidence(TubeValue, frozen=True):
    minimum_energy_mwh: float
    maximum_energy_mwh: float
    zero_crossing_seconds: float | None = None
    endpoint_energy_error_mwh: float = Field(ge=0)


class MultiDevicePathTrace(TubeValue, frozen=True):
    response_model: Literal["unified-multi-device-v1", "availability-limited-v1"] = (
        "unified-multi-device-v1"
    )
    interventions: tuple[CapabilityIntervention, ...] = ()
    step_seconds: float = Field(gt=0)
    duration_seconds: float = Field(gt=0)
    samples: tuple[MultiDevicePathSample, ...]
    storage: dict[str, StoragePathEvidence]

    @model_validator(mode="after")
    def clock(self) -> "MultiDevicePathTrace":
        if (
            len(self.samples) < 2
            or self.samples[0].elapsed_seconds != 0
            or self.samples[-1].elapsed_seconds != self.duration_seconds
            or any(
                a.elapsed_seconds >= b.elapsed_seconds
                for a, b in zip(self.samples, self.samples[1:])
            )
            or any(
                s.state.storage_energy_mwh.keys() != self.storage.keys()
                for s in self.samples
            )
            or any(
                e.minimum_energy_mwh > e.maximum_energy_mwh
                or e.zero_crossing_seconds is not None
                and not 0 < e.zero_crossing_seconds < self.duration_seconds
                for e in self.storage.values()
            )
        ):
            raise ValueError("invalid sampled path clock, storage axes or extrema")
        return self


DeviceSample = DevicePathSample | MultiDevicePathSample
DeviceTrace = DevicePathTrace | MultiDevicePathTrace


class PathRefinement(TubeValue, frozen=True):
    traces: tuple[DevicePathTrace, ...]
    maximum_common_power_error_mw: float = Field(ge=0)
    maximum_common_reactive_error_mvar: float = Field(ge=0)
    maximum_common_energy_error_mwh: float = Field(ge=0)


class MultiDevicePathRefinement(TubeValue, frozen=True):
    traces: tuple[MultiDevicePathTrace, ...]
    maximum_common_power_error_mw: float = Field(ge=0)
    maximum_common_reactive_error_mvar: float = Field(ge=0)
    maximum_common_energy_error_mwh: float = Field(ge=0)

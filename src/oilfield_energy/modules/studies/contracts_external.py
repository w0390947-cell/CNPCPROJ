"""Versioned native-second environmental inputs, separate from control clocks."""

from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, model_validator

from oilfield_energy.modules.resources.contracts import TubeValue


def _integer_seconds(value: object) -> int:
    if type(value) is not int:
        raise ValueError("sampling step must be an integer number of seconds")
    return value


SamplingStepSeconds = Annotated[Literal[1, 5, 10], BeforeValidator(_integer_seconds)]


class DisturbanceSettings(TubeValue, frozen=True):
    """Parameters of the execution-time disturbance, separate from case forecast seeds."""
    seed: int = Field(default=20261110, ge=0)
    correlation_seconds: int = Field(default=30, ge=1)
    load_fraction: float = Field(default=0.002, ge=0, le=0.2)
    renewable_fraction: float = Field(default=0.01, ge=0, le=0.5)


class SecondInputPolicy(DisturbanceSettings, frozen=True):
    version: Literal["native-second-input-v1"] = "native-second-input-v1"
    step_seconds: SamplingStepSeconds = Field(default=1, exclude_if=lambda step: step == 1)
    common_fraction: float = Field(default=0.4, ge=0, le=1)
    source: str = "Synthetic research sensitivity parameters; not field calibrated"


ExecutionTarget = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_.:\-]{0,95}$")]
RANDOM_CHANNELS = ("load_fraction", "wind_fraction", "pv_fraction")


class ExecutionEventWindow(TubeValue, frozen=True):
    """A window on the elapsed execution clock of the saved case."""

    event_id: str = Field(min_length=1, max_length=48)
    target: ExecutionTarget
    start_second: int = Field(ge=0, lt=86400)
    end_second: int = Field(gt=0, le=86400)

    @model_validator(mode="after")
    def validate_window(self) -> "ExecutionEventWindow":
        if self.start_second >= self.end_second:
            raise ValueError("执行事件的结束秒须晚于开始秒")
        return self


class RenewableExecutionEvent(ExecutionEventWindow, frozen=True):
    event_type: Literal["wind_surge", "pv_surge", "wind_drop", "pv_drop"]
    device_id: ExecutionTarget | None = None
    magnitude: float = Field(ge=0, le=5)

    @property
    def resource_kind(self) -> Literal["wind", "pv"]:
        return "wind" if self.event_type in ("wind_surge", "wind_drop") else "pv"

    @model_validator(mode="after")
    def validate_magnitude(self) -> "RenewableExecutionEvent":
        if self.event_type in ("wind_surge", "pv_surge") and self.magnitude < 1:
            raise ValueError("突增倍数须在 1 至 5 之间")
        if self.event_type in ("wind_drop", "pv_drop") and self.magnitude > 1:
            raise ValueError("突降倍数须在 0 至 1 之间")
        return self


class RandomExecutionEvent(ExecutionEventWindow, frozen=True):
    event_type: Literal["random_disturbance"]
    seed: int = Field(default=20261110, ge=0)
    correlation_seconds: int = Field(default=30, ge=1)
    load_fraction: float | None = Field(default=None, ge=0, le=0.2)
    wind_fraction: float | None = Field(default=None, ge=0, le=0.5)
    pv_fraction: float | None = Field(default=None, ge=0, le=0.5)

    def amplitudes(self) -> dict[str, float]:
        return {
            channel: value for channel in RANDOM_CHANNELS
            if (value := getattr(self, channel)) is not None
        }

    @model_validator(mode="after")
    def validate_channels(self) -> "RandomExecutionEvent":
        if not self.amplitudes():
            raise ValueError("随机扰动至少须配置负荷、风电或光伏中的一项")
        return self


ExecutionEvent = Annotated[
    RenewableExecutionEvent | RandomExecutionEvent, Field(discriminator="event_type")
]


class ExternalLoad(TubeValue, frozen=True):
    load_p_mw: tuple[float, ...]
    load_q_mvar: tuple[float, ...]


class ExternalSample(ExternalLoad, frozen=True):
    available_mw: tuple[float, ...]


class ExternalCycle(TubeValue, frozen=True):
    version: Literal["external-cycle-v1", "external-cycle-v2"] = "external-cycle-v1"
    start_second: int = Field(ge=0)
    bus_ids: tuple[str, ...]
    resource_ids: tuple[str, ...]
    policy: SecondInputPolicy
    source: Literal["native_recipe", "captured_profile_with_native_variation"]
    source_sha256: str
    samples: tuple[ExternalSample, ...]
    # Left limit at the exact closing second when load jumps. The regular
    # sample at that second is also the next minute's opening observation.
    closing_load: ExternalLoad | None = Field(default=None, exclude_if=lambda value: value is None)
    event_ids: tuple[str, ...] = Field(default=(), exclude_if=lambda value: not value)

    @property
    def trace_version(self) -> Literal["external-subcycle-v2", "external-subcycle-v3"]:
        return "external-subcycle-v2" if self.policy.step_seconds == 1 else "external-subcycle-v3"

    @property
    def disturbance(self) -> Literal["native_second_linear", "sampled_linear"]:
        return "native_second_linear" if self.policy.step_seconds == 1 else "sampled_linear"

    @model_validator(mode="after")
    def axes(self) -> "ExternalCycle":
        if (
            len(self.samples) != 60 // self.policy.step_seconds + 1
            or (self.version == "external-cycle-v1") != (self.policy.step_seconds == 1)
            or len(set(self.bus_ids)) != len(self.bus_ids)
            or len(set(self.resource_ids)) != len(self.resource_ids)
            or self.closing_load is not None and (
                len(self.closing_load.load_p_mw) != len(self.bus_ids)
                or len(self.closing_load.load_q_mvar) != len(self.bus_ids)
                or any(v < 0 for v in self.closing_load.load_p_mw)
            )
            or any(
                len(s.load_p_mw) != len(self.bus_ids)
                or len(s.load_q_mvar) != len(self.bus_ids)
                or len(s.available_mw) != len(self.resource_ids)
                or any(v < 0 for v in s.load_p_mw + s.available_mw)
                for s in self.samples
            )
        ):
            raise ValueError(
                "external cycle requires samples aligned with its declared subcycle step"
            )
        return self

"""Device state and linear-path response contracts owned by resources."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from oilfield_energy.kernel.intervals import Interval


class TubeValue(BaseModel, frozen=True):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


InitialSource = Literal["measured", "specified", "computed", "equipment"]


class InitialSources(TubeValue, frozen=True):
    p_mw: InitialSource
    q_mvar: InitialSource


class StartupAssessment(TubeValue, frozen=True):
    sources: dict[str, InitialSources]
    proposal_method: str = ""
    search_settings: dict[str, float] = {}
    certified: bool
    reason: str = ""
    pcc_mw: Interval | None = None
    pcc_mvar: Interval | None = None


class TubeResource(TubeValue, frozen=True):
    resource_id: str = Field(min_length=1)
    bus: str = Field(min_length=1)
    kind: Literal["wind", "pv", "storage", "svg"]
    p: Interval
    q: Interval
    s_mva: float = Field(gt=0)
    q_over_p: float | None = Field(default=None, ge=0)
    alpha_p: float = Field(gt=0, le=1)
    ramp_p_mw: float = Field(ge=0)
    endpoint_p_max_mw: float | None = Field(default=None, ge=0, exclude_if=lambda value: value is None)


class TubeDeviceModel(TubeValue, frozen=True):
    version: Literal["unified-device-v1", "cluster-device-v1"] = "cluster-device-v1"
    resources: tuple[TubeResource, ...]
    alpha_q: float = Field(gt=0, le=1)
    aggregate_q_ramp_mvar: float = Field(ge=0)
    step_minutes: float = Field(gt=0)
    energy_mwh: Interval
    eta_charge: float = Field(gt=0, le=1)
    eta_discharge: float = Field(gt=0, le=1)
    context_id: str = Field(min_length=1)
    settling_resolution: float = Field(default=0.0001, gt=0, le=0.001)

    @model_validator(mode="after")
    def identities(self) -> "TubeDeviceModel":
        ids = [r.resource_id for r in self.resources]
        storage = [r for r in self.resources if r.kind == "storage"]
        if (
            len(ids) != len(set(ids))
            or len(storage) != 1
            or (self.version == "unified-device-v1" and storage[0].alpha_p != 1)
        ):
            raise ValueError(
                "tube requires unique resource IDs and one PCS with its declared dynamics"
            )
        return self


class TubeState(TubeValue, frozen=True):
    p_mw: tuple[float, ...]
    q_mvar: tuple[float, ...]
    energy_mwh: float


class TubeBox(TubeValue, frozen=True):
    p_mw: tuple[Interval, ...]
    q_mvar: tuple[Interval, ...]
    energy_mwh: Interval


class TubeCommand(TubeValue, frozen=True):
    p_mw: tuple[float, ...]
    q_mvar: tuple[float, ...]


class TubeTransition(TubeValue, frozen=True):
    initial: TubeBox
    command: TubeCommand
    endpoint: TubeBox
    path: TubeBox


class TubeStorage(TubeValue, frozen=True):
    resource_id: str = Field(min_length=1)
    energy_mwh: Interval
    eta_charge: float = Field(gt=0, le=1)
    eta_discharge: float = Field(gt=0, le=1)


class MultiDeviceModel(TubeValue, frozen=True):
    """Minute response with an explicit energy axis, including an empty axis."""

    version: Literal["unified-multi-device-v1"] = "unified-multi-device-v1"
    resources: tuple[TubeResource, ...]
    alpha_q: float = Field(gt=0, le=1)
    aggregate_q_ramp_mvar: float = Field(ge=0)
    step_minutes: float = Field(gt=0)
    storages: tuple[TubeStorage, ...]
    context_id: str = Field(min_length=1)
    settling_resolution: float = Field(default=0.0001, gt=0, le=0.001)

    @model_validator(mode="after")
    def identities(self) -> "MultiDeviceModel":
        ids = {r.resource_id for r in self.resources}
        expected = {r.resource_id for r in self.resources if r.kind == "storage"}
        actual = {r.resource_id for r in self.storages}
        if (
            len(ids) != len(self.resources)
            or len(actual) != len(self.storages)
            or actual != expected
        ):
            raise ValueError(
                "resource IDs must be unique and storage parameters must match the storage IDs"
            )
        return self


class MultiDeviceState(TubeValue, frozen=True):
    p_mw: tuple[float, ...]
    q_mvar: tuple[float, ...]
    storage_energy_mwh: dict[str, float]


class MultiDeviceBox(TubeValue, frozen=True):
    p_mw: tuple[Interval, ...]
    q_mvar: tuple[Interval, ...]
    storage_energy_mwh: dict[str, Interval]


class MultiDeviceTransition(TubeValue, frozen=True):
    initial: MultiDeviceBox
    command: TubeCommand
    endpoint: MultiDeviceBox
    path: MultiDeviceBox


DeviceModel = TubeDeviceModel | MultiDeviceModel
DeviceState = TubeState | MultiDeviceState
DeviceBox = TubeBox | MultiDeviceBox
DeviceTransition = TubeTransition | MultiDeviceTransition

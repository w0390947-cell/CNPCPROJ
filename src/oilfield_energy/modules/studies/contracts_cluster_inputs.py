"""Recorded reference inputs for displaying a cluster run."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class StudyValue(BaseModel, frozen=True):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class ClusterInputBranch(StudyValue, frozen=True):
    name: str
    parent: str
    child: str
    r_pu: float
    x_pu: float
    s_max_mva: float
    tap_ratio: float


class ClusterInputRegion(StudyValue, frozen=True):
    name: str
    buses: tuple[str, ...]
    branches: tuple[ClusterInputBranch, ...]
    initial_energy_mwh: float
    minimum_energy_mwh: float
    maximum_energy_mwh: float
    storage_power_mw: float
    eta_charge: float
    eta_discharge: float
    load_p_mw: dict[str, tuple[float, ...]]
    load_q_mvar: dict[str, tuple[float, ...]]
    wind_available_mw: dict[str, tuple[float, ...]]
    pv_available_mw: dict[str, tuple[float, ...]]
    initial_p_mw: dict[str, float]
    initial_q_mvar: dict[str, float]


class ClusterTimeSeriesPoint(StudyValue, frozen=True):
    time_hour: float
    aggregate_load_mw: float
    aggregate_renewable_mw: float
    aggregate_import_mw: float
    aggregate_q_mvar: float
    import_limit_mw: float
    regional_import_mw: dict[str, float]


class ClusterRunInputs(StudyValue, frozen=True):
    start: datetime | None = None
    dataset_sha256: str | None = None
    duration_minutes: float = Field(gt=0)
    interval_minutes: float = Field(gt=0)
    price_cny_per_mwh: tuple[float, ...]
    cluster_limit_mw: float
    planning_pf_min: float
    regions: tuple[ClusterInputRegion, ...]

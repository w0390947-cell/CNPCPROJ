"""Saved input and evidence for a four-period, constant-injection research study."""

from typing import Annotated, Literal, cast

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    JsonValue,
    model_validator,
)

from .contracts_inventory import InventoryNode, NetworkResearchCase

Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
CaseId = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
Positive = Annotated[FiniteFloat, Field(gt=0)]
Nonnegative = Annotated[FiniteFloat, Field(ge=0)]
Profiles = Annotated[tuple[tuple[FiniteFloat, ...], ...], Field(min_length=4, max_length=4)]
Values = Annotated[tuple[FiniteFloat, ...], Field(min_length=4, max_length=4)]


class HourRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class HourStorage(HourRecord):
    id: str
    name: str
    bus: str
    power_mw: Positive
    capacity_mwh: Positive
    initial_mwh: Positive
    minimum_mwh: Nonnegative
    eta_charge: Annotated[Positive, Field(le=1)]
    eta_discharge: Annotated[Positive, Field(le=1)]


class HourRenewable(HourRecord):
    id: str
    name: str
    bus: str
    available_mw: Annotated[tuple[Nonnegative, ...], Field(min_length=4, max_length=4)]


class HourStudyInput(HourRecord):
    schema_version: Literal["research-hour-v1"]
    source_case_id: CaseId
    source_input_sha256: Digest
    source_pack_sha256: Digest
    start: AwareDatetime
    step_minutes: Literal[15]
    periods: Literal[4]
    network: dict[str, JsonValue]
    excluded_nodes: tuple[InventoryNode, ...]
    storage: Annotated[tuple[HourStorage, ...], Field(min_length=1, max_length=64)]
    wind: tuple[HourRenewable, ...]
    pv: tuple[HourRenewable, ...]
    p_load_mw: Profiles
    q_load_mvar: Profiles
    measured: dict[str, tuple[FiniteFloat, FiniteFloat]]
    assumptions: dict[str, str]
    purchase_price: Annotated[tuple[Positive, ...], Field(min_length=4, max_length=4)]
    pcc_max_mw: Positive
    min_power_factor: Annotated[Positive, Field(le=1)]
    min_voltage_pu: Positive
    max_voltage_pu: Positive
    storage_throughput_cny_per_mwh: Nonnegative
    solver_seconds: Annotated[Positive, Field(le=120)]


class HourFlow(HourRecord):
    pcc_p_mw: FiniteFloat
    pcc_q_mvar: FiniteFloat
    loss_mw: FiniteFloat
    maximum_residual_pu: FiniteFloat
    voltage_pu: dict[str, FiniteFloat]
    loading_pu: dict[str, FiniteFloat]
    constraints_passed: bool


class HourStorageSchedule(HourRecord):
    id: str
    name: str
    bus: str
    initial_mwh: FiniteFloat
    charge_mw: Values
    discharge_mw: Values
    end_mwh: Values


class HourStudyResult(HourRecord):
    schema_version: Literal["research-hour-result-v2"]
    case_id: CaseId
    source_input_sha256: Digest
    study_input_sha256: Digest
    code_sha256: Digest
    runtime_versions: dict[str, str]
    start: AwareDatetime
    step_minutes: Literal[15]
    dispatched_flow: Annotated[tuple[HourFlow, ...], Field(min_length=4, max_length=4)]
    solver_status: str
    relative_gap: Nonnegative
    objective_cny: FiniteFloat
    ac_validated_cost_cny: FiniteFloat
    maximum_pcc_difference_mva: Nonnegative
    storage: tuple[HourStorageSchedule, ...]
    renewable_mw: dict[str, Values]
    wind_mw: Values
    pv_mw: Values
    assumptions: dict[str, str]
    passed: bool

    @model_validator(mode="before")
    @classmethod
    def read_archived_comparison(cls, value: object) -> object:
        if isinstance(value, dict):
            fields = cast(dict[object, object], value)
            if fields.get("schema_version") == "research-hour-result-v1":
                result = {key: item for key, item in fields.items() if key != "baseline_flow"}
                result["schema_version"] = "research-hour-result-v2"
                return result
            return fields
        return value


class HourCaseOption(HourRecord):
    case_id: CaseId
    title: str
    input_sha256: Digest
    start: AwareDatetime
    intervals: Literal[4] = 4
    interval_minutes: Literal[15] = 15
    regions: tuple[str, ...]


class HourRunSelection(HourRecord):
    input_sha256: Digest


class FrozenHourRun(HourRecord):
    research_version: Literal[2] = 2
    request: dict[str, JsonValue]
    study_json: str
    study_input_sha256: Digest
    code_sha256: Digest
    runtime_versions: dict[str, str]


class HourRunInput(HourRecord):
    simulation_id: CaseId
    name: str
    study_input_sha256: Digest
    study: HourStudyInput
    active_branch_ids: tuple[str, ...]


class FrozenFleetRun(HourRecord):
    research_version: Literal[3] = 3
    case_id: Annotated[str, Field(pattern=r"^(?:[a-f0-9]{32}|[a-f0-9]{64})$")]
    revision: Digest
    selected_revision: Digest | None = Field(default=None, exclude_if=lambda value: value is None)
    case: NetworkResearchCase
    request: dict[str, JsonValue]
    experiment: dict[str, JsonValue] = Field(
        default_factory=dict, json_schema_extra={"deprecated": True}
    )
    parent_run_id: CaseId | None = None
    pcc_target: tuple[FiniteFloat, FiniteFloat] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    profile_json: str
    profile_sha256: Digest
    code_sha256: Digest
    runtime_versions: dict[str, str]

"""Observed quantities from a time-stepped run under local operating rules."""

from typing import Literal

from pydantic import BaseModel, Field, model_validator

from .contracts_local_pv import LocalPvDecision


class SvgPowerFactorEvidence(BaseModel, frozen=True):
    target: float
    meter: str | None
    meter_source: Literal["transformer", "equivalent", "unavailable"]
    meter_p_mw: float | None
    meter_q_mvar: float | None
    power_factor: float | None
    output_mvar: float
    status: Literal["met", "limited", "not_met", "unmeasured", "no_load"]


class OperatingMinute(BaseModel, frozen=True):
    decision: LocalPvDecision
    load_mw: float
    pcc_mw: float
    pv_available_mw: float
    pv_used_mw: float
    wind_mw: float
    svg_mvar: float
    svg_power_factor: dict[str, SvgPowerFactorEvidence] = Field(
        default_factory=dict, exclude_if=lambda values: not values
    )
    storage_mwh: dict[str, float]
    storage_target_mw: dict[str, float] = Field(
        default_factory=dict, exclude_if=lambda values: not values
    )
    device_p_mw: dict[str, float]
    device_q_mvar: dict[str, float]
    purchased_mwh: float
    purchase_cost_cny: float
    throughput_cost_cny: float
    loss_mwh: float
    min_voltage_pu: float
    max_voltage_pu: float
    max_loading_pu: float
    min_pf: float
    violations: tuple[str, ...]


class OperatingPccLimits(BaseModel, frozen=True):
    max_import_mw: float
    min_power_factor: float


class RegionalOperatingLimits(OperatingPccLimits, frozen=True):
    min_import_mw: float
    min_voltage_pu: float
    max_voltage_pu: float


class OperatingEvidence(BaseModel, frozen=True):
    start: str
    requested_minutes: int = Field(gt=0)
    sample_seconds: int
    assumptions: dict[str, dict[str, str]]
    regions: dict[str, list[OperatingMinute]]
    peak_import_mw: float | None
    minimum_pf: float | None
    joint_violation_minutes: list[int]
    failure: str | None
    limits_by_region: dict[str, RegionalOperatingLimits] = Field(
        default_factory=dict, exclude_if=lambda values: not values
    )
    cluster_pcc_limits: OperatingPccLimits | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def synchronous_clock(self):
        lengths = {len(rows) for rows in self.regions.values()}
        if len(lengths) != 1 or self.regions.keys() != self.assumptions.keys():
            raise ValueError("各区域的运行记录和声明须覆盖同一时钟与成员")
        if self.limits_by_region and self.limits_by_region.keys() != self.regions.keys():
            raise ValueError("现行运行限值须覆盖运行记录的全部成员")
        completed = lengths.pop()
        if completed > self.requested_minutes or (
            completed < self.requested_minutes
        ) != bool(self.failure):
            raise ValueError("运行记录的长度与结束原因不符")
        return self

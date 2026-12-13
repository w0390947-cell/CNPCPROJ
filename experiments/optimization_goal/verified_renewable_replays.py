"""Read complete, nonoverlapping native renewable correction evidence."""

import json
from dataclasses import dataclass
from hashlib import sha256
from math import isclose
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from oilfield_energy.modules.resources.contracts import TubeCommand


class ArchivedRenewableCorrection(BaseModel):
    model_config = ConfigDict(frozen=True, allow_inf_nan=False)

    resource_ids: tuple[str, ...]
    seconds: tuple[int, ...]
    additions_at_knots_mw: tuple[tuple[float, ...], ...]
    commands: tuple[TubeCommand, ...]

    @model_validator(mode="after")
    def bound_clock_and_axes(self) -> "ArchivedRenewableCorrection":
        if (
            not self.resource_ids
            or len(set(self.resource_ids)) != len(self.resource_ids)
            or len(self.seconds) < 3
            or self.seconds[0] < 0
            or self.seconds[-1] not in (60, 120)
            or (self.seconds[-1] == 120 and 60 not in self.seconds)
            or any(
                a >= b for a, b in zip(self.seconds[:-1], self.seconds[1:], strict=True)
            )
            or len(self.additions_at_knots_mw) != len(self.seconds)
            or len(self.commands) != len(self.seconds) - 1
            or any(
                len(row) != len(self.resource_ids) for row in self.additions_at_knots_mw
            )
            or any(
                len(row.p_mw) != len(self.resource_ids)
                or len(row.q_mvar) != len(self.resource_ids)
                for row in self.commands
            )
            or any((*self.additions_at_knots_mw[0], *self.additions_at_knots_mw[-1]))
        ):
            raise ValueError(
                "correction must cover ordered renewable axes and restore its terminal state"
            )
        return self


class VerifiedRenewablePacket(BaseModel):
    model_config = ConfigDict(frozen=True, allow_inf_nan=False)

    minute: int
    certified_intervals: Literal[60, 120]
    failure: None = None
    point_purchase_reduction_mwh: float
    reference_purchase_mwh: float | None = Field(default=None, ge=0)
    corrected_purchase_mwh: float | None = Field(default=None, ge=0)
    receiving_lower_mw: dict[str, float]
    correction: ArchivedRenewableCorrection | None

    @model_validator(mode="after")
    def reconcile_observed_purchase(self) -> "VerifiedRenewablePacket":
        reference, corrected = self.reference_purchase_mwh, self.corrected_purchase_mwh
        if (reference is None) != (corrected is None):
            raise ValueError("verified packet requires both observed purchase totals")
        if (
            reference is not None
            and corrected is not None
            and not isclose(
                reference - corrected,
                self.point_purchase_reduction_mwh,
                rel_tol=0,
                abs_tol=1e-10,
            )
        ):
            raise ValueError("verified packet purchase totals do not reconcile")
        return self


@dataclass(frozen=True)
class VerifiedRenewableDay:
    packets: tuple[VerifiedRenewablePacket, ...]
    packet_minutes: int
    receiving_lower_mw: dict[str, float]
    replay_sha256: dict[str, str]

    @property
    def minute_count(self) -> int:
        return len(self.packets) * self.packet_minutes


class SavedForecastAdmission(BaseModel):
    model_config = ConfigDict(frozen=True, allow_inf_nan=False)

    certified_intervals: int = Field(gt=0)
    ac_requests: int = Field(gt=0)
    receiving_lower_mw: dict[str, float]


class SavedFeedbackDecisions(BaseModel):
    model_config = ConfigDict(frozen=True, allow_inf_nan=False)

    adopted_seconds: tuple[int, ...] = ()
    admitted_forecast_ac: dict[int, SavedForecastAdmission]
    feedback_elapsed_seconds: dict[int, float]

    def verify(
        self,
        width: int,
        stage_deadlines: dict[int, int],
        feeders: set[str],
        correction_present: bool,
    ) -> None:
        if (
            tuple(sorted(set(self.adopted_seconds))) != self.adopted_seconds
            or set(self.adopted_seconds) != self.admitted_forecast_ac.keys()
            or bool(self.adopted_seconds) != correction_present
        ):
            raise ValueError("replay adoption does not match its forecast AC decisions")
        for second, proof in self.admitted_forecast_ac.items():
            if (
                second not in stage_deadlines
                or not 0 <= second < width * 60
                or proof.certified_intervals != width * 60 - second
                or proof.receiving_lower_mw.keys() != feeders
                or min(proof.receiving_lower_mw.values()) <= 0.0
            ):
                raise ValueError(
                    "forecast AC decision does not prove the remaining receiving path"
                )
            if second:
                elapsed = self.feedback_elapsed_seconds.get(second)
                deadline = stage_deadlines[second]
                if elapsed is None or not 0.0 <= elapsed <= deadline or deadline <= 0:
                    raise ValueError(
                        "archived forecast AC decision exceeded its deadline"
                    )


def load_verified_renewable_day(
    paths: tuple[Path, ...],
    *,
    plan_sha256: str,
    case_sha256: str,
    count: int,
    request_sha256: str | None = None,
) -> VerifiedRenewableDay:
    recorded: dict[int, VerifiedRenewablePacket] = {}
    branch_minimum: dict[str, float] = {}
    sources: dict[str, str] = {}
    binding_names = (
        "request_sha256",
        "code_sha256",
        "model_sha256",
        "segmented_model_sha256",
        "experiment_sha256",
        "observe_second",
        "initial_feedback_delay_seconds",
        "initial_command_second",
        "pre_observation_plan",
        "knots_seconds",
        "refresh_seconds",
        "feedback_delay_seconds",
        "feedback_deadline_enforced",
        "forecast_admission_sha256",
        "forecast_bounds_sha256",
        "downstream_loss_bounds",
        "loss_cap_limit",
        "ac_group_seconds",
        "receiving_margin_mw",
        "verified_command_limit",
        "allow_redistribution",
    )
    binding: tuple[object, ...] | None = None
    packet_minutes = 1
    for path in paths:
        raw = path.read_bytes()
        data = json.loads(raw)
        width: int = data.get("packet_minutes", 1)
        candidate_binding = (width, *(data.get(name) for name in binding_names))
        if (
            data["case_sha256"] != case_sha256
            or data["plan_sha256"] != plan_sha256
            or request_sha256 is not None
            and data["request_sha256"] != request_sha256
            or type(width) is not int
            or width not in (1, 2)
            or binding is not None
            and binding != candidate_binding
            or path.name in sources
        ):
            raise ValueError(
                "replay does not bind the same case, retained plan and controls"
            )
        binding = candidate_binding
        packet_minutes = width
        sources[path.name] = sha256(raw).hexdigest()
        knots = data.get("knots_seconds")
        guarded = data.get("forecast_admission_sha256") is not None
        if guarded and (
            width != 2 or data.get("feedback_deadline_enforced") is not True
        ):
            raise ValueError(
                "guarded forecast evidence requires the two-minute feedback clock"
            )
        decision_rows = (
            {item["minute"]: item for item in data["minutes"]} if guarded else {}
        )
        stage_deadlines: dict[int, int] = {}
        if guarded:
            initial: int = data["initial_command_second"]
            initial_delay: int = data["initial_feedback_delay_seconds"]
            refresh_seconds: tuple[int, ...] = tuple(data["refresh_seconds"])
            refresh_delay: int = data["feedback_delay_seconds"]
            stage_deadlines = {second: refresh_delay for second in refresh_seconds}
            stage_deadlines.update({0: 0, initial: initial_delay})
        for value in data["verified"]:
            row = VerifiedRenewablePacket.model_validate(value)
            if row.minute in recorded:
                raise ValueError(
                    f"duplicate native AC evidence for minute {row.minute}"
                )
            if row.certified_intervals != 60 * packet_minutes or (
                row.correction is not None
                and row.correction.seconds[-1] != row.certified_intervals
            ):
                raise ValueError(
                    f"minute {row.minute} does not cover its declared packet"
                )
            if row.correction is not None and (
                knots is not None
                and row.correction.seconds != tuple(knots)
                or row.correction.seconds[0] == 0
                and data.get("pre_observation_plan") is not True
            ):
                raise ValueError(
                    f"minute {row.minute} differs from its declared correction clock"
                )
            bounds = row.receiving_lower_mw
            if not bounds or (
                branch_minimum and bounds.keys() != branch_minimum.keys()
            ):
                raise ValueError(
                    f"minute {row.minute} does not cover the same incoming branches"
                )
            if guarded:
                evidence = decision_rows.get(row.minute)
                if evidence is None:
                    raise ValueError(
                        "guarded replay lacks its forecast AC decision record"
                    )
                retained = SavedForecastAdmission.model_validate(
                    evidence["retained_forecast_ac"]
                )
                if (
                    retained.certified_intervals != width * 60
                    or retained.receiving_lower_mw.keys() != bounds.keys()
                    or min(retained.receiving_lower_mw.values()) <= 0.0
                ):
                    raise ValueError(
                        "guarded replay lacks a valid retained forecast witness"
                    )
                key = (
                    "nameplate_command"
                    if data["verified_command_limit"] == "nameplate"
                    else "firm_command"
                )
                admitted = SavedFeedbackDecisions.model_validate(evidence[key])
                admitted.verify(
                    width, stage_deadlines, set(bounds), row.correction is not None
                )
            for branch, minimum in bounds.items():
                branch_minimum[branch] = min(
                    branch_minimum.get(branch, minimum), minimum
                )
            recorded[row.minute] = row

    starts = range(0, count, packet_minutes)
    if (
        count % packet_minutes
        or set(recorded) != set(starts)
        or not branch_minimum
        or min(branch_minimum.values()) < 0
    ):
        raise ValueError(
            "replay must cover the entire day and prove receiving direction"
        )
    return VerifiedRenewableDay(
        tuple(recorded[minute] for minute in starts),
        packet_minutes,
        branch_minimum,
        sources,
    )

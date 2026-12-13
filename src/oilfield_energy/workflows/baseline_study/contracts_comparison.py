# pyright: strict
"""Explicit comparison provenance, separate from immutable execution records."""

import json
from hashlib import sha256
from typing import Literal

from pydantic import Field, JsonValue, model_validator

from .contracts_experiment import ExperimentValue, Profile


class StudyComparison(ExperimentValue):
    """Prepared alongside an input, never inferred from its run-name spelling.

    The preparation adapter owns verification of the planner digest. The common
    planner digest removes only the two declared ablation selectors.
    """

    version: Literal["study-comparison-v1"] = "study-comparison-v1"
    case_id: str = Field(min_length=1)
    input_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    profile: Profile
    coordination_ablation: Literal["full", "A3", "A4"] = "full"
    candidate_configuration_sha256: str
    common_planner_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    planner_settings_json: str | None = None
    planner_context: str = ""

    @model_validator(mode="after")
    def planner_binding(self) -> "StudyComparison":
        if self.planner_settings_json is None:
            if (
                self.candidate_configuration_sha256
                or self.planner_context
                or self.coordination_ablation != "full"
                or self.common_planner_sha256 != sha256(b"").hexdigest()
            ):
                raise ValueError(
                    "configured planner comparison requires its original digest payload"
                )
            return self
        settings: JsonValue = json.loads(self.planner_settings_json)
        if not isinstance(settings, dict):
            raise ValueError("planner settings must be a JSON object")
        if (
            settings.get("profile", "full") != self.profile
            or settings.get("coordination_ablation", "full")
            != self.coordination_ablation
            or sha256(
                (self.planner_settings_json + self.planner_context).encode()
            ).hexdigest()
            != self.candidate_configuration_sha256
        ):
            raise ValueError(
                "comparison selectors differ from bound planner configuration"
            )
        settings.pop("profile", None)
        settings.pop("coordination_ablation", None)
        expected = sha256(
            (
                json.dumps(
                    settings, sort_keys=True, separators=(",", ":"), allow_nan=False
                )
                + self.planner_context
            ).encode()
        ).hexdigest()
        if self.common_planner_sha256 != expected:
            raise ValueError("common planner digest does not match bound settings")
        return self


class ComparisonIdentity(ExperimentValue):
    version: Literal["comparison-identity-v1"] = "comparison-identity-v1"
    case_id: str
    variant: str
    common_input_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    comparison_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class PairedComparisonSource(ExperimentValue):
    case_id: str
    seed: int
    common_input_sha256: str
    left_metrics_sha256: str
    right_metrics_sha256: str

"""Frozen, versioned research submission for joint multi-device execution."""

from typing import Annotated, Literal

from pydantic import Field, JsonValue, model_validator

from .contracts_fleet import ProfileValue
from .contracts_hour import CaseId, Digest
from .contracts_inventory import NetworkResearchCase


FleetCaseId = Annotated[str, Field(pattern=r"^(?:[a-f0-9]{32}|[a-f0-9]{64})$")]


class FrozenClusterFleetRun(ProfileValue, frozen=True):
    research_version: Literal[4] = 4
    case_id: FleetCaseId
    revision: Digest
    selected_revision: Digest | None = Field(default=None, exclude_if=lambda value: value is None)
    case: NetworkResearchCase
    member_inputs: tuple[NetworkResearchCase, ...]
    request: dict[str, JsonValue]
    experiment: dict[str, JsonValue] = Field(default_factory=dict, json_schema_extra={"deprecated": True})
    parent_run_id: CaseId | None = None
    code_sha256: Digest
    runtime_versions: dict[str, str]

    @model_validator(mode="after")
    def members(self) -> "FrozenClusterFleetRun":
        if (
            self.case.cluster_limits is None
            or len(self.member_inputs) != len(self.case.member_cases)
            or not self.case.region_profiles and any(
                member.fleet_profile is None or member.network.regions != [region]
                for member, region in zip(
                    self.member_inputs, self.case.network.regions, strict=True
                )
            )
        ):
            raise ValueError("frozen cluster members require aligned executable inputs")
        return self

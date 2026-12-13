"""Recorded inputs and replay verification for the fixed patent-two example."""
from typing import Literal

from pydantic import Field

from .contracts_cluster_inputs import ClusterInputBranch, ClusterInputRegion, StudyValue

Patent2Scenario = Literal["normal", "low_energy"]


class Patent2RunRequest(StudyValue, frozen=True):
    scenario: Patent2Scenario


class Patent2Branch(ClusterInputBranch, frozen=True):
    pass


class Patent2Region(ClusterInputRegion, frozen=True):
    branches: tuple[Patent2Branch, ...]


class Patent2Inputs(StudyValue, frozen=True):
    version: Literal["patent2-example-v1"] = "patent2-example-v1"
    scenario: Patent2Scenario
    duration_minutes: Literal[60] = 60
    source_start_minute: Literal[0] = 0
    price_cny_per_mwh: tuple[float, ...]
    cluster_limit_mw: float
    regions: tuple[Patent2Region, ...]
    input_sha256: str
    input_snapshot_json: str


class Patent2Evidence(StudyValue, frozen=True):
    inputs: Patent2Inputs
    replayed_minutes: int | None = Field(default=None, ge=0)
    replay_error: str = ""
    code_sha256: str
    code_snapshot_phase: Literal['before_run', 'after_run'] = 'after_run'

"""Read-only input description for the fixed single-grid demonstration."""
from pydantic import BaseModel, ConfigDict, Field

from oilfield_energy.modules.control.contracts import (
    PlantInputs,
)
from oilfield_energy.modules.resources.contracts import (
    TubeState,
)

from .contracts_unified import UnifiedDomain


class SingleExampleInputs(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    region: str
    total: int
    update_steps: int
    reference_time_hours: tuple[float, ...]
    dataset_sha256: str
    dataset_id: str | None = Field(default=None, exclude=True)
    dataset_revision: str | None = Field(default=None, exclude=True)
    execution_version: str | None = None
    input_basis: str | None = Field(default=None, exclude=True)
    domain: UnifiedDomain
    initial: TubeState
    input_forecast: PlantInputs | None = None

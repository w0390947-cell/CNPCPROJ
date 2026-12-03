"""Cost of observed single-grid execution on the declared sampling clock."""

from typing import Literal

from pydantic import Field, model_validator

from .contracts_domain import SingleValue


class ExecutionCharges(SingleValue, frozen=True):
    purchased_mwh: float = Field(ge=0)
    purchase_cost_cny: float
    throughput_cost_cny: float = Field(ge=0)

    @property
    def total_cny(self) -> float:
        return self.purchase_cost_cny + self.throughput_cost_cny


class ExecutionBill(SingleValue, frozen=True):
    version: Literal["single-execution-bill-v1"] = "single-execution-bill-v1"
    requested_minutes: int = Field(gt=0)
    completed_minutes: int = Field(ge=0)
    metered_minutes: int = Field(ge=0)
    metered_charges: ExecutionCharges | None
    full_period_cost_cny: float | None
    # Older v1 bills already contain the metered energy and its coverage.
    full_period_purchased_mwh: float | None = Field(
        default_factory=lambda data: (
            data["metered_charges"].purchased_mwh
            if data["metered_charges"] and data["metered_minutes"] == data["requested_minutes"]
            else None
        ),
        ge=0,
    )
    first_unmetered_minute: int | None = Field(default=None, ge=0)
    metering_issue: str | None = None
    comparison_input_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def coverage(self) -> "ExecutionBill":
        if not self.metered_minutes <= self.completed_minutes <= self.requested_minutes:
            raise ValueError("execution billing clocks disagree")
        if (self.metered_charges is not None) != (self.metered_minutes > 0):
            raise ValueError("charges require metered execution")
        missing = self.metered_minutes < self.completed_minutes
        if missing != bool(self.metering_issue) or missing != (
            self.first_unmetered_minute is not None
        ):
            raise ValueError("missing meter evidence requires a minute and reason")
        if (
            self.first_unmetered_minute is not None
            and self.first_unmetered_minute > self.metered_minutes
        ):
            raise ValueError("first meter gap is outside the observed prefix")
        full = self.metered_charges if self.metered_minutes == self.requested_minutes else None
        if self.full_period_cost_cny != (full.total_cny if full else None):
            raise ValueError("a full-period bill requires complete execution and metering")
        if self.full_period_purchased_mwh != (full.purchased_mwh if full else None):
            raise ValueError("full-period PCC import differs from the metered energy or coverage")
        return self

"""Native renewable forecast bounds and admission evidence."""

from dataclasses import dataclass
from typing import Literal

from pydantic import Field, model_validator

from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.contracts import (
    RENEWABLE_RESPONSE_TOLERANCE as RENEWABLE_RESPONSE_TOLERANCE,
)
from oilfield_energy.modules.resources.contracts import (
    MultiDevicePathTrace,
    RenewableHoldSchedule,
)

from .contracts_domain import SingleValue

PowerRows = tuple[tuple[PowerInterval, ...], ...]
ValueRows = tuple[tuple[float, ...], ...]
RENEWABLE_FEEDER_RECEIVING_RESERVE_MW = 0.004


@dataclass(frozen=True)
class PublishedMinuteBounds:
    active: PowerRows
    reactive: PowerRows
    available_lower_mw: ValueRows

    def tighten_loads(
        self, second: int, active: PowerRows, reactive: PowerRows
    ) -> "PublishedMinuteBounds":
        """Intersect only the part of the forecast covered by an observed suffix."""

        def intersect(old: PowerRows, new: PowerRows) -> PowerRows:
            return (
                *old[:second],
                *(
                    tuple(
                        PowerInterval(low=max(a.low, b.low), high=min(a.high, b.high))
                        for a, b in zip(prior, latest, strict=True)
                    )
                    for prior, latest in zip(old[second:], new, strict=True)
                ),
            )

        return PublishedMinuteBounds(
            intersect(self.active, active),
            intersect(self.reactive, reactive),
            self.available_lower_mw,
        )


@dataclass(frozen=True)
class ForecastAdmissionProof:
    certified_intervals: int
    ac_requests: int
    receiving_lower_mw: dict[int, float]


class RenewableRevisionSlot(SingleValue, frozen=True):
    observed_second: int = Field(ge=1, lt=119)
    release_second: int = Field(ge=2, lt=120)

    @model_validator(mode="after")
    def causal_clock(self) -> "RenewableRevisionSlot":
        if (
            self.observed_second >= self.release_second
            or self.observed_second % 60 == 0
            or self.observed_second // 60 != self.release_second // 60
        ):
            raise ValueError(
                "renewable feedback needs two visible observations and a later knot in one minute"
            )
        return self

    @property
    def budget_seconds(self) -> int:
        return self.release_second - self.observed_second


class RenewableMeasurementBasis(SingleValue, frozen=True):
    """Captured nominal load and renewable input in the installed bus and device order."""

    disturbance_start_second: int = Field(ge=0)
    bus_ids: tuple[str, ...]
    resource_ids: tuple[str, ...]
    active_mw: tuple[float, ...]
    reactive_mvar: tuple[float, ...]
    renewable_mw: tuple[float, ...]


class RenewablePacketProposal(SingleValue, frozen=True):
    """Opening schedule and the three published regimes of a finite simulation packet."""

    version: Literal["renewable-packet-proposal-v1"] = "renewable-packet-proposal-v1"
    schedule: RenewableHoldSchedule
    forecasts: tuple[PublishedMinuteBounds, PublishedMinuteBounds, PublishedMinuteBounds]
    revision_slots: tuple[RenewableRevisionSlot, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    measurement_bases: tuple[RenewableMeasurementBasis, RenewableMeasurementBasis] | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )

    @model_validator(mode="after")
    def revision_clock(self) -> "RenewablePacketProposal":
        releases = tuple(slot.release_second for slot in self.revision_slots)
        observations = tuple(slot.observed_second for slot in self.revision_slots)
        if (
            bool(releases) != (self.measurement_bases is not None)
            or releases != tuple(sorted(set(releases)))
            or not set(releases).issubset(self.schedule.seconds[:-1])
            or any(
                before > after
                for before, after in zip(releases[:-1], observations[1:], strict=True)
            )
        ):
            raise ValueError(
                "renewable revision slots must follow the admitted schedule without overlapping"
            )
        return self


class RenewablePacketAdmission(SingleValue, frozen=True):
    proposal: RenewablePacketProposal
    proof: ForecastAdmissionProof


@dataclass(frozen=True)
class RenewableRevisionInput:
    """Known data for a new command, with no access to future measured samples."""

    packet_start_minute: int
    slot: RenewableRevisionSlot
    references: tuple[MultiDevicePathTrace, MultiDevicePathTrace]
    retained: RenewableHoldSchedule
    forecasts: tuple[PublishedMinuteBounds, PublishedMinuteBounds, PublishedMinuteBounds]
    availability: ValueRows


class RenewableRevisionDecision(SingleValue, frozen=True):
    slot: RenewableRevisionSlot
    elapsed_seconds: float = Field(ge=0)
    status: Literal["adopted", "retained"]
    reason: str = ""
    schedule: RenewableHoldSchedule | None = None
    proof: ForecastAdmissionProof | None = None

    @model_validator(mode="after")
    def complete(self) -> "RenewableRevisionDecision":
        if self.status == "adopted":
            if (
                self.reason
                or self.schedule is None
                or self.proof is None
                or self.elapsed_seconds > self.slot.budget_seconds
                or self.proof.certified_intervals != 120 - self.slot.release_second
                or not self.proof.receiving_lower_mw
                or any(value <= 0 for value in self.proof.receiving_lower_mw.values())
            ):
                raise ValueError(
                    "adopted renewable revision requires a complete, on-time suffix proof"
                )
        elif not self.reason or self.schedule is not None or self.proof is not None:
            raise ValueError("retained renewable command cannot carry a new adoption certificate")
        return self

"""Assemble finite renewable candidates from published and released forecasts."""

from __future__ import annotations

from collections.abc import Callable
from fractions import Fraction
from math import isfinite

from oilfield_energy.modules.control.contracts import PlantInputs
from oilfield_energy.modules.dispatch.contracts import (
    RenewableLossFloor,
    RenewablePlanningRequest,
    RenewablePlanningTopology,
    SegmentedRenewableCorrection,
)
from oilfield_energy.modules.power_flow.api import downstream_active_loss_lower_bounds
from oilfield_energy.modules.power_flow.contracts import RadialEnvelope
from oilfield_energy.modules.resources.api import sample_device_path
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDevicePathTrace,
    MultiDeviceState,
    RenewableHoldSchedule,
    TubeCommand,
)
from oilfield_energy.modules.studies.contracts import SecondInputPolicy

from .contracts_renewable_forecast import (
    RENEWABLE_FEEDER_RECEIVING_RESERVE_MW,
    PublishedMinuteBounds,
    RenewablePacketProposal,
    RenewableRevisionInput,
    RenewableRevisionSlot,
    ValueRows,
)
from .contracts_unified import UnifiedDomain
from .network import device_model_at, feeder_planning_topology
from .renewable_forecast_bounds import PublishedProfileAxes
from .renewable_packet_execution import renewable_packet_availability

# A release can only occur at a hold boundary on this grid.
_HOLD_SECONDS = (
    0,
    3,
    5,
    10,
    15,
    20,
    25,
    30,
    33,
    36,
    40,
    44,
    49,
    52,
    56,
    60,
    63,
    65,
    70,
    75,
    80,
    85,
    90,
    93,
    96,
    100,
    104,
    109,
    112,
    116,
    120,
)
RENEWABLE_REVISION_RELEASE_SECONDS = (3, 33, 49, 63, 93, 109)


def finite_purchase_renewable_policy(
    domain: UnifiedDomain,
    forecast: PlantInputs,
    availability: dict[str, tuple[float, ...]],
    sampling: SecondInputPolicy,
    solve: Callable[[RenewablePlanningRequest], SegmentedRenewableCorrection | None],
    *,
    profile_start_minute: int = 0,
    receiving_margin_mw: float | None = None,
) -> RenewablePacketPolicy | None:
    """Select the held-forecast policy for a complete purchase-energy plan."""
    if (
        domain.economic_objective != "purchased_energy"
        or domain.finite_backup is None
        or domain.device_command_events
        or domain.research.forecast_interpolation != "hold"
        or not isinstance(domain.devices, MultiDeviceModel)
        or domain.devices.step_minutes != 1
        or not availability
        or sampling.step_seconds != 1
    ):
        return None
    active = {series.bus_id: series.values for series in forecast.load_p}
    reactive = {series.bus_id: series.values for series in forecast.load_q}
    if active.keys() != set(domain.network.buses) or reactive.keys() != active.keys():
        raise ValueError("renewable purchase forecast axes do not match the energized buses")
    start = forecast.start
    axes = PublishedProfileAxes(
        tuple(active[bus] for bus in domain.network.buses),
        tuple(reactive[bus] for bus in domain.network.buses),
        dict(availability),
        start.hour * 3600 + start.minute * 60 + start.second,
        forecast.step_minutes,
    )
    return RenewablePacketPolicy(
        domain, axes, sampling, solve,
        profile_start_minute=profile_start_minute,
        receiving_margin_mw=(
            RENEWABLE_FEEDER_RECEIVING_RESERVE_MW if receiving_margin_mw is None else receiving_margin_mw
        ),
    )


def renewable_planning_network(
    network: RadialEnvelope,
) -> tuple[RenewablePlanningTopology, RenewableLossFloor]:
    """Bind solver-visible feeders and a loss-floor port to the same AC network."""
    def loss_floor(
        active: tuple[Fraction, ...], reactive: tuple[Fraction, ...]
    ) -> tuple[float, ...]:
        return downstream_active_loss_lower_bounds(network, active, reactive)

    return feeder_planning_topology(network), loss_floor


class RenewablePacketPolicy:
    """Keep the solver's nominal witness only for the currently open packet."""

    def __init__(
        self,
        domain: UnifiedDomain,
        forecasts: PublishedProfileAxes,
        sampling: SecondInputPolicy,
        solve: Callable[
            [RenewablePlanningRequest], SegmentedRenewableCorrection | None
        ],
        *,
        profile_start_minute: int = 0,
        receiving_margin_mw: float = RENEWABLE_FEEDER_RECEIVING_RESERVE_MW,
    ) -> None:
        if (
            not isinstance(domain.devices, MultiDeviceModel)
            or sampling.step_seconds != 1
        ):
            raise ValueError(
                "renewable packet policy requires the native multi-device model"
            )
        if not isfinite(receiving_margin_mw) or receiving_margin_mw <= 0:
            raise ValueError("renewable packet planning requires a finite positive receiving margin")
        self.domain = domain
        self.model = domain.devices
        self.forecasts = forecasts
        self.sampling = sampling
        self.solve = solve
        self.profile_start_minute = profile_start_minute
        self.receiving_margin_mw = receiving_margin_mw
        self.topology, self.loss_floor = renewable_planning_network(domain.network)
        self._candidates: dict[RenewableHoldSchedule, SegmentedRenewableCorrection] = {}

    def _candidate(
        self,
        paths: tuple[MultiDevicePathTrace, MultiDevicePathTrace],
        forecasts: tuple[
            PublishedMinuteBounds, PublishedMinuteBounds, PublishedMinuteBounds
        ],
        availability: ValueRows,
        release: int,
        retained: SegmentedRenewableCorrection | None,
    ) -> RenewableHoldSchedule | None:
        first, second = paths
        a, b, _ = forecasts
        candidate = self.solve(
            RenewablePlanningRequest(
                topology=self.topology,
                installed=self.model,
                reference=tuple(
                    sample.state for sample in (*first.samples[:-1], *second.samples)
                ),
                available_lower_mw=availability,
                load_lower_mw=tuple(
                    tuple(x.low for x in row) for row in (*a.active[:-1], *b.active)
                ),
                load_q_lower_mvar=tuple(
                    tuple(x.low for x in row) for row in (*a.reactive[:-1], *b.reactive)
                ),
                seconds=_HOLD_SECONDS,
                receiving_margin_mw=self.receiving_margin_mw,
                use_firm_command_limit=False,
                replan_second=release,
                incumbent=retained,
                certify_enclosure=False,
                reserve_device_roster=True,
                loss_floor=self.loss_floor,
            )
        )
        if candidate is None or candidate is retained:
            return None
        schedule = candidate.hold_schedule(self.model)
        self._candidates[schedule] = candidate
        return schedule

    def dispatch(
        self,
        minute: int,
        initial: MultiDeviceState,
        commands: tuple[TubeCommand, TubeCommand],
    ) -> RenewablePacketProposal | None:
        self._candidates.clear()
        first = sample_device_path(
            device_model_at(self.domain, minute),
            initial,
            commands[0],
            step_seconds=1,
        )
        second = sample_device_path(
            device_model_at(self.domain, minute + 1),
            first.samples[-1].state,
            commands[1],
            step_seconds=1,
        )
        if not isinstance(first, MultiDevicePathTrace) or not isinstance(
            second, MultiDevicePathTrace
        ):
            raise ValueError(
                "renewable packet policy lost its identified reference paths"
            )
        absolute_minute = self.profile_start_minute + minute
        a, b, incoming = (
            self.forecasts.minute(absolute_minute + i, self.model, self.sampling)
            for i in range(3)
        )
        forecasts = (a, b, incoming)
        schedule = self._candidate(
            (first, second),
            forecasts,
            renewable_packet_availability(forecasts),
            0,
            None,
        )
        if schedule is None:
            return None
        return RenewablePacketProposal(
            schedule=schedule,
            forecasts=forecasts,
            revision_slots=tuple(
                RenewableRevisionSlot(observed_second=s - 2, release_second=s)
                for s in RENEWABLE_REVISION_RELEASE_SECONDS
            ),
            measurement_bases=(
                self.forecasts.measurement_basis(
                    absolute_minute, self.model, self.domain.network.buses
                ),
                self.forecasts.measurement_basis(
                    absolute_minute + 1, self.model, self.domain.network.buses
                ),
            ),
        )

    def revise(self, input: RenewableRevisionInput) -> RenewableHoldSchedule | None:
        retained = self._candidates.get(input.retained)
        if retained is None:
            raise ValueError(
                "renewable revision has no matching retained solver witness"
            )
        return self._candidate(
            input.references,
            input.forecasts,
            input.availability,
            input.slot.release_second,
            retained,
        )

"""Admission and measured execution of a two-minute finite-backup packet."""

from collections.abc import Callable
from dataclasses import dataclass

from oilfield_energy.modules.resources.api import replay_renewable_held_minute, sample_device_path
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDevicePathTrace,
    MultiDeviceState,
    RenewableHoldSchedule,
)
from oilfield_energy.modules.studies.api import assess_renewable_held_execution
from oilfield_energy.modules.studies.contracts import ExecutionTrace, ExternalCycle

from .contracts_renewable_forecast import (
    PublishedMinuteBounds,
    RenewablePacketAdmission,
    RenewablePacketProposal,
    ValueRows,
)
from .contracts_unified import UnifiedDomain, UnifiedPlanCertificate
from .network import device_model_at
from .renewable_forecast_admission import RenewableForecastAdmission


@dataclass(frozen=True)
class PreparedRenewablePacket:
    start_minute: int
    references: tuple[MultiDevicePathTrace, MultiDevicePathTrace]
    admission: RenewablePacketAdmission
    verifier: RenewableForecastAdmission
    schedule: RenewableHoldSchedule
    forecasts: tuple[PublishedMinuteBounds, PublishedMinuteBounds, PublishedMinuteBounds]


def renewable_packet_availability(
    forecasts: tuple[PublishedMinuteBounds, PublishedMinuteBounds, PublishedMinuteBounds],
) -> ValueRows:
    outgoing, incoming, _ = (forecast.available_lower_mw for forecast in forecasts)
    shared_floor = tuple(min(a, b) for a, b in zip(outgoing[-1], incoming[0], strict=True))
    return (*outgoing[:-1], shared_floor, *incoming[1:])


def prepare_renewable_packet(
    domain: UnifiedDomain,
    plan: UnifiedPlanCertificate,
    state: MultiDeviceState,
    minute: int,
    proposal: RenewablePacketProposal,
    clock: Callable[[], float],
) -> PreparedRenewablePacket:
    """Prove the opening commands using the finite plan and only published bounds."""
    model = domain.devices
    offset = minute - plan.start_step
    recovery = plan.task_continuation
    if (
        not isinstance(model, MultiDeviceModel)
        or model.step_minutes != 1
        or domain.finite_backup is None
        or plan.tracking is not None
        or domain.device_command_events
        or (
            domain.storage_plan_scope is not None
            and domain.storage_plan_scope.external_pcc_target is not None
        )
        or domain.research.forecast_interpolation != "hold"
        or proposal.schedule.seconds[0] != 0
        or not 0 <= offset < len(plan.commands) - 1
        or (
            recovery is not None
            and recovery.policies
            and minute + 1 >= recovery.recovery_start_step
        )
    ):
        raise ValueError(
            "renewable packet requires a finite held plan clear of other command policies"
        )
    if proposal.measurement_bases is not None:
        first_basis, second_basis = proposal.measurement_bases
        resource_ids = tuple(row.resource_id for row in model.resources)
        if (
            second_basis.disturbance_start_second != first_basis.disturbance_start_second + 60
            or any(
                basis.bus_ids != domain.network.buses
                or basis.resource_ids != resource_ids
                or len(basis.active_mw) != len(basis.bus_ids)
                or len(basis.reactive_mvar) != len(basis.bus_ids)
                or len(basis.renewable_mw) != len(resource_ids)
                or any(value < 0 for value in (*basis.active_mw, *basis.renewable_mw))
                for basis in (first_basis, second_basis)
            )
        ):
            raise ValueError(
                "renewable feedback basis must cover two consecutive admitted minutes and their axes"
            )
    first = sample_device_path(
        device_model_at(domain, minute), state, plan.commands[offset], step_seconds=1
    )
    if not isinstance(first, MultiDevicePathTrace):
        raise ValueError("renewable packet requires an identified device path")
    second = sample_device_path(
        device_model_at(domain, minute + 1),
        first.samples[-1].state,
        plan.commands[offset + 1],
        step_seconds=1,
    )
    if not isinstance(second, MultiDevicePathTrace):
        raise ValueError("renewable packet requires an identified device path")
    references = (first, second)
    verifier = RenewableForecastAdmission(
        domain.network,
        model,
        references,
        proposal.forecasts,
        clock=clock,
    )
    proof = verifier.certify(
        proposal.schedule,
        0,
        renewable_packet_availability(proposal.forecasts),
        None,
    )
    if not set(domain.finite_backup.required_receiving_branches) <= proof.receiving_lower_mw.keys():
        raise ValueError("renewable packet lacks the retained plan's required receiving evidence")
    return PreparedRenewablePacket(
        minute,
        references,
        RenewablePacketAdmission(proposal=proposal, proof=proof),
        verifier,
        proposal.schedule,
        proposal.forecasts,
    )


def execute_renewable_packet_minute(
    domain: UnifiedDomain,
    packet: PreparedRenewablePacket,
    minute: int,
    state: MultiDeviceState,
    external: ExternalCycle,
) -> ExecutionTrace:
    """Reconstruct one measured minute using the committed actual opening state."""
    model = domain.devices
    offset = minute - packet.start_minute
    if (
        not isinstance(model, MultiDeviceModel)
        or offset not in (0, 1)
        or external.start_second != minute * 60
        or external.policy.step_seconds != 1
        or external.source != "captured_profile_with_native_variation"
        or external.event_ids
    ):
        raise ValueError("renewable held execution requires the matching captured native minute")
    reference = packet.references[offset]
    if offset == 0 and reference.samples[0].state != state:
        raise ValueError("renewable packet opening no longer matches its admitted state")
    actual = replay_renewable_held_minute(
        model,
        reference,
        tuple(row.available_mw for row in external.samples),
        packet.schedule,
        offset * 60,
        state if offset else None,
    )
    return assess_renewable_held_execution(
        model, domain.network, actual, external, domain.context_id
    )


def check_renewable_packet_forecast(
    packet: PreparedRenewablePacket, minute: int, external: ExternalCycle
) -> None:
    """Validate the measured forcing against the exact bounds used at adoption."""
    offset = minute - packet.start_minute
    current, successor = packet.forecasts[offset : offset + 2]
    for index, (load, active, reactive) in enumerate(
        zip(
            (*external.samples[:-1], external.closing_load or external.samples[-1]),
            current.active,
            current.reactive,
            strict=True,
        )
    ):
        if not all(
            bound.contains(value) for bound, value in zip(active, load.load_p_mw, strict=True)
        ) or not all(
            bound.contains(value) for bound, value in zip(reactive, load.load_q_mvar, strict=True)
        ):
            raise ValueError(f"renewable packet load forecast exceeded at second {index}")
    if any(
        value < floor
        for point, floors in zip(
            external.samples[:-1], current.available_lower_mw[:-1], strict=True
        )
        for value, floor in zip(point.available_mw, floors, strict=True)
    ):
        raise ValueError("renewable packet availability fell below the admitted forecast")
    boundary = external.samples[-1]
    if (
        not all(
            bound.contains(value)
            for bound, value in zip(successor.active[0], boundary.load_p_mw, strict=True)
        )
        or not all(
            bound.contains(value)
            for bound, value in zip(successor.reactive[0], boundary.load_q_mvar, strict=True)
        )
        or any(
            value < floor
            for value, floor in zip(
                boundary.available_mw, successor.available_lower_mw[0], strict=True
            )
        )
    ):
        raise ValueError("renewable packet incoming boundary differs from the admitted forecast")

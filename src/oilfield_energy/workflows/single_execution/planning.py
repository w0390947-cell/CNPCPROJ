"""Bind nominal economic transition witnesses to the common actual-state domain."""

from fractions import Fraction as F

from oilfield_energy.modules.dispatch.api import pq_witness_violation, replay_pq_storage
from oilfield_energy.modules.resources.api import (
    linear_storage_energy,
)
from oilfield_energy.modules.resources.contracts import (
    DeviceState,
    MultiDeviceModel,
    MultiDeviceState,
    StorageEnergyParameters,
)

from .contracts_unified import SingleEconomicProposal, UnifiedDomain
from .network import device_model_at


def planning_ceilings(domain: UnifiedDomain, state: DeviceState, start: int, stop: int) -> tuple[tuple[float, ...], ...]:
    """The completed boundary is observed. Later boundaries use firm forecasts."""
    first = device_model_at(domain, start).resources
    opening = domain.opening_renewable_availability if start == 0 else {}
    bounds = [tuple(max(r.p.high, p) for r, p in zip(first, state.p_mw, strict=True))]
    for k in range(start + 1, stop + 1):
        bounds.append(tuple(
            min(r.p.high, opening[r.resource_id].end_mw)
            if k == 1 and r.resource_id in opening else r.p.high
            for r in device_model_at(domain, k).resources
        ))
    return tuple(bounds)

NOMINAL_POWER_TOLERANCE = 1e-6  # MW / Mvar; numerical witness residual only.
NOMINAL_ENERGY_TOLERANCE_MWH = 1e-6


def validate_pq_proposal(
    domain: UnifiedDomain, proposal: SingleEconomicProposal
) -> None:
    w = proposal.pq_witness
    if w is None:
        if any(c.code == "INTERVAL_PLAN" for c in proposal.result.checks):
            _validate_interval_proposal(domain, proposal)
        if any(c.code == "JOINT_PQ_PLAN" for c in proposal.result.checks):
            raise ValueError("joint P/Q claim has no nominal transition witness")
        return
    x = w.inputs
    stop = proposal.start_step + x.clock.boundary(x.planning_steps)
    if (
        x.start_step != proposal.start_step
        or x.initial != proposal.initial
        or x.devices != domain.devices
        or stop > len(domain.forecasts)
        or x.p_ceiling_mw
        != planning_ceilings(domain, proposal.initial, proposal.start_step, stop)
        or pq_witness_violation(w) > NOMINAL_POWER_TOLERANCE
    ):
        raise ValueError(
            "joint P/Q nominal witness does not recompute in its actual domain"
        )
    result = proposal.result
    ids = {r.resource_id for r in x.devices.resources}
    if set(result.resource_p_mw) != ids or set(result.resource_q_mvar) != ids:
        raise ValueError("joint P/Q witness and economic resource axes differ")
    if len(result.time_minutes) != x.planning_steps:
        raise ValueError("joint P/Q witness and economic time axis differ")
    command = proposal.command
    first = w.endpoints[0]
    if (
        result.status != "passed"
        or command is None
        or len(command.p_mw) != len(first.p_mw)
        or len(command.q_mvar) != len(first.q_mvar)
        or any(
            abs(a - b) > NOMINAL_POWER_TOLERANCE
            for a, b in zip(
                (*command.p_mw, *command.q_mvar),
                (*first.p_mw, *first.q_mvar),
                strict=True,
            )
        )
    ):
        raise ValueError("joint P/Q first endpoint differs from its economic proposal")
    if proposal.target_origin == "economic" and (
        abs(proposal.target_p_mw - result.p_mw[0]) > NOMINAL_POWER_TOLERANCE
        or abs(proposal.target_q_mvar - result.q_mvar[0]) > NOMINAL_POWER_TOLERANCE
    ):
        raise ValueError("internal PCC request differs from its economic plan point")
    # Regional labels may have a declared nonzero clock origin. Their spacing
    # must still describe exactly the interval integrated by the joint model.
    if any(
        abs(minute - result.time_minutes[0] - x.clock.boundary(t)) > 1e-6
        for t, minute in enumerate(result.time_minutes)
    ):
        raise ValueError("joint P/Q witness and economic interval lengths differ")
    energy = result.storage_energy_by_id_mwh
    if energy is None and not isinstance(x.devices, MultiDeviceModel):
        (store,) = x.storages
        energy = {store.resource_id: result.storage_energy_mwh}
    replay = replay_pq_storage(w, tolerance_mwh=NOMINAL_ENERGY_TOLERANCE_MWH)
    if energy is None or energy.keys() != replay.keys() or any(
        len(energy[key]) != len(trajectory.energy_mwh)
        or any(
            abs(a - b) > NOMINAL_ENERGY_TOLERANCE_MWH
            for a, b in zip(energy[key], trajectory.energy_mwh, strict=True)
        )
        for key, trajectory in replay.items()
    ):
        raise ValueError("joint P/Q trajectory and economic energy integral differ")
    if len(result.storage_power_mw) != x.planning_steps:
        raise ValueError("joint P/Q aggregate PCS power clock differs")
    for t, endpoint in enumerate(w.endpoints):
        for i, r in enumerate(x.devices.resources):
            if (
                abs(endpoint.p_mw[i] - result.resource_p_mw[r.resource_id][t])
                > NOMINAL_POWER_TOLERANCE
                or abs(endpoint.q_mvar[i] - result.resource_q_mvar[r.resource_id][t])
                > NOMINAL_POWER_TOLERANCE
            ):
                raise ValueError("joint P/Q endpoint differs from the economic schedule")
        fleet_power = sum(
            endpoint.p_mw[i] for i, r in enumerate(x.devices.resources)
            if r.kind == "storage"
        )
        if abs(result.storage_power_mw[t] - fleet_power) > NOMINAL_POWER_TOLERANCE:
            raise ValueError("joint P/Q aggregate PCS power differs from its schedule")


def _validate_interval_proposal(
    domain: UnifiedDomain, proposal: SingleEconomicProposal
) -> None:
    state, result, command = proposal.initial, proposal.result, proposal.command
    if not isinstance(domain.devices, MultiDeviceModel) or not isinstance(
        state, MultiDeviceState
    ):
        raise ValueError(
            "interval plans require the declared independent resource axis"
        )
    devices = domain.devices.resources
    device_ids = {r.resource_id for r in devices}
    stores = {r.resource_id: r for r in domain.devices.storages}
    energies = result.storage_energy_by_id_mwh
    if (
        not result.time_minutes
        or command is None
        or energies is None
        or set(result.resource_p_mw) != device_ids
        or set(result.resource_q_mvar) != device_ids
        or energies.keys() != stores.keys()
        or state.storage_energy_mwh.keys() != stores.keys()
        or proposal.start_step != result.time_minutes[0]
        or command.p_mw
        != tuple(result.resource_p_mw[r.resource_id][0] for r in devices)
        or command.q_mvar
        != tuple(result.resource_q_mvar[r.resource_id][0] for r in devices)
        or proposal.target_origin == "economic"
        and (
            proposal.target_p_mw != result.p_mw[0]
            or proposal.target_q_mvar != result.q_mvar[0]
        )
    ):
        raise ValueError(
            "interval proposal does not bind its exact devices, state and target"
        )
    duration = (len(domain.forecasts) - proposal.start_step) / len(result.time_minutes)
    if duration <= 0 or any(
        t != proposal.start_step + i * duration
        for i, t in enumerate(result.time_minutes)
    ):
        raise ValueError(
            "interval proposal does not cover the remaining declared clock"
        )
    for key, store in stores.items():
        energy = F(state.storage_energy_mwh[key])
        if abs(float(energy) - energies[key][0]) > NOMINAL_ENERGY_TOLERANCE_MWH:
            raise ValueError("interval proposal uses a different completed PCS state")
        params = StorageEnergyParameters(
            duration, store.eta_charge, store.eta_discharge
        )
        for p, end in zip(result.resource_p_mw[key], energies[key][1:], strict=True):
            energy += linear_storage_energy(F(p), F(p), params)
            if (
                abs(float(energy) - end) > NOMINAL_ENERGY_TOLERANCE_MWH
                or not store.energy_mwh.low - NOMINAL_ENERGY_TOLERANCE_MWH
                <= end
                <= store.energy_mwh.high + NOMINAL_ENERGY_TOLERANCE_MWH
            ):
                raise ValueError("interval proposal energy evidence does not replay")
    for i, total in enumerate(result.storage_power_mw):
        if (
            abs(total - sum(result.resource_p_mw[key][i] for key in stores))
            > NOMINAL_POWER_TOLERANCE
        ):
            raise ValueError(
                "aggregate PCS power differs from the independent schedules"
            )

"""Immutable input to the one-cycle linear dispatch candidate solver."""

from dataclasses import dataclass

from oilfield_energy.modules.resources.contracts import DeviceModel, DeviceState, TubeCommand


@dataclass(frozen=True)
class CommandNetworkResponse:
    """Affine outputs in the command axes [P for each resource, Q for each resource].

    Rows are PCC P and Q, bus voltage, sending P/Q and receiving P/Q. Regional
    bus and branch indices follow the explicit ordering of the supplied model.
    Powers are MW/Mvar and voltage is pu.
    """

    intercept: tuple[float, ...]
    rows: tuple[tuple[float, ...], ...]
    slack_index: int
    bus_count: int
    branch_ratings_mva: tuple[float, ...]
    voltage_min_pu: float
    voltage_max_pu: float
    pcc_min_mw: float
    pcc_max_mw: float
    power_factor_minimum: float
    enforce_power_factor: bool = True


@dataclass(frozen=True)
class LinearDispatchInput:
    model: DeviceModel
    following: DeviceModel
    state: DeviceState
    storage_command: TubeCommand
    network: CommandNetworkResponse
    candidate_import_floor_mw: float
    candidate_voltage_margin_pu: float
    # (directed branch index, minimum parent-to-child receiving power in MW)
    candidate_receiving_floors: tuple[tuple[int, float], ...] = ()
    # (directed branch index, nominal receiving-end power factor)
    candidate_receiving_power_factors: tuple[tuple[int, float], ...] = ()
    # Zero-based minute of the forecast used to construct this candidate.
    forecast_step: int = 0
    # Opt in to the tighter inscribed approximation for renewable inverter limits.
    refine_renewable_apparent_power: bool = False
    # Soft endpoint targets (resource index, MW) from an earlier planning horizon.
    preferred_renewable_endpoints_mw: tuple[tuple[int, float], ...] = ()
    # Objective penalty per MW of deviation, relative to one MW of PCC import.
    renewable_endpoint_weight: float = 0
    # Endpoint AC response under the newly published load after a held-load boundary.
    following_voltage_response: CommandNetworkResponse | None = None

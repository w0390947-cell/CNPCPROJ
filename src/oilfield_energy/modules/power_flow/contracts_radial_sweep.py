"""Radial sweep evidence with the historical dictionary keys and units."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, TypedDict

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray


class RadialSweepResult(TypedDict):
    converged: bool
    physical_values_valid: bool
    stop_reason: Literal[
        "CONVERGED", "MAX_ITERATIONS", "POWER_BALANCE_RESIDUAL", "SINGULAR_CONSTANT_POWER_VOLTAGE"
    ]
    maximum_power_balance_residual_pu: float | None
    power_tolerance_pu: float
    singular_voltage_pu: float
    voltage_step_tolerance_pu: float
    iterations: int
    slack_voltage_pu: float
    voltage_pu: NDArray[np.float64]
    pcc_p_mw: float
    pcc_q_mvar: float
    loss_mw: float
    reactive_loss_mvar: float
    line_sending_p_mw: NDArray[np.float64]
    line_sending_q_mvar: NDArray[np.float64]
    line_receiving_p_mw: NDArray[np.float64]
    line_receiving_q_mvar: NDArray[np.float64]
    line_current_squared_mva2: NDArray[np.float64]
    line_p_loss_mw: NDArray[np.float64]
    line_q_loss_mvar: NDArray[np.float64]
    line_loading_pu: NDArray[np.float64]
    line_ids: tuple[str, ...]
    line_parent_bus_ids: tuple[str, ...]
    line_child_bus_ids: tuple[str, ...]
    line_tap_ratios: NDArray[np.float64]
    network_operating_mode_id: str
    network_contingency_id: str | None
    fixed_shunt_q_nominal_mvar_by_bus: dict[str, float]
    fixed_shunt_q_mvar_by_bus: dict[str, float | np.float64]

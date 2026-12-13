"""Select complete regional recovery options under one voltage budget."""

from math import isfinite

from ..contracts import RegionalLossVoltageOption
from .highs_model import HighsLinearModel


def select_loss_voltage_options(
    regions: tuple[tuple[RegionalLossVoltageOption, ...], ...],
    voltage_budget_pu2_bus_hours: float,
    excluded_combinations: tuple[tuple[int, ...], ...],
    excluded_region_options: tuple[tuple[int, int], ...],
) -> tuple[int, ...] | None:
    """Return one indivisible option per region for subsequent AC certification."""
    if not regions or any(not options for options in regions) or not isfinite(voltage_budget_pu2_bus_hours):
        raise ValueError("loss recovery requires nonempty regional options and a finite voltage budget")
    model = HighsLinearModel()
    voltage: dict[int, float] = {}
    regional_axes: list[tuple[int, ...]] = []
    excluded = frozenset(excluded_region_options)
    for region, options in enumerate(regions):
        positions: list[int] = []
        for option, value in enumerate(options):
            if not isfinite(value.loss_mwh) or not isfinite(value.voltage_deviation_pu2_bus_hours):
                raise ValueError("loss recovery option metrics must be finite")
            variable = model.var(
                f"region_{region}_option_{option}", 0, int((region, option) not in excluded),
                objective=value.loss_mwh * 1e6, integer=True,
            )
            positions.append(variable)
            voltage[variable] = value.voltage_deviation_pu2_bus_hours
        model.constraint(dict.fromkeys(positions, 1), lb=1, ub=1)
        regional_axes.append(tuple(positions))
    model.constraint(voltage, ub=voltage_budget_pu2_bus_hours)
    for selection in excluded_combinations:
        model.constraint(
            {positions[i]: 1 for positions, i in zip(regional_axes, selection, strict=True)},
            ub=len(regions) - 1,
        )
    result = model.solve(time_limit_seconds=2.0, mip_gap=0.0)
    if not result.success or result.x is None:
        return None
    values = result.x
    selected: list[int] = []
    for region_variables in regional_axes:
        choices = [i for i, variable in enumerate(region_variables) if values[variable] > 0.5]
        if len(choices) != 1:
            return None
        selected.append(choices[0])
    return tuple(selected)

"""Research compatibility entry for the installed segmented renewable solver."""

from oilfield_energy.modules.dispatch.api import (
    sample_knot_additions as sample_knot_additions,
)
from oilfield_energy.modules.dispatch.contracts import LossCapLimit as LossCapLimit
from oilfield_energy.modules.dispatch.contracts import RenewablePlanningRequest
from oilfield_energy.modules.dispatch.contracts import (
    SegmentedRenewableCorrection as SegmentedRenewableCorrection,
)
from oilfield_energy.modules.dispatch.highs import solve_segmented_renewable
from oilfield_energy.modules.power_flow.contracts import RadialEnvelope
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDevicePathTrace,
    MultiDeviceState,
)
from oilfield_energy.workflows.single_execution.api import renewable_planning_network


def select_segmented_renewable_correction(
    network: RadialEnvelope,
    installed: MultiDeviceModel,
    reference: MultiDevicePathTrace | tuple[MultiDeviceState, ...],
    available_lower_mw: tuple[tuple[float, ...], ...],
    load_lower_mw: tuple[tuple[float, ...], ...],
    *,
    seconds: tuple[int, ...],
    receiving_margin_mw: float,
    use_firm_command_limit: bool,
    allow_redistribution: bool = False,
    replan_second: int | None = None,
    incumbent: SegmentedRenewableCorrection | None = None,
    load_q_lower_mvar: tuple[tuple[float, ...], ...] | None = None,
    loss_cap_limit: LossCapLimit = "rating",
    certify_enclosure: bool = True,
    reserve_device_roster: bool = False,
) -> SegmentedRenewableCorrection | None:
    """Propose holds while fixing executed knots; admission must verify them when requested."""
    topology, loss_floor = renewable_planning_network(network)
    return solve_segmented_renewable(
        RenewablePlanningRequest(
            topology=topology,
            installed=installed,
            reference=reference,
            available_lower_mw=available_lower_mw,
            load_lower_mw=load_lower_mw,
            seconds=seconds,
            receiving_margin_mw=receiving_margin_mw,
            use_firm_command_limit=use_firm_command_limit,
            allow_redistribution=allow_redistribution,
            replan_second=replan_second,
            incumbent=incumbent,
            load_q_lower_mvar=load_q_lower_mvar,
            loss_cap_limit=loss_cap_limit,
            certify_enclosure=certify_enclosure,
            reserve_device_roster=reserve_device_roster,
            loss_floor=loss_floor,
        )
    )

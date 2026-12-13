"""Build net-demand rows for the two sides of a native minute boundary."""

from dataclasses import dataclass

from oilfield_energy.modules.power_flow.api import certify_sampled_ac_window
from oilfield_energy.modules.power_flow.contracts import (
    ACBoxCertificate,
    PowerInterval,
    RadialEnvelope,
)
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.resources.contracts import DeviceState, DeviceTrace
from oilfield_energy.modules.studies.contracts import ExternalCycle, ExternalLoad, ExternalSample
from oilfield_energy.workflows.cluster_execution.api import cluster_nodal_demands
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterForecast,
    ClusterRegionDomain,
)

NodalAxis = tuple[PowerInterval, ...]
NodalPoint = tuple[NodalAxis, NodalAxis]


@dataclass(frozen=True)
class NativeDemandPath:
    continuous: tuple[NodalPoint, ...]
    next_opening: NodalPoint


def _point_intervals(values: tuple[float, ...]) -> NodalAxis:
    return tuple(PowerInterval(low=value, high=value) for value in values)


def native_demand_path(
    region: ClusterRegionDomain, path: DeviceTrace, cycle: ExternalCycle
) -> NativeDemandPath:
    if (
        cycle.policy.step_seconds != 1
        or cycle.bus_ids != region.network.buses
        or cycle.resource_ids
        != tuple(resource.resource_id for resource in region.devices.resources)
        or tuple(sample.elapsed_seconds for sample in path.samples) != tuple(range(61))
    ):
        raise ValueError("replay requires native one-second inputs on the calibrated axes")

    def demand(state: DeviceState, load: ExternalLoad, availability: ExternalSample) -> NodalPoint:
        return cluster_nodal_demands(
            region,
            point_box(state),
            ClusterForecast(
                load_p_mw=_point_intervals(load.load_p_mw),
                load_q_mvar=_point_intervals(load.load_q_mvar),
                available_mw=availability.available_mw,
            ),
        )

    rows = tuple(
        demand(sample.state, external, external)
        for sample, external in zip(path.samples, cycle.samples, strict=True)
    )
    if cycle.closing_load is not None:
        closing = demand(path.samples[-1].state, cycle.closing_load, cycle.samples[-1])
        return NativeDemandPath((*rows[:-1], closing), rows[-1])
    return NativeDemandPath(rows, rows[-1])


def enclose_native_demands(
    network: RadialEnvelope, points: tuple[NodalPoint, ...]
) -> ACBoxCertificate:
    p, q = zip(*points, strict=True)
    return certify_sampled_ac_window(network, p, q)

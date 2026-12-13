"""Independent AC accounting of the cluster's voltage and active-loss objectives."""

from collections.abc import Callable
from dataclasses import dataclass
from math import fsum

from pydantic import BaseModel, ConfigDict, Field

from oilfield_energy.modules.power_flow.api import radial_point_observation
from oilfield_energy.modules.power_flow.contracts import ACPointObservation, RadialEnvelope
from oilfield_energy.modules.resources.contracts import DeviceModel


class ClusterObjectiveMetrics(BaseModel, frozen=True):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    active_loss_mwh: float
    mean_voltage_deviation_pu2: float
    mean_voltage_deviation_pu: float
    max_voltage_deviation_pu: float
    import_and_storage_cost_cny: float
    bus_hours: float = Field(ge=0)


class ClusterObjectiveReport(BaseModel, frozen=True):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    method: str
    source: str
    voltage_target_pu: float = 1.0
    voltage_budget_pu2: float | None
    reference: ClusterObjectiveMetrics | None
    sampled: ClusterObjectiveMetrics | None
    requested_minutes: int
    metered_minutes: int
    backup_minutes: int
    adopted_minutes: int
    checked_windows: int
    accepted_windows: int
    metering_detail: str


@dataclass(frozen=True)
class NetworkObjectivePoint:
    deviation_pu2: float
    deviation_pu: float
    bus_count: int
    max_deviation_pu: float
    loss_mw: float
    import_mw: float
    storage_throughput_mw: float


def observe_objectives(
    network: RadialEnvelope,
    devices: DeviceModel,
    load_p_mw: tuple[float, ...],
    load_q_mvar: tuple[float, ...],
    resource_p_mw: tuple[float, ...],
    resource_q_mvar: tuple[float, ...],
    *, record_flow: Callable[[ACPointObservation], None] | None = None,
) -> NetworkObjectivePoint:
    p, q = list(load_p_mw), list(load_q_mvar)
    index = {bus: i for i, bus in enumerate(network.buses)}
    for device, active, reactive in zip(devices.resources, resource_p_mw, resource_q_mvar, strict=True):
        bus = index[device.bus]
        p[bus] -= active
        q[bus] -= reactive
    flow = radial_point_observation(network, tuple(p), tuple(q), branch_powers=True)
    if record_flow is not None:
        record_flow(flow)
    voltages = tuple(v for i, v in enumerate(flow.voltage_pu) if i != network.slack)
    deviations = tuple(abs(v - 1) for v in voltages)
    return NetworkObjectivePoint(
        deviation_pu2=fsum(abs(v * v - 1) for v in voltages),
        deviation_pu=fsum(deviations),
        bus_count=len(voltages),
        max_deviation_pu=max(deviations, default=0),
        loss_mw=fsum(a - b for a, b in zip(flow.sending_p_mw, flow.receiving_p_mw, strict=True)),
        import_mw=flow.pcc_p_mw,
        storage_throughput_mw=fsum(
            abs(active) for device, active in zip(devices.resources, resource_p_mw, strict=True)
            if device.kind == "storage"
        ),
    )


def summarize_objectives(
    samples: list[tuple[NetworkObjectivePoint, float, float, float]],
) -> ClusterObjectiveMetrics:
    """The sample carries hours, purchase tariff and storage throughput tariff."""
    bus_hours = fsum(point.bus_count * hours for point, hours, _, _ in samples)
    return ClusterObjectiveMetrics(
        active_loss_mwh=fsum(point.loss_mw * hours for point, hours, _, _ in samples),
        mean_voltage_deviation_pu2=fsum(
            point.deviation_pu2 * hours for point, hours, _, _ in samples
        ) / bus_hours if bus_hours else 0.0,
        mean_voltage_deviation_pu=fsum(
            point.deviation_pu * hours for point, hours, _, _ in samples
        ) / bus_hours if bus_hours else 0.0,
        max_voltage_deviation_pu=max(point.max_deviation_pu for point, _, _, _ in samples),
        import_and_storage_cost_cny=fsum(
            (max(0, point.import_mw) * tariff + point.storage_throughput_mw * throughput) * hours
            for point, hours, tariff, throughput in samples
        ),
        bus_hours=bus_hours,
    )


def combine_objectives(rows: list[ClusterObjectiveMetrics]) -> ClusterObjectiveMetrics | None:
    if not rows:
        return None
    bus_hours = fsum(row.bus_hours for row in rows)
    return ClusterObjectiveMetrics(
        active_loss_mwh=fsum(row.active_loss_mwh for row in rows),
        mean_voltage_deviation_pu2=(
            fsum(row.mean_voltage_deviation_pu2 * row.bus_hours for row in rows) / bus_hours if bus_hours else 0.0
        ),
        mean_voltage_deviation_pu=(
            fsum(row.mean_voltage_deviation_pu * row.bus_hours for row in rows) / bus_hours if bus_hours else 0.0
        ),
        max_voltage_deviation_pu=max(row.max_voltage_deviation_pu for row in rows),
        import_and_storage_cost_cny=fsum(row.import_and_storage_cost_cny for row in rows),
        bus_hours=bus_hours,
    )

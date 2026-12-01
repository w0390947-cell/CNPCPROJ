"""Full AC and joint limits, shared by ordinary, backup and terminal paths."""

# pyright: strict
from collections import OrderedDict
from fractions import Fraction as F
from hashlib import sha256

from oilfield_energy.kernel.enclosures import lower, upper
from oilfield_energy.modules.power_flow.api import (
    certify_ac_box,
    enclose_ac_power,
    refine_ac_balance_certificate,
    require_ac_certificate,
)
from oilfield_energy.modules.power_flow.contracts import (
    ACBoxCertificate, NetworkEnvelopeFailure, PowerFactorEnvelopeFailure, PowerInterval,
)
from oilfield_energy.modules.resources.contracts import (
    DeviceBox,
    DeviceModel,
)

from .contracts_safety import ClusterForecast, ClusterRegionDomain, ClusterSafetyDomain


class NetworkCertificateCache:
    """Caller-owned bounded reuse of network evidence, never energy evidence.

    Network equations read only P/Q boxes and the fixed domain/forecast.
    Device transitions and energy limits must still be checked by the caller.
    No approximate keys, cross-domain reuse, or failed-certificate caching.
    """

    def __init__(self, domain: ClusterSafetyDomain) -> None:
        self.domain = domain
        self._entries: OrderedDict[
            tuple[int, tuple[tuple[PowerInterval, ...], ...]],
            tuple[tuple[ACBoxCertificate, ...], PowerInterval, PowerInterval],
        ] = OrderedDict()

    def __call__(
        self, domain: ClusterSafetyDomain, boxes: tuple[DeviceBox, ...], minute: int
    ) -> tuple[tuple[ACBoxCertificate, ...], PowerInterval, PowerInterval]:
        if domain is not self.domain:
            raise ValueError("network cache belongs to a different frozen domain")
        key = (minute, tuple(values for b in boxes for values in (b.p_mw, b.q_mvar)))
        cached = self._entries.get(key)
        if cached is not None:
            self._entries.move_to_end(key)
            return cached
        checked = certify_joint_boxes(domain, boxes, minute)
        self._entries[key] = checked
        # Memory bound only: eviction changes work, not mathematical coverage.
        if len(self._entries) > 512:
            self._entries.popitem(last=False)
        return checked


def bind_cluster_domain(domain: ClusterSafetyDomain) -> ClusterSafetyDomain:
    """Canonical identity binds every assumption and initial state, not a label."""
    canonical = domain.model_copy(update={"context_id": "pending"})
    return domain.model_copy(
        update={"context_id": sha256(canonical.model_dump_json().encode()).hexdigest()}
    )


def forecast_at(region: ClusterRegionDomain, minute: int) -> ClusterForecast:
    return region.forecasts[min(minute, len(region.forecasts) - 1)]


def model_at(region: ClusterRegionDomain, minute: int) -> DeviceModel:
    f = forecast_at(region, minute)
    return region.devices.model_copy(
        update={
            "resources": tuple(
                r.model_copy(update={"p": PowerInterval(low=r.p.low, high=min(r.p.high, a))})
                if r.kind in ("wind", "pv")
                else r
                for r, a in zip(region.devices.resources, f.available_mw, strict=True)
            )
        }
    )


def sum_interval(xs: tuple[PowerInterval, ...]) -> PowerInterval:
    return PowerInterval(
        low=lower(sum((F(x.low) for x in xs), F(0))),
        high=upper(sum((F(x.high) for x in xs), F(0))),
    )


def nodal_demands(
    region: ClusterRegionDomain,
    box: DeviceBox,
    f: ClusterForecast,
    *,
    exclude_storage: bool = False,
) -> tuple[tuple[PowerInterval, ...], tuple[PowerInterval, ...]]:
    axes: list[tuple[PowerInterval, ...]] = []
    for reactive, loads, values in (
        (False, f.load_p_mw, box.p_mw),
        (True, f.load_q_mvar, box.q_mvar),
    ):
        rows: list[PowerInterval] = []
        for bus, load in zip(region.network.buses, loads, strict=True):
            ids = [
                i
                for i, r in enumerate(region.devices.resources)
                if r.bus == bus and not (exclude_storage and not reactive and r.kind == "storage")
            ]
            rows.append(
                PowerInterval(
                    low=lower(F(load.low) - sum((F(values[i].high) for i in ids), F(0))),
                    high=upper(F(load.high) - sum((F(values[i].low) for i in ids), F(0))),
                )
            )
        axes.append(tuple(rows))
    return axes[0], axes[1]


def certify_joint_boxes(
    domain: ClusterSafetyDomain, boxes: tuple[DeviceBox, ...], minute: int
) -> tuple[tuple[ACBoxCertificate, ...], PowerInterval, PowerInterval]:
    if len(boxes) != len(domain.regions):
        raise ValueError("joint path region axis differs")
    certificates: list[ACBoxCertificate] = []
    for r, box in zip(domain.regions, boxes, strict=True):
        p, q = nodal_demands(r, box, forecast_at(r, minute))
        c = refine_ac_balance_certificate(
            r.network, certify_ac_box(r.network, p, q), sum_interval(p), sum_interval(q)
        )
        require_ac_certificate(c, r.region, minute, r.network.pf_min, "interval AC unproven")
        certificates.append(c)
    ps = tuple(c.pcc_p_mw for c in certificates if c.pcc_p_mw is not None)
    qs = tuple(c.pcc_q_mvar for c in certificates if c.pcc_q_mvar is not None)
    p, q = certify_joint_pcc(ps, qs, domain.import_limit_mw, domain.pf_target, minute)
    return tuple(certificates), p, q


def certify_joint_pcc(
    ps: tuple[PowerInterval, ...], qs: tuple[PowerInterval, ...],
    import_limit_mw: float, pf_target: float, minute: int,
) -> tuple[PowerInterval, PowerInterval]:
    p, q = sum_interval(ps), sum_interval(qs)
    if F(p.high) > F(import_limit_mw):
        raise NetworkEnvelopeFailure("joint continuous import capacity unproven", None, minute, p=p)
    pf = F(pf_target)
    if p.low < 0 or max(abs(F(q.low)), abs(F(q.high))) ** 2 * pf**2 > F(p.low) ** 2 * (1 - pf**2):
        raise PowerFactorEnvelopeFailure("joint continuous power factor unproven", None, minute,
                                         pf_target, p, q)
    return p, q


def enclose_cluster_cost_power(
    domain: ClusterSafetyDomain, boxes: tuple[DeviceBox, ...], minute: int
) -> tuple[PowerInterval, PowerInterval]:
    """Only mathematical power bounds, for an explicitly ablated cost model."""
    if len(boxes) != len(domain.regions):
        raise ValueError("cost enclosure region axis differs")
    active: list[PowerInterval] = []
    reactive: list[PowerInterval] = []
    for region, box in zip(domain.regions, boxes, strict=True):
        p, q = nodal_demands(region, box, forecast_at(region, minute))
        enclosure = enclose_ac_power(region.network, p, q)
        if not enclosure.enclosed or enclosure.pcc_p_mw is None or enclosure.pcc_q_mvar is None:
            raise ValueError(
                region.region + " mathematical AC cost enclosure unproven: " + enclosure.reason
            )
        active.append(enclosure.pcc_p_mw)
        reactive.append(enclosure.pcc_q_mvar)
    return sum_interval(tuple(active)), sum_interval(tuple(reactive))

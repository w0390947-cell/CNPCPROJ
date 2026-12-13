"""Full AC and joint limits, shared by ordinary, backup and terminal paths."""

# pyright: strict
from collections import OrderedDict
from fractions import Fraction as F
from hashlib import sha256
from typing import TypeVar

from oilfield_energy.kernel.enclosures import lower, upper
from oilfield_energy.modules.power_flow.api import (
    certify_ac_box,
    certify_affine_ac_path,
    enclose_ac_power,
    receiving_active_lower_bounds,
    refine_ac_balance_certificate,
    require_ac_certificate,
)
from oilfield_energy.modules.power_flow.contracts import (
    ACBoxCertificate,
    ACPathCertificate,
    NetworkEnvelopeFailure,
    PowerFactorEnvelopeFailure,
    PowerInterval,
)
from oilfield_energy.modules.resources.contracts import (
    DeviceBox,
    DeviceModel,
    DeviceTransition,
)

from .contracts_safety import ClusterForecast, ClusterRegionDomain, ClusterSafetyDomain

_RegionalACCertificate = TypeVar("_RegionalACCertificate", bound=ACBoxCertificate | ACPathCertificate)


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
        self._regional: OrderedDict[
            tuple[int, int, tuple[PowerInterval, ...], tuple[PowerInterval, ...]], ACBoxCertificate,
        ] = OrderedDict()
        self._receiving: OrderedDict[
            tuple[
                int, int, tuple[PowerInterval, ...], tuple[PowerInterval, ...], tuple[PowerInterval, ...],
                tuple[PowerInterval, ...], tuple[PowerInterval, ...],
            ], tuple[tuple[int, float], ...],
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
        checked = self._check_regions(boxes, minute)
        self._entries[key] = checked
        # Memory bound only: eviction changes work, not mathematical coverage.
        if len(self._entries) > 512:
            self._entries.popitem(last=False)
        return checked

    def _check_regions(
        self, boxes: tuple[DeviceBox, ...], minute: int,
    ) -> tuple[tuple[ACBoxCertificate, ...], PowerInterval, PowerInterval]:
        domain = self.domain
        if len(boxes) != len(domain.regions):
            raise ValueError("joint path region axis differs")
        keys = tuple((minute, i, box.p_mw, box.q_mvar) for i, box in enumerate(boxes))
        if not any(key in self._regional for key in keys):
            checked = certify_joint_boxes(domain, boxes, minute)
        else:
            proofs = tuple(
                self._regional.get(key) or _certify_region_box(region, box, forecast_at(region, minute), minute)
                for key, region, box in zip(keys, domain.regions, boxes, strict=True)
            )
            checked = _certify_regional_pcc(domain, proofs, minute)
        for key, proof in zip(keys, checked[0], strict=True):
            self._regional[key] = proof
            self._regional.move_to_end(key)
        while len(self._regional) > 2048:
            self._regional.popitem(last=False)
        return checked

    def receiving(
        self, index: int, transition: DeviceTransition, minute: int,
        certificate: ACBoxCertificate | ACPathCertificate,
    ) -> dict[int, float]:
        """Include both oriented endpoints, successor load clock and certified currents."""
        key = (
            minute, index, transition.initial.p_mw, transition.initial.q_mvar,
            transition.endpoint.p_mw, transition.endpoint.q_mvar, certificate.branch_current_pu_bounds,
        )
        cached = self._receiving.get(key)
        if cached is not None:
            self._receiving.move_to_end(key)
            return dict(cached)
        checked = certify_regional_receiving(self.domain.regions[index], transition, minute, certificate)
        self._receiving[key] = tuple(checked.items())
        if len(self._receiving) > 2048:
            self._receiving.popitem(last=False)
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
    forecasts = tuple(forecast_at(region, minute) for region in domain.regions)
    return _certify_forecast_boxes(domain, boxes, forecasts, minute)


def certify_cluster_forecast_hull(
    domain: ClusterSafetyDomain, boxes: tuple[DeviceBox, ...], start: int, stop: int,
) -> tuple[tuple[ACBoxCertificate, ...], PowerInterval, PowerInterval]:
    """Prove a fixed dispatch over the union of published minute load boxes."""
    if not 0 <= start < stop or any(stop > len(region.forecasts) for region in domain.regions):
        raise ValueError("forecast hull must lie on the joint planning clock")

    def hull(loads: tuple[tuple[PowerInterval, ...], ...]) -> tuple[PowerInterval, ...]:
        return tuple(
            PowerInterval(low=min(value.low for value in bus), high=max(value.high for value in bus))
            for bus in zip(*loads, strict=True)
        )

    forecasts: list[ClusterForecast] = []
    for region in domain.regions:
        block = region.forecasts[start:stop]
        forecasts.append(block[0].model_copy(update={
            "load_p_mw": hull(tuple(row.load_p_mw for row in block)),
            "load_q_mvar": hull(tuple(row.load_q_mvar for row in block)),
        }))
    return _certify_forecast_boxes(domain, boxes, tuple(forecasts), start)


def _certify_forecast_boxes(
    domain: ClusterSafetyDomain, boxes: tuple[DeviceBox, ...], forecasts: tuple[ClusterForecast, ...], minute: int,
) -> tuple[tuple[ACBoxCertificate, ...], PowerInterval, PowerInterval]:
    if len(boxes) != len(domain.regions):
        raise ValueError("joint path region axis differs")
    certificates = tuple(
        _certify_region_box(r, box, forecast, minute)
        for r, box, forecast in zip(domain.regions, boxes, forecasts, strict=True)
    )
    return _certify_regional_pcc(domain, certificates, minute)


def _certify_region_box(
    region: ClusterRegionDomain, box: DeviceBox, forecast: ClusterForecast, minute: int,
) -> ACBoxCertificate:
    p, q = nodal_demands(region, box, forecast)
    certificate = refine_ac_balance_certificate(
        region.network, certify_ac_box(region.network, p, q), sum_interval(p), sum_interval(q)
    )
    require_ac_certificate(certificate, region.region, minute, region.network.pf_min, "interval AC unproven")
    return certificate


def certify_joint_affine_transitions(
    domain: ClusterSafetyDomain, transitions: tuple[DeviceTransition, ...], minute: int
) -> tuple[tuple[ACBoxCertificate | ACPathCertificate, ...], PowerInterval, PowerInterval]:
    """Recheck the shared-time device paths under the original forecast and limits."""
    certificates: list[ACBoxCertificate | ACPathCertificate] = []
    for region, transition in zip(domain.regions, transitions, strict=True):
        forecast = forecast_at(region, minute)
        first_p, first_q = nodal_demands(region, transition.initial, forecast)
        final_p, final_q = nodal_demands(region, transition.endpoint, forecast)
        certificate = certify_affine_ac_path(
            region.network, first_p, first_q, final_p, final_q,
            maximum_bisections=domain.policy.finite_affine_ac_bisections,
        )
        if isinstance(certificate, ACBoxCertificate):
            require_ac_certificate(
                certificate, region.region, minute, region.network.pf_min, "affine interval AC unproven"
            )
        certificates.append(certificate)
    return _certify_regional_pcc(domain, tuple(certificates), minute)


def certify_regional_receiving(
    region: ClusterRegionDomain, transition: DeviceTransition, minute: int,
    certificate: ACBoxCertificate | ACPathCertificate,
) -> dict[int, float]:
    """Prove declared receiving directions through the outgoing path and next load opening."""
    forecast = forecast_at(region, minute)
    first, _ = nodal_demands(region, transition.initial, forecast)
    last, _ = nodal_demands(region, transition.endpoint, forecast)
    parents = region.required_parent_receiving_branches
    bounds = receiving_active_lower_bounds(
        region.network, first, last, certificate.branch_current_pu_bounds, parent_terminals=parents,
    )
    results = {i: bounds[i] for i in region.receiving_scope}
    following = forecast_at(region, minute + 1)
    if (forecast.load_p_mw, forecast.load_q_mvar) != (following.load_p_mw, following.load_q_mvar):
        p, q = nodal_demands(region, transition.endpoint, following)
        opening = certify_ac_box(region.network, p, q)
        require_ac_certificate(opening, region.region, minute, region.network.pf_min, "AC at following load opening unproven")
        closing_bounds = receiving_active_lower_bounds(
            region.network, p, p, opening.branch_current_pu_bounds, parent_terminals=parents,
        )
        results = {i: min(value, closing_bounds[i]) for i, value in results.items()}
    for index, minimum in results.items():
        if minimum < 0:
            raise NetworkEnvelopeFailure(
                f"branch {index} receiving power unproven ({minimum:.9g} MW)"
                + (" at parent terminal" if index in parents else ""), region.region, minute,
            )
    return results


def _certify_regional_pcc(
    domain: ClusterSafetyDomain, certificates: tuple[_RegionalACCertificate, ...], minute: int
) -> tuple[tuple[_RegionalACCertificate, ...], PowerInterval, PowerInterval]:
    ps = tuple(c.pcc_p_mw for c in certificates if c.pcc_p_mw is not None)
    qs = tuple(c.pcc_q_mvar for c in certificates if c.pcc_q_mvar is not None)
    p, q = certify_joint_pcc(ps, qs, domain.import_limit_mw, domain.pf_target, minute)
    return certificates, p, q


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

"""Choose a minute-zero operating point and independently certify its device and AC limits."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from fractions import Fraction
from math import acos, isfinite, tan
from time import monotonic

import numpy as np
from numpy.typing import NDArray

from oilfield_energy.modules.power_flow.api import downstream_buses, radial_point_observation
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.api import point_box, validate_device_box
from oilfield_energy.modules.resources.contracts import (
    InitialSources,
    MultiDeviceState,
    StartupAssessment,
)

from .contracts_unified import SingleForecastEnvelope, UnifiedDomain
from .network import unified_network_box

Vector = NDArray[np.float64]
SearchPoint = Callable[
    [Vector, Sequence[tuple[float, float]], Callable[[Vector], Vector]],
    tuple[Vector, str, dict[str, float]],
]
JointCertificate = Callable[
    [tuple[PowerInterval, ...], tuple[PowerInterval, ...], float, float, int],
    tuple[PowerInterval, PowerInterval],
]
StartupCandidateCheck = Callable[
    [tuple[MultiDeviceState, ...], tuple[StartupAssessment, ...]], None
]


@dataclass(frozen=True)
class StartupInputs:
    domain: UnifiedDomain
    observed: SingleForecastEnvelope
    seed: MultiDeviceState
    bounds: tuple[tuple[float, float], ...]
    preferred: tuple[float, ...]
    sources: dict[str, InitialSources]


def _state(region: StartupInputs, values: Vector) -> MultiDeviceState:
    return region.seed.model_copy(
        update={"p_mw": tuple(values[::2]), "q_mvar": tuple(values[1::2])}
    )


def _assess(
    region: StartupInputs, state: MultiDeviceState, sources: dict[str, InitialSources]
) -> StartupAssessment:
    box = point_box(state)
    cert = unified_network_box(region.domain, box, region.observed)
    failures = [] if cert.certified else [cert.reason]
    try:
        validate_device_box(region.domain.devices, box)
    except ValueError as error:
        failures.append(str(error))
    actual = {g.resource_id: g.minimum_available_mw for g in region.observed.generation}
    for r, p in zip(region.domain.devices.resources, state.p_mw, strict=True):
        if r.resource_id in actual and p > actual[r.resource_id]:
            failures.append(f"{r.resource_id} 初始有功超过当时可用功率")
    return StartupAssessment(
        sources=sources,
        certified=not failures,
        reason="，".join(failures),
        pcc_mw=cert.pcc_p_mw,
        pcc_mvar=cert.pcc_q_mvar,
    )


def _opening_overload(region: StartupInputs) -> str:
    """Prove unavoidable active overload even with zero losses and unrestricted Q."""
    net = region.domain.network
    demand = {row.bus: Fraction(row.p_mw.low) for row in region.observed.loads}
    for device, (_, maximum) in zip(region.domain.devices.resources, region.bounds[::2], strict=True):
        demand[device.bus] -= Fraction(maximum)
    for branch, subtree in zip(net.branches, downstream_buses(net), strict=True):
        # Real series losses are nonnegative. A receiving-end MW lower
        # bound above the MVA rating rules out every feasible startup.
        active = sum((demand[net.buses[i]] for i in subtree), Fraction())
        gap = active - Fraction(branch.rating_mva)
        if gap > 0:
            watts = int(gap * 1_000_000)
            detail = f"至少超出 {watts} W" if watts else "超出不足 1 W"
            return (
                f"启动时支路 {net.buses[branch.parent]} → {net.buses[branch.child]} "
                f"按下游最小负荷和最大可用出力计算，忽略网损的有功下界仍{detail}"
                f"（容量 {branch.rating_mva:g} MVA）。"
            )
    return ""


def _needs_branch_reserve(region: StartupInputs, initial: MultiDeviceState) -> bool:
    if not region.domain.receiving_branches:
        return False
    certificate = unified_network_box(region.domain, point_box(initial), region.observed)
    return bool(certificate.branch_mva_upper) and any(
        mva >= 0.99 * line.rating_mva for mva, line in zip(
            certificate.branch_mva_upper, region.domain.network.branches, strict=True
        )
    )


def _proposal_margins(
    region: StartupInputs, values: Vector, branch_fraction: float,
) -> tuple[list[float], float, float]:
    net = region.domain.network
    loads = {row.bus: row for row in region.observed.loads}
    p = [loads[bus].p_mw.low for bus in net.buses]
    q = [loads[bus].q_mvar.low for bus in net.buses]
    margins: list[float] = []
    for i, r in enumerate(region.domain.devices.resources):
        real, reactive = values[2 * i : 2 * i + 2]
        bus = net.buses.index(r.bus)
        p[bus] -= real
        q[bus] -= reactive
        if any(lo < hi for lo, hi in region.bounds[2 * i : 2 * i + 2]):
            margins.append(1 - (real / r.s_mva) ** 2 - (reactive / r.s_mva) ** 2)
            if r.q_over_p is not None and (r.q_over_p or r.q.low != r.q.high):
                margins.extend(
                    (
                        (r.q_over_p * real - reactive) / r.s_mva,
                        (r.q_over_p * real + reactive) / r.s_mva,
                    )
                )
    receiving = region.domain.receiving_branches
    obs = radial_point_observation(net, tuple(p), tuple(q), branch_powers=bool(receiving))
    margins.extend(obs.receiving_p_mw[i] / net.base_mva for i in receiving)
    slope = tan(acos(net.pf_min))
    margins.extend(
        v / net.base_mva
        for v in (
            obs.pcc_p_mw - net.pcc_min_mw,
            net.pcc_max_mw - obs.pcc_p_mw,
        )
    )
    if net.enforce_power_factor:
        margins.extend(
            (
                (slope * obs.pcc_p_mw - obs.pcc_q_mvar) / net.base_mva,
                (slope * obs.pcc_p_mw + obs.pcc_q_mvar) / net.base_mva,
            )
        )
    for v in obs.voltage_pu:
        margins.extend((v - net.voltage_min_pu, net.voltage_max_pu - v))
    for b, s, t in zip(net.branches, obs.sending_mva, obs.receiving_mva, strict=True):
        margins.extend((branch_fraction - s / b.rating_mva, branch_fraction - t / b.rating_mva))
    return margins, obs.pcc_p_mw, obs.pcc_q_mvar


def _balance_startup_reactive_power(
    region: StartupInputs,
    values: Vector,
    reading: PowerInterval | None,
) -> None:
    """Propose local SVG setpoints from the signed AC PCC reactive reading."""
    if reading is None:
        return
    residual = (reading.low + reading.high) / 2
    for i, device in enumerate(region.domain.devices.resources):
        q_index = 2 * i + 1
        low, high = region.bounds[q_index]
        if device.kind != "svg" or low == high:
            continue
        previous = values[q_index]
        values[q_index] = min(high, max(low, previous + residual))
        residual -= values[q_index] - previous


def initialize_fleets(
    regions: tuple[StartupInputs, ...],
    seconds: float,
    joint_limits: tuple[float, float] | None,
    certify_joint_pcc: JointCertificate,
    search_point: SearchPoint,
    *,
    check_candidate: StartupCandidateCheck | None = None,
) -> tuple[tuple[MultiDeviceState, ...], tuple[StartupAssessment, ...]]:
    """Keep each declared scalar exact, search only free coordinates, check every accepted point."""
    if not regions or not isfinite(seconds) or seconds <= 0:
        raise ValueError("startup requires at least one region and a positive finite search budget")
    deadline = monotonic() + seconds
    bounds = [b for r in regions for b in r.bounds]
    seed = np.asarray([v for r in regions for v in r.preferred], dtype=float)
    offsets = np.cumsum([0, *(len(r.bounds) for r in regions)])
    slices = [slice(i, j) for i, j in zip(offsets[:-1], offsets[1:], strict=True)]

    def assess(
        values: Vector, method: str, settings: dict[str, float] | None = None
    ) -> tuple[tuple[MultiDeviceState, ...], tuple[StartupAssessment, ...]]:
        states = tuple(_state(r, values[s]) for r, s in zip(regions, slices, strict=True))
        checks = tuple(
            _assess(r, state, r.sources) for r, state in zip(regions, states, strict=True)
        )
        if joint_limits and not all(c.certified for c in checks):
            other = "；".join(
                f"{r.domain.network.network_id} {c.reason}"
                for r, c in zip(regions, checks, strict=True)
                if not c.certified
            )
            checks = tuple(
                c
                if not c.certified
                else c.model_copy(
                    update={
                        "certified": False,
                        "reason": "集群其他区域未通过启动校核。" + other,
                    }
                )
                for c in checks
            )
        elif joint_limits:
            try:
                certify_joint_pcc(
                    tuple(c.pcc_mw for c in checks if c.pcc_mw is not None),
                    tuple(c.pcc_mvar for c in checks if c.pcc_mvar is not None),
                    *joint_limits,
                    0,
                )
            except ValueError as error:
                checks = tuple(
                    c.model_copy(update={"certified": False, "reason": str(error)}) for c in checks
                )
        checks = tuple(
            c.model_copy(
                update={
                    "proposal_method": method,
                    "search_settings": {
                        "time_limit_seconds": seconds,
                        **(settings or {}),
                    },
                }
            )
            for c in checks
        )
        if check_candidate is not None and all(c.certified for c in checks):
            try:
                check_candidate(states, checks)
            except ValueError as error:
                checks = tuple(
                    c.model_copy(update={"certified": False, "reason": str(error)}) for c in checks
                )
        return states, checks

    original = assess(seed, "bounded_initial_values")
    if all(c.certified for c in original[1]):
        return original
    overloads = tuple(_opening_overload(r) for r in regions)
    if any(overloads):
        return original[0], tuple(
            c.model_copy(update={"certified": False, "reason": f"{c.reason} {reason}".strip()})
            if reason else c
            for c, reason in zip(original[1], overloads, strict=True)
        )
    free = [i for i, (lo, hi) in enumerate(bounds) if lo < hi]
    if not free:
        return original
    candidate = seed.copy()
    if check_candidate is not None and monotonic() < deadline:
        for region, span, check in zip(regions, slices, original[1], strict=True):
            _balance_startup_reactive_power(region, candidate[span], check.pcc_mvar)
        if not np.array_equal(candidate, seed):
            checked = assess(candidate, "startup_reactive_balance")
            if all(c.certified for c in checked[1]):
                return checked
    # Try progressively curtailed renewable seeds before searching all free P and Q together.
    renewable = [
        s.start + 2 * i
        for r, s in zip(regions, slices, strict=True)
        for i, d in enumerate(r.domain.devices.resources)
        if d.kind in ("wind", "pv") and s.start + 2 * i in free
    ]
    for fraction in (0.75, 0.5, 0.25, 0.0):
        if monotonic() >= deadline or not renewable:
            break
        candidate[renewable] = seed[renewable] * fraction
        checked = assess(candidate, "renewable_curtailment", {"starting_power_fraction": fraction})
        if all(c.certified for c in checked[1]):
            return checked

    def expand(x: Vector) -> Vector:
        values = seed.copy()
        values[free] = x
        return values

    # A congested single-grid opening may need headroom for the first
    # continuous AC path. Keep original bounds for joint searches.
    reserve = len(regions) == 1 and joint_limits is None and _needs_branch_reserve(
        regions[0], original[0][0]
    )
    branch_fraction = 1.0

    def margins(x: Vector) -> Vector:
        if monotonic() >= deadline:
            raise TimeoutError
        values = expand(x)
        result: list[float] = []
        p_total = q_total = 0.0
        for r, s in zip(regions, slices, strict=True):
            local, p, q = _proposal_margins(r, values[s], branch_fraction)
            result.extend(local)
            p_total += p
            q_total += q
        if joint_limits:
            limit, pf = joint_limits
            floor = tan(acos(pf)) * p_total
            result.extend(v / limit for v in (limit - p_total, floor - q_total, floor + q_total))
        return np.asarray(result)

    # The shared slack rewards interior points without excluding exact-boundary solutions.
    # It is used to propose candidates; all acceptance uses the original physical certificates.
    why = ""
    for branch_fraction in ((0.99, 1.0) if reserve else (1.0,)):
        try:
            point, why, settings = search_point(candidate[free], [bounds[i] for i in free], margins)
            if branch_fraction < 1:
                settings = {**settings, "branch_rating_fraction": branch_fraction}
            checked = assess(expand(point), "slsqp", settings)
            if all(c.certified for c in checked[1]):
                return checked
            why = f"{why}。候选未通过校核：" + "；".join(
                c.reason for c in checked[1] if not c.certified
            )
        except (TimeoutError, FloatingPointError, ValueError) as error:
            why = "达到启动求解时限" if isinstance(error, TimeoutError) else str(error)
        if monotonic() >= deadline:
            break
    return original[0], tuple(
        c.model_copy(
            update={
                "certified": False,
                "reason": f"未找到通过校核的初始状态。{c.reason} {why}".strip(),
            }
        )
        for c in original[1]
    )

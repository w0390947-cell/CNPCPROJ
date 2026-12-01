# pyright: strict
"""Fixed E5 request families and paired state diagnostics."""

from random import Random
from math import sqrt
from typing import Literal
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.resources.contracts import TubeState
from oilfield_energy.workflows.cluster_execution.api import certify_full_reserve_box
from oilfield_energy.workflows.cluster_execution.api import certify_cluster_joint_boxes
from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyDomain
from .contracts import StudyInput, Frame, DeadlineTask, Method, ServiceClaim
from .contracts_experiment import ServiceRequest
from .library import basic_deadline
from .services import service_admission

RequestFamily = Literal[
    "positive", "negative", "reversal", "alternating", "random_walk"
]


def request_sequence(
    domain: ClusterSafetyDomain,
    family: str,
    seed: int,
    opposite: bool = False,
    *,
    random_family: int = 0,
) -> tuple[tuple[float, ...], ...]:
    if family not in ("positive", "negative", "reversal", "alternating", "random_walk"):
        raise ValueError("unknown frozen request family")
    assert domain.delivery_policy is not None and domain.reserve_policy is not None
    rng = Random(
        seed if random_family == 0 else f"paper-service-v1:{seed}:{random_family}"
    )
    level = 0.0
    rows: list[tuple[float, ...]] = []
    for k in range(
        domain.reserve_policy.support_minutes + domain.delivery_policy.response_minutes
    ):
        desired = (
            1.0
            if family == "positive"
            else -1.0
            if family == "negative"
            else (1.0 if k < 8 else -1.0)
            if family == "reversal"
            else (0.0, 0.5, 1.0, 0.5, 0.0, -0.5, -1.0, -0.5)[k % 8]
            if family == "alternating"
            else max(-1.0, min(1.0, level + rng.uniform(-0.5, 0.5)))
        )
        slew = domain.delivery_policy.activation_slew_fraction_per_minute
        level = min(level + slew, max(level - slew, desired))
        rows.append(
            tuple(
                level * r.required_reserve_mw * (-1 if opposite and i % 2 else 1)
                for i, r in enumerate(domain.regions)
            )
        )
    return tuple(rows)


def service_offers(
    domain: ClusterSafetyDomain,
    family: str,
    seed: int,
    opposite: bool,
    second_minute: int | None = None,
    *,
    random_family: int = 0,
) -> tuple[ServiceRequest, ...]:
    sequence = request_sequence(
        domain, family, seed, opposite, random_family=random_family
    )
    return (
        ServiceRequest(call_id="primary", start_minute=0, requests_mw=sequence),
    ) + (
        (
            ServiceRequest(
                call_id="second", start_minute=second_minute, requests_mw=sequence
            ),
        )
        if second_minute is not None
        else ()
    )


def compare_service_claims(
    study: StudyInput, frames: tuple[Frame, ...]
) -> tuple[ServiceClaim, ...]:
    records: list[ServiceClaim] = []
    for frame in frames:
        boxes = tuple(point_box(s) for s in frame.states)
        network, reason = "passed", ""
        try:
            certify_cluster_joint_boxes(study.domain, boxes, frame.minute)
        except ValueError as exc:
            network, reason = "unknown", str(exc)
        basic = all(
            basic_deadline(
                study,
                boxes,
                DeadlineTask(
                    task_id=r.region,
                    region=r.region,
                    direction="up",
                    released_minute=frame.minute,
                    deadline_minute=frame.minute,
                    required_mw=r.required_reserve_mw,
                ),
            ).verdict
            == "passed"
            for r in study.domain.regions
        )
        full = False
        try:
            certify_full_reserve_box(study.domain, boxes, frame.minute, study.terminal)
            full = True
        except ValueError:
            pass
        admissions: list[tuple[str, bool, str]] = []
        methods: tuple[Method, ...] = (
            "P-common",
            "B1-common",
            "B2-common",
            "B3-common",
        )
        for method in methods:
            try:
                service_admission(study, frame, method)
                admissions.append((method, True, ""))
            except ValueError as exc:
                admissions.append((method, False, str(exc)))
        records.append(
            ServiceClaim(
                frame=frame,
                basic_device_claim=basic,
                full_verdict="passed" if full else "unknown",
                admissions=tuple(admissions),
                current_network=network,
                network_reason=reason,
            )
        )
    return tuple(records)


def service_state_frames(study: StudyInput) -> tuple[tuple[str, Frame], ...]:
    """Predeclared E5a samples; failed/unknown boundary states are never dropped."""
    output: list[tuple[str, Frame]] = []
    for label, energy, power, reactive in (
        ("standby", None, None, None),
        ("low-energy", 0.0, 0.0, 0.0),
        ("strong-charge", 0.5, -0.8, 0.0),
        ("capacity-circle", 0.5, 0.0, 0.99),
        ("pf-positive", 0.5, 0.0, 0.5),
        ("pf-negative", 0.5, 0.0, -0.5),
    ):
        states: list[TubeState] = []
        for r in study.domain.regions:
            s = r.initial
            i = next(
                i for i, x in enumerate(r.devices.resources) if x.kind == "storage"
            )
            x = r.devices.resources[i]
            p, q = list(s.p_mw), list(s.q_mvar)
            if power is not None:
                p[i] = power * (x.p.high if power >= 0 else -x.p.low)
            if reactive is not None:
                q[i] = reactive * min(x.s_mva, x.q.high if reactive >= 0 else -x.q.low)
            if label == "capacity-circle":
                p[i] = 0.99 * min(x.p.high, x.s_mva)
            if label in ("capacity-circle", "pf-positive", "pf-negative"):
                for j, device in enumerate(r.devices.resources):
                    if device.q.low == device.q.high == 0:
                        continue
                    level = (
                        0.99
                        if label == "capacity-circle"
                        else 0.5
                        if label == "pf-positive"
                        else -0.5
                    )
                    cap = sqrt(max(0.0, device.s_mva**2 - p[j] ** 2))
                    q[j] = level * min(
                        cap, device.q.high if level >= 0 else -device.q.low
                    )
            e = (
                s.energy_mwh
                if energy is None
                else r.devices.energy_mwh.low
                + energy * (r.devices.energy_mwh.high - r.devices.energy_mwh.low)
            )
            states.append(
                s.model_copy(
                    update={"p_mw": tuple(p), "q_mvar": tuple(q), "energy_mwh": e}
                )
            )
        output.append(
            (
                label,
                Frame(
                    minute=0,
                    states=tuple(states),
                    observed=study.observations[0],
                    tasks=(),
                ),
            )
        )
    return tuple(output)

"""Full call and common-return certificate for an entire deadline state box.

Separate from v6 response/support observations. This conservative construction
does not recursively require every node of the return to admit another call.
"""

# pyright: strict
from oilfield_energy.modules.resources.api import validate_device_box
from oilfield_energy.modules.resources.contracts import TubeBox, TubeCommand

from .contracts_safety import ClusterReserveEvent, ClusterSafetyDomain
from .safety_certificates import (
    TerminalCertificateCache,
    certify_continuation,
    certify_terminal,
)
from .safety_network import certify_joint_boxes, model_at
from .safety_reserve import certify_state_reserve


def certify_full_reserve_box(
    domain: ClusterSafetyDomain,
    boxes: tuple[TubeBox, ...],
    minute: int,
    terminal: tuple[TubeCommand, ...],
    *,
    terminal_verifier: TerminalCertificateCache | None = None,
) -> ClusterReserveEvent:
    """Prove response/support, all call-ending states, and one fixed return.

    Failure means unproven, not physical infeasibility. Current non-storage P/Q
    are frozen by the causal call policy; uncertainty in them is kept in boxes.
    The inherited stronger call-envelope response/support condition is retained.
    """
    if minute < 0 or len(boxes) != len(domain.regions):
        raise ValueError("full reserve requires aligned states and absolute clock")
    certificate = certify_state_reserve(domain, boxes, minute)
    if certificate is None or certificate.status != "certified":
        raise ValueError("full reserve response/support unproven")
    if domain.reserve_policy is None or domain.delivery_policy is None:
        raise ValueError("full reserve requires a declared product")
    duration = domain.reserve_policy.support_minutes + domain.delivery_policy.response_minutes
    post: list[TubeBox] = []
    for region, box, service in zip(domain.regions, boxes, certificate.regions, strict=True):
        i = next(i for i, r in enumerate(region.devices.resources) if r.kind == "storage")
        p = list(box.p_mw)
        p[i] = service.storage_power_mw
        post.append(box.model_copy(update={"p_mw": tuple(p), "energy_mwh": service.energy_mwh}))
    enclosure = tuple(post)
    for k in range(minute, minute + duration + 1):
        for region, box in zip(domain.regions, enclosure, strict=True):
            validate_device_box(model_at(region, k), box)
        certify_joint_boxes(domain, enclosure, k)
        remaining = certify_state_reserve(domain, enclosure, k)
        if remaining is None or remaining.status != "certified":
            raise ValueError("full call envelope response/support unproven")
    digest = (terminal_verifier or certify_terminal)(domain, terminal)
    successor = certify_continuation(
        domain,
        enclosure,
        minute + duration,
        terminal,
        digest,
        enforce_legacy_reserve_gate=False,
    )
    return ClusterReserveEvent(
        number=1,
        start_minute=minute,
        end_minute=minute + duration,
        certificate=certificate,
        successor=successor,
    )

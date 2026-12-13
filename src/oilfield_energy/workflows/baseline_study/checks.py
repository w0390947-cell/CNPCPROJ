# pyright: strict
"""Explicit offline ablations; external plant and evaluator retain full checks."""

from oilfield_energy.modules.resources.api import (
    certify_device_transition,
    check_device_endpoint_transition,
    validate_device_box,
)
from oilfield_energy.modules.resources.contracts import TubeBox, TubeCommand
from oilfield_energy.workflows.cluster_execution.api import (
    TerminalCertificateCache,
    certify_cluster_joint_boxes,
    certify_cluster_physical_step,
    certify_cluster_state_reserve,
    certify_cluster_terminal,
    cluster_model_at,
    construct_continuation_steps,
    enclose_cluster_cost_power,
)
from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyDomain

from .contracts_experiment import Profile
from .contracts_paths import ReserveTrial, TrialPath, TrialStep
from .physical_scope import single_storage_boxes


def trial_step(
    domain: ClusterSafetyDomain,
    boxes: tuple[TubeBox, ...],
    commands: tuple[TubeCommand, ...],
    minute: int,
    profile: Profile,
) -> TrialStep:
    if profile in ("full", "A1"):
        return TrialStep.model_validate(
            certify_cluster_physical_step(domain, boxes, commands, minute).model_dump()
        )
    transition = (
        check_device_endpoint_transition
        if profile in ("A2-E", "A2-EN")
        else certify_device_transition
    )
    results = tuple(
        transition(cluster_model_at(r, minute), b, u)
        for r, b, u in zip(domain.regions, boxes, commands, strict=True)
    )
    endpoints, paths = (
        single_storage_boxes(tuple(x.endpoint for x in results)),
        single_storage_boxes(tuple(x.path for x in results)),
    )
    for r, b in zip(domain.regions, endpoints, strict=True):
        validate_device_box(cluster_model_at(r, minute + 1), b)
    start_networks = ()
    if profile in ("A2-N", "A2-EN"):
        start_networks, _, _ = certify_cluster_joint_boxes(domain, boxes, minute)
        networks, _, _ = certify_cluster_joint_boxes(domain, endpoints, minute)
        # Cost bounds still enclose the whole trajectory, but do not impose
        # deleted engineering limits. AC existence remains necessary for a cost.
        relaxed = domain.model_copy(
            update={
                "import_limit_mw": 1e12,
                "pf_target": 1e-9,
                "regions": tuple(
                    r.model_copy(
                        update={
                            "network": r.network.model_copy(
                                update={
                                    "voltage_min_pu": 1e-6,
                                    "voltage_max_pu": 1e6,
                                    "pcc_min_mw": 0.0,
                                    "pcc_max_mw": 1e12,
                                    "pf_min": 1e-9,
                                    "branches": tuple(
                                        b.model_copy(update={"rating_mva": 1e12})
                                        for b in r.network.branches
                                    ),
                                }
                            )
                        }
                    )
                    for r in domain.regions
                ),
            }
        )
        try:
            # Preserve cost bounds of previously successful archived A2 paths.
            _, p, q = certify_cluster_joint_boxes(relaxed, paths, minute)
        except ValueError:
            # The old near-zero engineering voltage limit can destroy the
            # uniqueness bound even for a fully safe network. Costing needs
            # a mathematical AC enclosure, not deleted engineering constraints.
            p, q = enclose_cluster_cost_power(domain, paths, minute)
    else:
        networks, p, q = certify_cluster_joint_boxes(domain, paths, minute)
    return TrialStep(
        scope=profile,
        minute=minute,
        endpoints=endpoints,
        paths=paths,
        networks=networks,
        start_networks=start_networks,
        pcc_p_mw=p,
        pcc_q_mvar=q,
    )


def trial_return(
    domain: ClusterSafetyDomain,
    boxes: tuple[TubeBox, ...],
    minute: int,
    terminal: tuple[TubeCommand, ...],
    profile: Profile,
    *,
    terminal_verifier: TerminalCertificateCache | None = None,
) -> TrialPath:
    digest = (terminal_verifier or certify_cluster_terminal)(domain, terminal)
    commands, steps, end = construct_continuation_steps(
        domain,
        boxes,
        minute,
        terminal,
        checker=lambda d, b, u, k: trial_step(d, single_storage_boxes(b), u, k, profile),
    )
    return TrialPath(
        scope="full" if profile in ("full", "A1") else profile,
        context_id=domain.context_id,
        start_minute=minute,
        initial=boxes,
        commands=commands,
        steps=steps,
        terminal=single_storage_boxes(end),
        terminal_commands=terminal,
        terminal_proof_digest=digest,
    )


def ablated_reserve(
    domain: ClusterSafetyDomain,
    boxes: tuple[TubeBox, ...],
    minute: int,
    terminal: tuple[TubeCommand, ...],
    profile: Profile,
    *,
    terminal_verifier: TerminalCertificateCache | None = None,
) -> ReserveTrial:
    if profile in ("full", "A1"):
        raise ValueError("ablated evidence requires an A2 profile")
    certificate = certify_cluster_state_reserve(domain, boxes, minute)
    if certificate is None or certificate.status != "certified":
        raise ValueError("all-request node-state reserve envelope unproven")
    assert domain.reserve_policy is not None and domain.delivery_policy is not None
    duration = domain.reserve_policy.support_minutes + domain.delivery_policy.response_minutes
    post: list[TubeBox] = []
    for r, b, c in zip(domain.regions, boxes, certificate.regions, strict=True):
        i = next(i for i, x in enumerate(r.devices.resources) if x.kind == "storage")
        p = list(b.p_mw)
        p[i] = c.storage_power_mw
        post.append(b.model_copy(update={"p_mw": tuple(p), "energy_mwh": c.energy_mwh}))
    enclosure = tuple(post)
    # This entire box is possible at a CONTROL NODE across allowed requests.
    # Checking only its corners would also delete uncertainty/request coverage,
    # which is not the A2 temporal ablation. Retain the all-request quantifier.
    for k in range(minute, minute + duration + 1):
        for r, b in zip(domain.regions, enclosure, strict=True):
            validate_device_box(cluster_model_at(r, k), b)
        certify_cluster_joint_boxes(domain, enclosure, k)
        remaining = certify_cluster_state_reserve(domain, enclosure, k)
        if remaining is None or remaining.status != "certified":
            raise ValueError("call node envelope reserve unproven")
    successor = trial_return(
        domain,
        enclosure,
        minute + duration,
        terminal,
        profile,
        terminal_verifier=terminal_verifier,
    )
    return ReserveTrial(
        scope=profile,
        start_minute=minute,
        end_minute=minute + duration,
        certificate=certificate,
        successor=successor,
    )

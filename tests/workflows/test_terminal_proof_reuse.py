"""Invocation-local reuse preserves certificates and rejects stale contexts."""

import pytest

from oilfield_energy.workflows.baseline_study.budget import Budget
from oilfield_energy.workflows.baseline_study.contracts import Frame
from oilfield_energy.workflows.baseline_study.library import (
    TerminalCostSteps,
    build_path,
    objective_bound,
    task_proofs,
)
from oilfield_energy.workflows.cluster_execution import safety_certificates
from oilfield_energy.workflows.cluster_execution.api import TerminalCertificateCache
from tests.support.baseline_study import small_study


def test_stationary_cost_reuse_checks_energy_and_rechecks_moving_powers(monkeypatch):
    from oilfield_energy.modules.power_flow.contracts import PowerInterval
    from oilfield_energy.modules.resources.api import point_box
    from oilfield_energy.workflows.baseline_study import library

    study = small_study()
    boxes = tuple(point_box(region.initial) for region in study.domain.regions)
    cache = TerminalCostSteps(study)
    original = library.certify_cluster_physical_step
    calls = []

    def observed(*args, **kwargs):
        calls.append(args[3])
        return original(*args, **kwargs)

    monkeypatch.setattr(library, "certify_cluster_physical_step", observed)
    first = cache.get(study, boxes, 0)
    changed = tuple(
        box.model_copy(
            update={
                "energy_mwh": PowerInterval(
                    low=box.energy_mwh.low - 0.01, high=box.energy_mwh.high + 0.01
                )
            }
        )
        for box in boxes
    )
    reused = cache.get(study, changed, 0)
    plain = original(study.domain, changed, study.terminal, 0)
    assert len(calls) == 1
    assert reused == first
    assert reused.networks == plain.networks
    assert reused.pcc_p_mw == plain.pcc_p_mw and reused.pcc_q_mvar == plain.pcc_q_mvar
    assert reused.paths[0].energy_mwh.low <= changed[0].energy_mwh.low
    assert reused.paths[0].energy_mwh.high >= changed[0].energy_mwh.high
    invalid = tuple(
        box.model_copy(update={"energy_mwh": PowerInterval(low=-1, high=-1)})
        for box in boxes
    )
    with pytest.raises(ValueError, match="energy"):
        cache.get(study, invalid, 0)
    moving = (
        boxes[0].model_copy(update={"p_mw": (PowerInterval(low=0.1, high=0.1),)}),
    )
    assert cache.get(study, moving, 0) == original(
        study.domain, moving, study.terminal, 0
    )
    assert cache.get(study, moving, 0) == original(
        study.domain, moving, study.terminal, 0
    )
    assert len(calls) == 3  # no stationary hit for either moving-state request
    cache.get(study, boxes, 1)
    assert len(calls) == 4  # a new minute must check its forecast and next availability
    with pytest.raises(ValueError, match="different frozen"):
        cache.get(
            study.model_copy(update={"domain": study.domain.model_copy()}), boxes, 0
        )


def test_replay_and_assessment_recertify_their_own_terminal(monkeypatch):
    from oilfield_energy.bootstrap.adapters.baseline_optimizer import select_library
    from oilfield_energy.workflows.baseline_study.api import (
        assess_observations,
        replay_study,
        run_study,
    )
    from oilfield_energy.workflows.baseline_study.contracts import CandidateProposal

    study = small_study(3)
    result = run_study(
        study,
        "P-common",
        select_library,
        lambda frame, seconds: CandidateProposal(
            commands=study.terminal, source="fixture"
        ),
    )
    original = safety_certificates.certify_terminal
    calls = []

    def observed(domain, commands):
        calls.append(domain)
        return original(domain, commands)

    monkeypatch.setattr(safety_certificates, "certify_terminal", observed)
    replay_study(study, result)
    assert len(calls) == 1
    first = assess_observations(study, result)
    assert len(calls) == 2
    second = assess_observations(study, result)
    assert len(calls) == 3  # neither inherits the controller/replayer's proof
    exclude = {"nodes": {"__all__": {"evaluation_seconds"}}}
    assert first.model_dump(exclude=exclude) == second.model_dump(exclude=exclude)


def test_network_reuse_never_reuses_energy_permission(monkeypatch):
    from oilfield_energy.modules.power_flow.contracts import PowerInterval
    from oilfield_energy.modules.resources.api import point_box
    from oilfield_energy.workflows.cluster_execution import safety_network
    from oilfield_energy.workflows.cluster_execution.api import (
        NetworkCertificateCache,
        certify_cluster_physical_step,
    )

    study = small_study()
    boxes = tuple(point_box(r.initial) for r in study.domain.regions)
    cache = NetworkCertificateCache(study.domain)
    original = safety_network.certify_joint_boxes
    calls = []

    def observed(domain, states, minute):
        calls.append(minute)
        return original(domain, states, minute)

    monkeypatch.setattr(safety_network, "certify_joint_boxes", observed)
    first = certify_cluster_physical_step(
        study.domain, boxes, study.terminal, 0, network_verifier=cache
    )
    changed = tuple(
        b.model_copy(
            update={
                "energy_mwh": PowerInterval(
                    low=b.energy_mwh.low + 0.01, high=b.energy_mwh.high + 0.01
                )
            }
        )
        for b in boxes
    )
    second = certify_cluster_physical_step(
        study.domain, changed, study.terminal, 0, network_verifier=cache
    )
    assert len(calls) == 1
    assert first.networks == second.networks and first.endpoints != second.endpoints
    assert second == certify_cluster_physical_step(
        study.domain, changed, study.terminal, 0
    )
    invalid = tuple(
        b.model_copy(update={"energy_mwh": PowerInterval(low=-1, high=-1)})
        for b in boxes
    )
    with pytest.raises(ValueError):
        certify_cluster_physical_step(
            study.domain, invalid, study.terminal, 0, network_verifier=cache
        )
    with pytest.raises(ValueError, match="different frozen"):
        cache(study.domain.model_copy(), boxes, 0)
    # Absolute time remains part of the key, even if this fixture's loads repeat.
    cache(study.domain, boxes, 1)
    assert len(calls) == 2  # the uncached comparator uses its own imported verifier


def test_terminal_proof_reuse_checks_domain_identity_commands_and_failures(monkeypatch):
    study = small_study()
    original = safety_certificates.certify_terminal
    calls = []

    def observed(domain, commands):
        calls.append((domain, commands))
        return original(domain, commands)

    monkeypatch.setattr(safety_certificates, "certify_terminal", observed)
    cache = TerminalCertificateCache()
    first = cache(study.domain, study.terminal)
    assert cache(study.domain, study.terminal) == first and len(calls) == 1
    # Same context string must not hide an altered physical limit.
    bad_domain = study.domain.model_copy(update={"import_limit_mw": 0.1})
    assert bad_domain.context_id == study.domain.context_id
    for _ in range(2):
        with pytest.raises(ValueError):
            cache(bad_domain, study.terminal)
    assert len(calls) == 3
    moving = (study.terminal[0].model_copy(update={"p_mw": (0.1,)}),)
    with pytest.raises(ValueError, match="nonzero"):
        cache(study.domain, moving)
    assert len(calls) == 4
    assert cache(study.domain, study.terminal) == first and len(calls) == 4
    assert TerminalCertificateCache()(study.domain, study.terminal) == first
    assert len(calls) == 5  # a different method/invocation has no inherited hit


def test_cached_and_uncached_paths_costs_and_deadline_proofs_are_identical():
    study = small_study()
    frame = Frame(
        minute=0,
        states=tuple(r.initial for r in study.domain.regions),
        tasks=study.tasks,
        observed=study.observations[0],
    )
    cache, costs = TerminalCertificateCache(), TerminalCostSteps(study)
    for prefix in study.prefixes:
        plain = build_path(study, frame, prefix)
        reused = build_path(study, frame, prefix, terminal_verifier=cache)
        assert plain == reused
        assert objective_bound(study, plain) == objective_bound(
            study, reused, terminal_steps=costs
        )
        assert task_proofs(
            study, plain, frame.tasks, "B3-common", Budget(30)
        ) == task_proofs(
            study, reused, frame.tasks, "B3-common", Budget(30), terminal_verifier=cache
        )
    changed = study.model_copy(update={"domain": study.domain.model_copy()})
    with pytest.raises(ValueError, match="different frozen"):
        objective_bound(changed, plain, terminal_steps=costs)

"""Finite grid coverage, honest unknowns, and nested-library refinement."""

from itertools import product

import pytest

from oilfield_energy.workflows.baseline_study.api import (
    audit_library,
    storage_prefix_grid,
)
from oilfield_energy.workflows.baseline_study.contracts import Frame, StoragePrefixGrid
from tests.support.baseline_planner import planner_fixture
from tests.support.baseline_study import small_study


def initial_frame(study):
    return Frame(
        minute=0,
        states=tuple(r.initial for r in study.domain.regions),
        tasks=study.tasks,
        observed=study.observations[0],
    )


def test_cartesian_grid_includes_mixed_region_actions_and_preserves_other_channels():
    _, domain, _ = planner_fixture()
    grid = StoragePrefixGrid()
    prefixes, manifest = storage_prefix_grid(domain, None, grid)
    anchor = manifest.anchor
    assert all(
        a.p_mw == r.initial.p_mw and a.q_mvar == r.initial.q_mvar
        for a, r in zip(anchor, domain.regions, strict=True)
    )
    assert len(prefixes) == manifest.requested_count == manifest.distinct_count == 28
    signs = set()
    for prefix in prefixes[1:]:
        commands = prefix[0]
        axes = []
        for r, u, a in zip(domain.regions, commands, anchor, strict=True):
            assert u.q_mvar == a.q_mvar
            for i, x in enumerate(r.devices.resources):
                if x.kind == "storage":
                    axes.append((u.p_mw[i] > 0) - (u.p_mw[i] < 0))
                    assert abs(u.p_mw[i]) <= max(-x.p.low, x.p.high) * 0.1
                else:
                    assert u.p_mw[i] == a.p_mw[i]
        signs.add(tuple(axes))
    assert signs == set(product((-1, 0, 1), repeat=3))
    assert storage_prefix_grid(domain, anchor, grid) == (prefixes, manifest)


def test_nested_grid_is_a_superset_not_a_replacement_and_never_silently_truncates():
    study = small_study()
    coarse, c = storage_prefix_grid(study.domain, study.terminal, StoragePrefixGrid())
    fine, f = storage_prefix_grid(
        study.domain,
        study.terminal,
        StoragePrefixGrid(
            fractions=(-0.2, -0.1, 0, 0.1, 0.2), durations_minutes=(1, 2)
        ),
    )
    assert set(coarse) < set(fine)
    assert c.prefixes_sha256 != f.prefixes_sha256
    with pytest.raises(ValueError, match="no truncation"):
        storage_prefix_grid(
            study.domain, study.terminal, StoragePrefixGrid(max_prefixes=3)
        )
    for fields in (
        {"fractions": (-0.1, 0.1)},
        {"fractions": (0, 0)},
        {"fractions": (0, float("nan"))},
        {"durations_minutes": (2, 1)},
    ):
        with pytest.raises(ValueError):
            StoragePrefixGrid(**fields)


def test_audit_retains_uncertified_prefixes_and_separates_not_checked():
    study = small_study()
    prefixes, manifest = storage_prefix_grid(
        study.domain, study.terminal, StoragePrefixGrid(fractions=(-1, 0, 1))
    )
    study = study.model_copy(update={"prefixes": prefixes})
    report = audit_library(study, initial_frame(study), seconds=30)
    assert len(report.entries) == 4 and not report.exhausted
    assert report.prefixes_sha256 == manifest.prefixes_sha256
    assert {e.physical for e in report.entries} == {"passed", "unknown"}
    for e in report.entries:
        if e.physical == "unknown":
            assert e.reason and e.basic_tasks == e.full_tasks == "not_checked"
            assert e.objective_upper_cny is None
    assert report.best_full_upper_cny is not None
    assert not report.publication_ready


def test_budget_exhaustion_preserves_unattempted_denominator_and_no_fake_minimum():
    study = small_study()
    ticks = iter(range(100))
    report = audit_library(
        study, initial_frame(study), seconds=0.5, clock=lambda: float(next(ticks))
    )
    assert report.exhausted and len(report.entries) == len(study.prefixes)
    assert report.entries[0].physical == "unknown"
    assert all(e.physical == "not_checked" for e in report.entries[1:])
    assert (
        report.best_physical_upper_cny
        is report.best_basic_upper_cny
        is report.best_full_upper_cny
        is None
    )


def test_completed_nested_audits_cannot_worsen_best_verified_common_cost():
    study = small_study()
    reports = []
    for levels in ((-0.1, 0, 0.1), (-0.2, -0.1, 0, 0.1, 0.2)):
        prefixes, _ = storage_prefix_grid(
            study.domain, study.terminal, StoragePrefixGrid(fractions=levels)
        )
        configured = study.model_copy(update={"prefixes": prefixes})
        reports.append(audit_library(configured, initial_frame(configured), seconds=30))
    old, new = reports
    assert not old.exhausted and not new.exhausted
    assert old.best_full_upper_cny is not None and new.best_full_upper_cny is not None
    assert new.best_full_upper_cny <= old.best_full_upper_cny + 1e-9
    previous = {row.prefix_id: row for row in old.entries}
    for row in new.entries:
        if row.prefix_id in previous:
            assert row == previous[row.prefix_id]


def test_audit_cli_saves_report_without_starting_a_controller(tmp_path, monkeypatch):
    import sys
    from oilfield_energy.bootstrap import baseline_study
    from oilfield_energy.workflows.baseline_study.contracts import LibraryAudit

    study = small_study()
    source = tmp_path / "input.json"
    source.write_text(study.model_dump_json(), encoding="utf-8")
    output = tmp_path / "audit"

    def forbidden(*args, **kwargs):
        raise AssertionError("audit-only must not run any controller")

    monkeypatch.setattr(baseline_study, "run_study", forbidden)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "baseline-study",
            str(source),
            "--output",
            str(output),
            "--audit-library-only",
        ],
    )
    baseline_study.main()
    report = LibraryAudit.model_validate_json(
        (output / "library-audit.json").read_text(encoding="utf-8")
    )
    assert len(report.entries) == len(study.prefixes)
    assert report.frame == initial_frame(study)
    assert (output / "environment.json").is_file()
    assert not (output / "P-common.json").exists()


def test_generated_grid_runs_and_replays_for_every_method():
    from oilfield_energy.bootstrap.adapters.baseline_optimizer import select_library
    from oilfield_energy.workflows.baseline_study.api import run_study, replay_study
    from oilfield_energy.workflows.baseline_study.contracts import CandidateProposal

    study = small_study(1)
    prefixes, _ = storage_prefix_grid(study.domain, None, StoragePrefixGrid())
    study = study.model_copy(update={"prefixes": prefixes})
    report = audit_library(study, initial_frame(study), seconds=30)
    for method in ("P-common", "B1-common", "B2-common", "B3-common"):
        result = run_study(
            study,
            method,
            select_library,
            lambda frame, seconds: CandidateProposal(
                commands=study.terminal, source="explicit-test"
            ),
        )
        assert replay_study(study, result) == 1
        decision = result.steps[0].decision
        assert decision.source == "economic" and decision.selection is not None
        if method == "B3-common":
            assert decision.selection.upper_bound == pytest.approx(
                report.best_full_upper_cny
            )

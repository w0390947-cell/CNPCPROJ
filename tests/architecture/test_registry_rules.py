"""Negative and positive evidence for the registry and exact-debt gates."""

from dataclasses import replace
from pathlib import Path

import pytest

from tools.architecture_rules import Finding, audit, imports, read_registry, violation
from tools.check_architecture import classify

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = read_registry(ROOT / "docs/architecture/modules.toml")


@pytest.mark.parametrize(
    "source,target,forbidden",
    [
        ("modules.dispatch.application_pq", "modules.resources.api", False),
        ("modules.dispatch.contracts_pq", "modules.resources.contracts", False),
        ("modules.dispatch.contracts_pq", "modules.resources.api", True),
        ("modules.dispatch.application_pq", "modules.control.contracts", True),
        ("modules.resources.domain.device_response", "modules.control.api", True),
        ("modules.resources.domain.device_response", "modules.resources.application", True),
        ("modules.resources.api", "modules.resources.domain.device_response", True),
        ("modules.control.application_policy", "modules.resources.api", False),
        ("kernel.intervals", "modules.resources.contracts", True),
        ("modules.control.application_policy", "modules.resources.contracts_device", True),
        ("entrypoints.field_initialization_http", "bootstrap.field_initialization", True),
    ],
)
def test_registered_boundaries(source, target, forbidden):
    assert (
        violation("oilfield_energy." + source, "oilfield_energy." + target, REGISTRY) is forbidden
    )


def test_pure_path_values_are_allowed_but_solver_and_http_sdks_are_not():
    source = "oilfield_energy.modules.resources.domain.device_response"
    assert not violation(source, "pathlib", REGISTRY)
    assert violation(source, "scipy.optimize", REGISTRY)
    assert violation(source, "httpx", REGISTRY)
    assert violation(source, "pyscipopt", REGISTRY)


def test_root_compatibility_exports_and_package_initializers_cannot_bypass_rules():
    assert violation(
        "oilfield_energy.modules.resources.domain.response", "oilfield_energy", REGISTRY
    )
    assert violation("oilfield_energy.kernel", "pyscipopt", REGISTRY)
    assert violation("oilfield_energy.kernel", "oilfield_energy.modules.resources.api", REGISTRY)


def test_relative_type_only_and_package_submodule_imports_are_resolved():
    targets = imports(
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from ..contracts import TubeState\nfrom oilfield_energy.modules.control import application_tube as hidden\n",
        "oilfield_energy.modules.resources.domain.response",
        known_modules=frozenset({"oilfield_energy.modules.control.application_tube"}),
    )
    assert ("oilfield_energy.modules.resources.contracts", "<module>", 3) in targets
    assert ("oilfield_energy.modules.control.application_tube", "<module>", 4) in targets
    assert violation("oilfield_energy.modules.resources.domain.response", targets[-1][0], REGISTRY)


def test_duplicate_registration_fails_before_permissions_can_be_accumulated(tmp_path):
    registry = tmp_path / "modules.toml"
    source = (ROOT / "docs/architecture/modules.toml").read_text(encoding="utf-8")
    registry.write_text(
        source + '\n[[components]]\nname = "resources"\npath = "new/path"\n', encoding="utf-8"
    )
    with pytest.raises(ValueError, match="duplicate registry"):
        read_registry(registry)


@pytest.mark.parametrize("value", ("true", "1.0", '"1"'))
def test_schema_version_has_an_exact_integer_type(tmp_path, value):
    registry = tmp_path / "modules.toml"
    source = (ROOT / "docs/architecture/modules.toml").read_text(encoding="utf-8")
    registry.write_text(
        source.replace("schema_version = 1", "schema_version = " + value, 1), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="unsupported module registry version"):
        read_registry(registry)


def test_unknown_public_dependency_is_rejected(tmp_path):
    registry = tmp_path / "modules.toml"
    source = (ROOT / "docs/architecture/modules.toml").read_text(encoding="utf-8")
    source = source.replace('allow_apis = ["resources"]', 'allow_apis = ["not_registered"]', 1)
    registry.write_text(source, encoding="utf-8")
    with pytest.raises(ValueError, match="unregistered public targets"):
        read_registry(registry)


def test_audit_parses_without_running_code_and_detects_cycles_and_dynamic_aliases(tmp_path):
    domain = tmp_path / "src/oilfield_energy/modules/resources/domain"
    domain.mkdir(parents=True)
    (domain / "a.py").write_text(
        "from . import b\nraise AssertionError('must not execute')\n", encoding="utf-8"
    )
    (domain / "b.py").write_text(
        "from . import a\nfrom importlib import import_module as load\ndef hidden():\n    return load('untrusted')\n",
        encoding="utf-8",
    )
    findings = audit(tmp_path, REGISTRY)
    assert any(item.symbol == "<cycle>" for item in findings)
    assert any(item.rule == "DEP-03" and item.symbol == "hidden" for item in findings)


def test_line_moves_cannot_hide_new_edges_in_a_known_file():
    baseline = ROOT / "docs/architecture/debt-baseline.toml"
    known = audit(ROOT, REGISTRY)
    additions, existing, resolved = classify(known, baseline)
    assert not additions and not resolved
    assert existing, "The migration candidate still has declared debt"
    moved = tuple(replace(item, line=item.line + 100) for item in known)
    assert not classify(moved, baseline)[0]
    new = Finding(
        "DEP-01",
        existing[0].path,
        "new_behavior",
        "oilfield_energy.modules.resources.domain.device_response",
    )
    assert classify((*known, new), baseline)[0] == [new]


def test_removed_debt_must_be_closed_explicitly():
    findings = audit(ROOT, REGISTRY)
    assert classify(findings[1:], ROOT / "docs/architecture/debt-baseline.toml")[2] == [
        findings[0].fingerprint
    ]

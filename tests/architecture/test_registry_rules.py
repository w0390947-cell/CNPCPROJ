"""Negative and positive evidence for the registry and exact-debt gates."""

import json
import subprocess
import sys
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from tools.architecture_rules import Finding, audit, imports, read_registry, violation
from tools.check_architecture import classify, validate_exception_register

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = read_registry(ROOT / "docs/architecture/modules.toml")


def test_exception_expiry_and_exact_scope_are_checked(tmp_path):
    register = tmp_path / "exceptions.toml"
    active = """schema_version = 1
[[exceptions]]
id = "EX-TEST"
rule_ids = ["DEP-01"]
scope = ["src/oilfield_energy/legacy.py:read_old_result"]
reason = "frozen historical reader"
risk = "read-only"
owner = "maintainer"
approved_by = "architecture reviewer"
compensating_checks = ["result archive replay"]
created_on = 2026-12-01
expires_on = 2026-12-10
migration_task = "move historical reader"
acceptance = "reads the frozen result with the registered adapter"
"""
    register.write_text(active, encoding="utf-8")
    validate_exception_register(register, date(2026, 12, 10))
    with pytest.raises(ValueError, match="expired"):
        validate_exception_register(register, date(2026, 12, 11))
    register.write_text(active.replace("legacy.py:read_old_result", "*"), encoding="utf-8")
    with pytest.raises(ValueError, match="exact scope"):
        validate_exception_register(register, date(2026, 12, 10))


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
        ("bootstrap.adapters.field_initialization_network", "modules.grid.api", False),
        ("bootstrap.adapters.field_initialization_network", "modules.grid.application", True),
        ("modules.grid.application", "modules.power_flow.api", True),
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


def test_simulation_contract_import_does_not_load_execution_or_transports():
    script = """
import sys
from oilfield_energy import OptimizationResult
from oilfield_energy.modules.dispatch.contracts import OptimizationResult as DispatchResult
from oilfield_energy.workflows.simulation.contracts import SimulationRequest
from oilfield_energy.workflows.simulation.contracts_numerical import ProjectCase
from oilfield_energy.workflows.simulation.contracts_result import SimulationResult

assert SimulationRequest(steps=4).steps == 4
assert OptimizationResult is DispatchResult
assert not {
    'oilfield_energy.service', 'oilfield_energy.job_manager',
    'fastapi', 'pyscipopt', 'cvxpy',
}.intersection(sys.modules)
from oilfield_energy.data import ProjectCase as LegacyCase
from oilfield_energy.service import SimulationRequest as LegacyRequest
from oilfield_energy.service import SimulationResult as LegacySimulationResult
from oilfield_energy.model import OptimizationResult as LegacyResult
assert LegacyRequest is SimulationRequest
assert LegacySimulationResult is SimulationResult
assert LegacyCase is ProjectCase
assert LegacyResult is DispatchResult
"""
    subprocess.run([sys.executable, "-B", "-c", script], check=True)


def test_root_compatibility_exports_and_package_initializers_cannot_bypass_rules():
    assert violation(
        "oilfield_energy.modules.resources.domain.response", "oilfield_energy", REGISTRY
    )
    assert violation("oilfield_energy.kernel", "pyscipopt", REGISTRY)
    assert violation("oilfield_energy.kernel", "oilfield_energy.modules.resources.api", REGISTRY)


def test_namespace_markers_grant_neither_code_nor_ownership_to_descendants(tmp_path):
    folder = tmp_path / "src/oilfield_energy/modules"
    folder.mkdir(parents=True)
    marker = folder / "__init__.py"
    marker.write_text('"""Namespace for business modules."""\n', encoding="utf-8")
    child = folder / "unknown.py"
    child.write_text('"""Unregistered module."""\n', encoding="utf-8")
    findings = audit(tmp_path, REGISTRY)
    assert not any(item.path.endswith("/modules/__init__.py") for item in findings)
    assert any(
        item.path.endswith("/unknown.py") and item.target == "unregistered production source"
        for item in findings
    )
    marker.write_text('"""Namespace for business modules."""\nstate = 1\n', encoding="utf-8")
    findings = audit(tmp_path, REGISTRY)
    assert any(item.target == "namespace must contain only a docstring" for item in findings)


def test_compatibility_launch_only_calls_its_registered_startup(tmp_path):
    facade = tmp_path / "src/oilfield_energy/web_api.py"
    facade.parent.mkdir(parents=True)
    launch = 'if __name__ == "__main__":\n    main()\n'
    facade.write_text("from .entrypoints.web import main\n" + launch, encoding="utf-8")
    assert not any(item.path.endswith("/web_api.py") for item in audit(tmp_path, REGISTRY))
    facade.write_text(
        "from .bootstrap.web_application import app as main\n" + launch, encoding="utf-8"
    )
    assert any(
        item.path.endswith("/web_api.py") and item.rule == "DOC-02"
        for item in audit(tmp_path, REGISTRY)
    )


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


def test_compatibility_facade_cannot_own_behavior_or_private_dependencies(tmp_path):
    facade = tmp_path / "src/oilfield_energy/network_scenarios.py"
    facade.parent.mkdir(parents=True)
    public = "from .modules.power_flow.api import evaluate_operating_point\n"
    facade.write_text(public, encoding="utf-8")

    def findings_for_facade():
        return [
            item
            for item in audit(tmp_path, REGISTRY)
            if item.path.endswith("/network_scenarios.py")
        ]

    assert not findings_for_facade()
    facade.write_text(
        public + "def sample():\n    return evaluate_operating_point(None, None, None)\n",
        encoding="utf-8",
    )
    assert any(item.rule == "DOC-02" for item in findings_for_facade())
    facade.write_text(
        public.replace(".api import", ".application_operating_point import"), encoding="utf-8"
    )
    assert any(item.rule == "DEP-01" for item in findings_for_facade())


@pytest.fixture
def historical_baseline(tmp_path):
    location = tmp_path / "docs" / "architecture"
    location.mkdir(parents=True)
    baseline = location / "debt-baseline.toml"
    finding = Finding(
        "DEP-01", "src/oilfield_energy/old_reader.py",
        "read", "oilfield_energy.old_writer", 5,
    )
    commit, digest = "a" * 40, "b" * 64
    manifest = location / "baseline-source.json"
    manifest.write_text(
        json.dumps({"base_commit": commit, "files": {finding.path: digest}}),
        encoding="utf-8",
    )
    baseline.write_text(
        f"""schema_version = 1
[[items]]
id = "DEBT-TEST"
rule = "{finding.rule}"
path = "{finding.path}"
symbol = "{finding.symbol}"
target = "{finding.target}"
fingerprint = "{finding.fingerprint}"
source_commit = "{commit}"
source_manifest = "docs/architecture/baseline-source.json"
source_path = "{finding.path}"
source_sha256 = "{digest}"
owner = "reader maintainer"
risk = "existing coupling"
milestone_due = "2026-12-10"
migration_task = "inject the writer"
compensating_checks = ["reader replay"]
acceptance = "reader behavior is preserved"
""",
        encoding="utf-8",
    )
    return baseline, finding


def test_line_moves_cannot_hide_new_edges_in_a_known_file(historical_baseline):
    baseline, finding = historical_baseline
    moved = replace(finding, line=finding.line + 100)
    assert classify((moved,), baseline) == ([], [moved], [])
    new = Finding(
        "DEP-01",
        finding.path,
        "new_behavior",
        "oilfield_energy.modules.resources.domain.device_response",
    )
    assert classify((moved, new), baseline) == ([new], [moved], [])


def test_removed_debt_must_be_closed_explicitly(historical_baseline):
    baseline, finding = historical_baseline
    assert classify((), baseline) == ([], [], [finding.fingerprint])

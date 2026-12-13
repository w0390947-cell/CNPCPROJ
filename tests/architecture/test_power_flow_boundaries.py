"""Numerical validation stays pure and legacy callers use only public APIs."""

import ast
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

from tools.architecture_rules import imports as resolved_imports
from tools.architecture_rules import read_registry
from tools.architecture_rules import violation as boundary_violation

ROOT = Path(__file__).resolve().parents[2]
ARCHITECTURE = read_registry(ROOT / "docs/architecture/modules.toml")
PUBLIC = ARCHITECTURE.public_paths("power_flow")


def forbidden(module):
    return boundary_violation("oilfield_energy.modules.power_flow.application", module, ARCHITECTURE)


def test_numerical_validation_has_no_io_solver_or_legacy_imports():
    for path in (ROOT / "src/oilfield_energy/modules/power_flow").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                assert not any(forbidden(a.name) for a in node.names)
            elif isinstance(node, ast.ImportFrom) and not node.level:
                assert not forbidden(node.module or "")


def test_shared_interval_primitives_do_not_hide_io_or_business_dependencies():
    for path in (ROOT / "src/oilfield_energy/kernel").glob("*.py"):
        source = "oilfield_energy.kernel." + path.stem
        for target, _symbol, _line in resolved_imports(path.read_text(encoding="utf-8"), source):
            assert not boundary_violation(source, target, ARCHITECTURE)


@pytest.mark.parametrize(
    "module",
    [
        "scipy.optimize",
        "oilfield_energy.network_model",
        "cvxpy",
        "sqlalchemy",
        "tests.support",
    ],
)
def test_forbidden_import_examples(module):
    assert forbidden(module)


def test_legacy_numerics_use_registered_public_paths():
    for name in ("ac_power_flow", "network_scenarios"):
        path = ROOT / "src/oilfield_energy" / (name + ".py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                target = node.module or ""
                if node.level:
                    target = importlib.util.resolve_name(
                        "." * node.level + target, "oilfield_energy"
                    )
                if "modules.power_flow" in target:
                    assert target in PUBLIC


def test_versioned_scenario_schema_has_no_generation_drift():
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools/export_network_scenario_contract.py"),
            "--check",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_device_checker_uses_public_resource_contract_and_does_not_redispatch():
    path = ROOT / "src/oilfield_energy/workflows/study_execution/application_comparison.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    resource_imports = [
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and "modules.resources" in (node.module or "")
    ]
    assert resource_imports == []
    contract = path.with_name("contracts_comparison.py")
    assert any(
        isinstance(node, ast.ImportFrom)
        and node.module == "modules.resources.contracts"
        and any(alias.name == "WindReactiveCapability" for alias in node.names)
        for node in ast.walk(ast.parse(contract.read_text(encoding="utf-8")))
    )
    checker = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "device_capability_violations"
    )
    assert not any(
        isinstance(node, (ast.Import, ast.ImportFrom)) for node in ast.walk(checker)
    )
    calls = {
        ast.unparse(node.func)
        for node in ast.walk(checker)
        if isinstance(node, ast.Call)
    }
    assert "wind.limit_at" in calls
    assert not any("solve" in name or "clip" in name for name in calls)

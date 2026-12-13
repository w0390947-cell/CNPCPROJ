"""Executable dependency boundaries for the new increment (not a whole-repo audit)."""

import ast
import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

from tools.architecture_rules import audit, read_registry
from tools.architecture_rules import imports as resolved_imports
from tools.architecture_rules import violation as boundary_violation
from tools.check_architecture import classify

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib

ROOT = Path(__file__).resolve().parents[2]
ARCHITECTURE = read_registry(ROOT / "docs/architecture/modules.toml")
PACKAGE = ROOT / "src/oilfield_energy"
REGISTRY = tomllib.loads(
    (ROOT / "docs/architecture/modules.toml").read_text(encoding="utf-8")
)
PREFIX = "oilfield_energy."


def imports(text, module):
    for target, _symbol, _line in resolved_imports(text, module):
        yield target


def violation(source, target):
    return boundary_violation(source, target, ARCHITECTURE)


def sources():
    for area in (
        "kernel",
        "modules",
        "workflows",
        "bootstrap",
        "entrypoints",
        "runtime",
    ):
        for path in (PACKAGE / area).rglob("*.py"):
            yield (
                path,
                PREFIX
                + path.relative_to(PACKAGE)
                .with_suffix("")
                .as_posix()
                .replace("/", "."),
            )


def test_registered_paths_owners_and_public_modules():
    modules = REGISTRY["modules"]
    assert {
        p.name
        for p in (PACKAGE / "modules").iterdir()
        if p.is_dir() and any(p.rglob("*.py"))
    } == {item["name"] for item in modules}
    for item in modules + REGISTRY["components"]:
        path = ROOT / item["path"]
        assert path.is_dir() and item["owners"] and item["reviewers"]
        assert (path / "README.md").is_file()
        language = item.get("language", "python")
        extension = {"python": ".py", "typescript": ".ts"}[language]
        for public in item.get("public_modules", []):
            relative = public.replace(".", "/") if language == "python" else public
            module_path = path / (relative + extension)
            assert module_path.is_file(), module_path


def test_dependency_graph_and_no_dynamic_bypass():
    additions, _existing, resolved = classify(
        audit(ROOT, ARCHITECTURE), ROOT / "docs/architecture/debt-baseline.toml"
    )
    assert not additions, additions
    assert not resolved, "Close resolved baseline entries explicitly; do not keep stale exemptions"
    graph = {}
    for path, name in sources():
        text = path.read_text(encoding="utf-8")
        dependencies = set(imports(text, name))
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Call):
                called = ast.unparse(node.func)
                assert called not in {
                    "eval",
                    "exec",
                    "__import__",
                    "import_module",
                    "importlib.import_module",
                }
            if isinstance(node, ast.Attribute):
                assert ast.unparse(node) != "sys.path"
        graph[name] = dependencies
    visited, active = set(), set()

    def visit(name):
        assert name not in active, f"dependency cycle: {name}"
        if name in visited:
            return
        active.add(name)
        for target in graph.get(name, set()):
            visit(target)
        active.remove(name)
        visited.add(name)

    for name in graph:
        visit(name)


def test_checker_positive_and_negative_examples():
    handler = PREFIX + "entrypoints.field_initialization_http"
    assert not violation(handler, PREFIX + "workflows.field_initialization.api")
    assert violation(handler, PREFIX + "bootstrap.field_initialization")
    assert violation(handler, PREFIX + "workflows.field_initialization.adapters.storage")
    module = PREFIX + "modules.measurements."
    workflow = PREFIX + "workflows.field_dataset."
    assert not violation(workflow + "api", module + "api")
    assert not violation(module + "application.capture", module + "domain")
    assert violation(workflow + "api", module + "adapters.local_files")
    assert violation(module + "domain", module + "adapters.local_files")
    assert violation(module + "api", workflow + "api")
    assert violation(workflow + "api", PREFIX + "model")
    assert violation(module + "domain", "tests.helpers")
    assert violation(
        PREFIX + "runtime.periodic", PREFIX + "modules.studies.api"
    )
    assert not violation(PREFIX + "bootstrap.research_lab", PREFIX + "runtime.periodic")
    assert not violation(module + "domain", PREFIX + "kernel.enclosures")
    assert violation(PREFIX + "kernel.enclosures", module + "contracts")
    assert violation(
        PREFIX + "modules.control.contracts_tube", PREFIX + "modules.control.api"
    )


def test_contract_import_does_not_load_solvers_or_open_files(tmp_path):
    script = """
import sys
class RejectHeavy:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'cvxpy', 'scipy', 'matplotlib', 'pyscipopt'}:
            raise AssertionError(fullname)
sys.meta_path.insert(0, RejectHeavy())
from oilfield_energy.modules.measurements.contracts import DatasetManifest
print(DatasetManifest.__name__)
"""
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    process = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert process.returncode == 0, process.stderr


def test_legacy_root_exports_remain_resolvable():
    import oilfield_energy

    assert not {
        "GroupControlSupervisor", "GroupControlConfig", "run_group_scenario_suite"
    } & set(oilfield_energy.__all__)
    assert set(oilfield_energy.__all__) == set(oilfield_energy._EXPORTS)
    for name, (module, original) in oilfield_energy._EXPORTS.items():
        assert getattr(oilfield_energy, name) is getattr(
            importlib.import_module(PREFIX + module), original
        )
    assert set(oilfield_energy.__all__) <= set(dir(oilfield_energy))


def test_generated_schemas_match_authoritative_types():
    from oilfield_energy.modules.measurements.contracts import DatasetManifest
    from oilfield_energy.workflows.field_dataset.adapters.document_assembly import (
        DocumentEnvelope,
    )

    for name, model in (("manifest", DatasetManifest), ("document", DocumentEnvelope)):
        schema = json.loads(
            (ROOT / f"contracts/field_dataset/{name}.schema.json").read_text(
                encoding="utf-8"
            )
        )
        assert schema == model.model_json_schema()

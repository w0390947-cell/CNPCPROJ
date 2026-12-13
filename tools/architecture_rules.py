"""Static boundary rules derived from the single production module registry.

This development tool does not import the application. Relative imports, module
re-exports and imports under TYPE_CHECKING are included. Arbitrary Python runtime
behavior still requires review; a passing import check is not a safety proof.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, cast

if sys.version_info >= (3, 11):
    import tomllib
else:  # Python 3.10 remains a supported development runtime.
    import tomli as tomllib  # pyright: ignore[reportMissingImports]

PREFIX = "oilfield_energy."


@dataclass(frozen=True)
class Boundary:
    name: str
    path: str
    module: str
    language: str
    public: frozenset[str]
    contracts: frozenset[str]
    apis: frozenset[str]
    owners: tuple[str, ...]
    reviewers: tuple[str, ...]
    adr: str | None


@dataclass(frozen=True)
class Registry:
    boundaries: tuple[Boundary, ...]
    legacy_imports: Mapping[str, frozenset[str]]
    compatibility_facades: Mapping[str, str]
    executable_facades: frozenset[str]
    namespace_markers: Mapping[str, str]
    handlers: Mapping[str, frozenset[str]]
    pure_forbidden: tuple[str, ...]
    kernel_external: frozenset[str]
    startups: frozenset[str]

    def owner_of(self, source: str) -> Boundary | None:
        matches = [
            b for b in self.boundaries if source == b.module or source.startswith(b.module + ".")
        ]
        return max(matches, key=lambda b: len(b.module), default=None)

    def public_paths(self, name: str) -> frozenset[str]:
        return next(b.public for b in self.boundaries if b.name == name)


def module_for_path(path: str) -> str:
    return path.removeprefix("src/").removesuffix(".py").replace("/", ".").removesuffix(".__init__")


def _strings(value: object, field: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ValueError(f"{field} must be a list of nonempty strings")
    result: list[str] = []
    for item in cast(list[object], value):
        if not isinstance(item, str) or not item:
            raise ValueError(f"{field} must be a list of nonempty strings")
        result.append(item)
    return tuple(result)


def read_registry(path: Path) -> Registry:
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    if type(raw.get("schema_version")) is not int or raw["schema_version"] != 1:
        raise ValueError("unsupported module registry version")
    boundaries: list[Boundary] = []
    names: set[str] = set()
    paths: set[str] = set()
    for item in [*raw["modules"], *raw["components"]]:
        name, location = item["name"], item["path"]
        if not isinstance(name, str) or not isinstance(location, str):
            raise ValueError("registry name and path must be strings")
        if name in names or location in paths:
            raise ValueError(f"duplicate registry name or path: {name}: {location}")
        if Path(location).is_absolute() or ".." in Path(location).parts or "\\" in location:
            raise ValueError(f"registry path must be repository-relative POSIX: {location}")
        names.add(name)
        paths.add(location)
        language = item.get("language", "python")
        if language not in {"python", "typescript"}:
            raise ValueError(f"unsupported registry language: {language}")
        module = module_for_path(location) if language == "python" else location
        public = frozenset(
            module + "." + p for p in _strings(item.get("public_modules", []), "public_modules")
        )
        contracts = {
            PREFIX + "modules." + p + ".contracts"
            for p in _strings(item.get("allow_contracts", []), "allow_contracts")
        }
        apis = {
            PREFIX + "modules." + p + ".api"
            for p in _strings(item.get("allow_apis", []), "allow_apis")
        }
        explicit = [
            PREFIX + "modules." + p for p in _strings(item.get("allow_public", []), "allow_public")
        ]
        explicit += [
            PREFIX + "workflows." + p
            for p in _strings(item.get("allow_workflows", []), "allow_workflows")
        ]
        contracts.update(p for p in explicit if p.endswith(".contracts"))
        apis.update(p for p in explicit if not p.endswith(".contracts"))
        owners = _strings(item["owners"], "owners")
        reviewers = _strings(item["reviewers"], "reviewers")
        if not owners or not reviewers:
            raise ValueError(f"missing ownership or substitute reviewer: {name}")
        adr = item.get("adr")
        if adr is not None and not isinstance(adr, str):
            raise ValueError(f"ADR reference must be a string: {name}")
        boundaries.append(
            Boundary(
                name,
                location,
                module,
                language,
                public,
                frozenset(contracts),
                frozenset(apis),
                owners,
                reviewers,
                adr,
            )
        )
    public_paths = {public for boundary in boundaries for public in boundary.public}
    for boundary in boundaries:
        unknown = (boundary.contracts | boundary.apis) - public_paths
        if unknown:
            raise ValueError(f"unregistered public targets for {boundary.name}: {sorted(unknown)}")
    legacy: dict[str, set[str]] = {}
    for bridge in raw.get("legacy_bridges", []):
        source = module_for_path(bridge["path"])
        legacy.setdefault(source, set()).update(_strings(bridge["imports"], "bridge imports"))
    for consumer in raw.get("legacy_public_consumers", []):
        imports = _strings(consumer["imports"], "legacy public imports")
        if set(imports) - public_paths:
            raise ValueError("legacy consumers may only name registered public boundaries")
        for location in _strings(consumer["paths"], "legacy consumer paths"):
            legacy.setdefault(module_for_path(location), set()).update(imports)
    facades: dict[str, str] = {}
    executable_facades: set[str] = set()
    for record in raw.get("compatibility_facades", []):
        if not _strings(record["owners"], "facade owners") or not _strings(
            record["reviewers"], "facade reviewers"
        ):
            raise ValueError("compatibility facade needs ownership and substitute review")
        for location in _strings(record["paths"], "facade paths"):
            source = module_for_path(location)
            if (
                not location.startswith("src/oilfield_energy/")
                or not location.endswith(".py")
                or "\\" in location
                or ".." in Path(location).parts
                or source in facades
                or location in paths
                or source not in legacy
                or not legacy[source].issubset(public_paths)
            ):
                raise ValueError(
                    f"compatibility facade needs a unique path and explicit public providers: {location}"
                )
            facades[source] = location
            if record.get("module_entrypoint", False) is True:
                executable_facades.add(source)
    handlers = {
        module_for_path(item["path"]): frozenset(_strings(item["allow_public"], "handler targets"))
        for item in raw.get("entrypoint_handlers", [])
    }
    markers: dict[str, str] = {}
    for record in raw.get("namespace_markers", []):
        if not _strings(record["owners"], "namespace owners") or not _strings(
            record["reviewers"], "namespace reviewers"
        ):
            raise ValueError("namespace marker needs ownership and substitute review")
        for location in _strings(record["paths"], "namespace marker paths"):
            source = module_for_path(location)
            if (
                not location.startswith("src/oilfield_energy/")
                or not location.endswith("/__init__.py")
                or "\\" in location
                or ".." in Path(location).parts
                or source in markers
                or source in facades
                or location.removesuffix("/__init__.py") in paths
            ):
                raise ValueError(f"namespace marker must name a unique initializer: {location}")
            markers[source] = location
    for source, targets in handlers.items():
        if targets - public_paths:
            raise ValueError(f"handler uses unregistered public targets: {source}")
    policy = raw["policy"]
    startups = frozenset(
        module_for_path(item["path"]) + "." + name
        for item in raw["components"]
        for name in _strings(item.get("startup_modules", []), "startup_modules")
    )
    if any(not legacy[source].intersection(startups) for source in executable_facades):
        raise ValueError("executable compatibility facades need a registered startup provider")
    return Registry(
        tuple(boundaries),
        {k: frozenset(v) for k, v in legacy.items()},
        facades,
        frozenset(executable_facades),
        markers,
        handlers,
        _strings(policy["pure_forbidden_imports"], "pure_forbidden_imports"),
        frozenset(_strings(policy["kernel_external_roots"], "kernel_external_roots")),
        startups,
    )


def violation(source: str, target: str, registry: Registry) -> bool:
    """Return whether this direct dependency is outside the registered boundary."""
    if target.split(".")[0] in {"tests", "examples", "experiments", "tools"}:
        return True
    boundary = registry.owner_of(source)
    if target != PREFIX.removesuffix(".") and not target.startswith(PREFIX):
        if source == PREFIX + "kernel" or source.startswith(PREFIX + "kernel."):
            return target.split(".")[0] not in registry.kernel_external
        if boundary and boundary.module.startswith(PREFIX + "modules."):
            internal = source.removeprefix(boundary.module + ".")
            if not internal.startswith("adapters."):
                return any(
                    target == banned or target.startswith(banned + ".")
                    for banned in registry.pure_forbidden
                )
        return False
    if source == PREFIX + "kernel" or source.startswith(PREFIX + "kernel."):
        return not target.startswith(PREFIX + "kernel.")
    kernel = next(b for b in registry.boundaries if b.module == PREFIX + "kernel")
    if target in kernel.public:
        return False
    if source.startswith(PREFIX + "runtime."):
        return not target.startswith(PREFIX + "runtime.")
    if boundary and boundary.module.startswith(PREFIX + "modules."):
        own = boundary.module + "."
        source_part = source.removeprefix(own)
        if target.startswith(own):
            target_part = target.removeprefix(own)
            if source_part == "contracts" or source_part.startswith("contracts_"):
                return not (target_part == "contracts" or target_part.startswith("contracts_"))
            if source_part == "domain" or source_part.startswith("domain."):
                return not (
                    target_part.startswith("domain.")
                    or target_part == "domain"
                    or target_part == "contracts"
                    or target_part.startswith("contracts_")
                )
            if source_part == "api" or source_part.startswith("api."):
                return not target_part.startswith(("application", "contracts"))
            return source_part.startswith(("application", "api")) and target_part.startswith(
                "adapters."
            )
        allowed = boundary.contracts
        if source_part.startswith(("application", "api", "adapters.")):
            allowed |= boundary.apis
        return target not in allowed
    if boundary and boundary.module.startswith(PREFIX + "workflows."):
        return not (
            target.startswith(boundary.module + ".")
            or target in boundary.contracts
            or target in boundary.apis
        )
    if source in registry.handlers:
        return target not in registry.handlers[source]
    if source in registry.startups:
        provider = registry.owner_of(target)
        return not (
            target.startswith((PREFIX + "bootstrap.", PREFIX + "runtime."))
            or (provider and target in provider.public)
        )
    if source.startswith(PREFIX + "bootstrap."):
        provider = registry.owner_of(target)
        if target.startswith((PREFIX + "bootstrap.", PREFIX + "runtime.")):
            return False
        if provider and (
            target in provider.public or target.startswith(provider.module + ".adapters.")
        ):
            return False
    return target not in registry.legacy_imports.get(source, frozenset())


@dataclass(frozen=True)
class Finding:
    rule: str
    path: str
    symbol: str
    target: str
    line: int = 0

    @property
    def key(self) -> str:
        return "|".join((self.rule, self.path, self.symbol, self.target))

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(self.key.encode("utf-8")).hexdigest()


def imports(
    text: str, module: str, *, is_package: bool = False, known_modules: frozenset[str] = frozenset()
) -> tuple[tuple[str, str, int], ...]:
    """Resolve module imports without executing source, including relative forms."""
    package = module if is_package else module.rpartition(".")[0]
    found: list[tuple[str, str, int]] = []

    def walk(node: ast.AST, scope: str) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            scope = (scope + "." if scope else "") + node.name
        if isinstance(node, ast.Import):
            found.extend((alias.name, scope or "<module>", node.lineno) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            target = node.module or ""
            if node.level:
                target = importlib.util.resolve_name("." * node.level + target, package)
            submodules = [target + "." + alias.name for alias in node.names]
            if node.module and not any(name in known_modules for name in submodules):
                found.append((target, scope or "<module>", node.lineno))
            else:
                found.extend(
                    (
                        name if not node.module or name in known_modules else target,
                        scope or "<module>",
                        node.lineno,
                    )
                    for name in submodules
                )
        for child in ast.iter_child_nodes(node):
            walk(child, scope)

    walk(ast.parse(text), "")
    return tuple(found)


def _facade_exports_only(tree: ast.Module, source: str, registry: Registry) -> bool:
    entrypoint = ast.parse('if __name__ == "__main__": main()').body[0]
    location = registry.compatibility_facades[source]
    package = source if location.endswith("/__init__.py") else source.rpartition(".")[0]
    has_registered_main = source in registry.executable_facades and any(
        isinstance(statement, ast.ImportFrom)
        and statement.module is not None
        and importlib.util.resolve_name(
            "." * statement.level + statement.module, package
        )
        in registry.startups
        and any(
            alias.name == "main" and alias.asname in (None, "main") for alias in statement.names
        )
        for statement in tree.body
    )
    for index, statement in enumerate(tree.body):
        if (
            source in registry.executable_facades
            and has_registered_main
            and index == len(tree.body) - 1
            and ast.dump(statement) == ast.dump(entrypoint)
        ):
            continue
        if (
            index == 0
            and isinstance(statement, ast.Expr)
            and isinstance(statement.value, ast.Constant)
            and isinstance(statement.value.value, str)
        ):
            continue
        if isinstance(statement, ast.ImportFrom) and all(
            alias.name != "*" for alias in statement.names
        ):
            if statement.level or (statement.module or "").startswith(
                ("oilfield_energy.", "__future__")
            ):
                continue
        if (
            isinstance(statement, ast.Assign)
            and len(statement.targets) == 1
            and isinstance(statement.targets[0], ast.Name)
            and statement.targets[0].id == "__all__"
            and isinstance(statement.value, (ast.List, ast.Tuple))
            and all(
                isinstance(item, ast.Constant) and isinstance(item.value, str)
                for item in statement.value.elts
            )
        ):
            continue
        return False
    return True


def audit(root: Path, registry: Registry) -> tuple[Finding, ...]:
    findings: dict[str, Finding] = {}

    def add(item: Finding) -> None:
        findings[item.key] = item

    for boundary in registry.boundaries:
        path = root / boundary.path
        if not path.is_dir():
            add(Finding("DOC-02", boundary.path, "<registry>", "missing directory"))
            continue
        if not (path / "README.md").is_file():
            add(Finding("DOC-01", boundary.path, "<registry>", "missing README.md"))
        extension = ".py" if boundary.language == "python" else ".ts"
        for public in boundary.public:
            part = public.removeprefix(boundary.module + ".").replace(".", "/")
            if (
                not (path / (part + extension)).is_file()
                and not (path / part / "__init__.py").is_file()
            ):
                add(
                    Finding(
                        "DOC-02", boundary.path, "<registry>", "missing public module " + public
                    )
                )
        if boundary.adr and not (root / "docs/architecture" / boundary.adr).is_file():
            add(Finding("DOC-03", boundary.path, "<registry>", "missing ADR " + boundary.adr))
    sources = {
        module_for_path(path.relative_to(root).as_posix()): path
        for path in sorted((root / "src/oilfield_energy").rglob("*.py"))
    }
    known_modules = frozenset(sources)
    for source, location in registry.compatibility_facades.items():
        if source not in known_modules:
            add(Finding("DOC-02", location, "<registry>", "missing compatibility facade"))
    for source, location in registry.namespace_markers.items():
        if source not in known_modules:
            add(Finding("DOC-02", location, "<registry>", "missing namespace initializer"))
    graph: dict[str, set[str]] = {}
    for source, path in sources.items():
        relative = path.relative_to(root).as_posix()
        if (
            registry.owner_of(source) is None
            and source not in registry.compatibility_facades
            and source not in registry.namespace_markers
        ):
            add(Finding("DOC-02", relative, "<module>", "unregistered production source"))
        text = path.read_text(encoding="utf-8")
        dependencies = imports(
            text, source, is_package=path.name == "__init__.py", known_modules=known_modules
        )
        graph[source] = {
            target for target, _symbol, _line in dependencies if target in known_modules
        }
        for target, symbol, line in dependencies:
            if violation(source, target, registry):
                add(Finding("DEP-01", relative, symbol, target, line))
        tree = ast.parse(text)
        if source in registry.namespace_markers and (
            relative != registry.namespace_markers[source]
            or len(tree.body) != 1
            or ast.get_docstring(tree) is None
        ):
            add(Finding("DOC-02", relative, "<module>", "namespace must contain only a docstring"))
        if source in registry.compatibility_facades and not _facade_exports_only(
            tree, source, registry
        ):
            add(
                Finding(
                    "DOC-02",
                    relative,
                    "<module>",
                    "compatibility facade must only re-export public names",
                )
            )
        aliases: dict[str, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                aliases.update((alias.asname or alias.name, alias.name) for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                aliases.update(
                    (alias.asname or alias.name, node.module + "." + alias.name)
                    for alias in node.names
                )
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            called = ast.unparse(node.func)
            head, dot, tail = called.partition(".")
            canonical = aliases.get(head, head) + (dot + tail if dot else "")
            if canonical in {
                "eval",
                "exec",
                "__import__",
                "builtins.eval",
                "builtins.exec",
                "builtins.__import__",
                "importlib.import_module",
            }:
                scopes = [
                    n
                    for n in ast.walk(tree)
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                    and n.lineno <= node.lineno <= (n.end_lineno or n.lineno)
                ]
                scope = max(scopes, key=lambda n: n.lineno).name if scopes else "<module>"
                add(Finding("DEP-03", relative, scope, canonical, node.lineno))

    visited: set[str] = set()
    active: list[str] = []

    def visit(source: str) -> None:
        if source in active:
            cycle = sorted(active[active.index(source) :])
            add(
                Finding(
                    "DEP-01",
                    sources[cycle[0]].relative_to(root).as_posix(),
                    "<cycle>",
                    " -> ".join(cycle),
                )
            )
            return
        if source in visited:
            return
        active.append(source)
        for target in sorted(graph[source]):
            visit(target)
        active.pop()
        visited.add(source)

    for source in graph:
        visit(source)
    return tuple(sorted(findings.values(), key=lambda f: f.key))

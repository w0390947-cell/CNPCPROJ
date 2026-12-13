"""Freeze exact files and reject drift before starting a prepared experiment."""

import json
import platform
from hashlib import sha256
from importlib.metadata import distributions
from pathlib import Path
from zipfile import ZipFile

from pydantic import BaseModel

from oilfield_energy.modules.resources.contracts import ValidationObjectSettings
from oilfield_energy.workflows.baseline_study.contracts import StudyInput
from oilfield_energy.workflows.paper_realtime.contracts import AsyncSettings

from .baseline_planner_contracts import PackagedStudyRecipe
from .paper_batch_contracts import FrozenBatch, PaperBatchCase, PaperBatchRequest


def _hash(content: bytes) -> str:
    return sha256(content).hexdigest()


def _package_files() -> dict[str, str]:
    root = Path(__file__).resolve().parents[2]
    return {
        "oilfield_energy/" + path.relative_to(root).as_posix(): _hash(path.read_bytes())
        for path in sorted(root.rglob("*"))
        if path.is_file() and path.suffix in (".py", ".json")
    }


def _environment() -> dict[str, str]:
    versions = {
        distribution.metadata["Name"].lower().replace("_", "-"): distribution.version
        for distribution in distributions()
        if distribution.metadata["Name"]
    }
    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "processor": platform.processor(),
        **{"distribution:" + name: value for name, value in sorted(versions.items())},
    }


def bundle_path(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    if Path(relative).is_absolute() or not path.is_relative_to(root.resolve()):
        raise ValueError("bundle path escapes its root")
    return path


def verify_bundle(
    root: Path, frozen: FrozenBatch, *, require_marker: bool = True
) -> None:
    if (
        require_marker
        and FrozenBatch.model_validate_json((root / "manifest.json").read_bytes())
        != frozen
    ):
        raise ValueError("frozen batch manifest changed")
    if _package_files() != frozen.package_files_sha256:
        raise ValueError("installed package differs from frozen wheel")
    if _environment() != frozen.environment:
        raise ValueError(
            "Python/platform/dependency environment differs from frozen batch"
        )
    required = {frozen.wheel}
    for case in frozen.request.cases:
        required.update(
            path
            for path in (
                case.input,
                case.planner_recipe,
                case.independent_object,
                case.async_settings,
            )
            if path is not None
        )
    if not required.issubset(frozen.files_sha256):
        raise ValueError("batch references an unbound input")
    for relative, expected in frozen.files_sha256.items():
        if _hash(bundle_path(root, relative).read_bytes()) != expected:
            raise ValueError(f"frozen file content changed: {relative}")


def freeze_bundle(request_file: Path, wheel: Path, output: Path) -> FrozenBatch:
    request = PaperBatchRequest.model_validate_json(
        request_file.read_text(encoding="utf-8")
    )
    package = _package_files()
    wheel_bytes = wheel.read_bytes()
    with ZipFile(wheel) as archive:
        if wheel.suffix != ".whl" or not any(
            name.endswith(".dist-info/WHEEL") for name in archive.namelist()
        ):
            raise ValueError("an installable Python wheel is required")
        wheel_package = {
            name: _hash(archive.read(name))
            for name in archive.namelist()
            if name.startswith("oilfield_energy/")
            and Path(name).suffix in (".py", ".json")
        }
    if package != wheel_package:
        raise ValueError("build a wheel matching the current package before freezing")
    # Validate every source before creating a bundle. Resolve relative paths
    # against the request file, never the user's incidental working directory.
    contents: dict[str, bytes] = {"package/" + wheel.name: wheel_bytes}
    cases: list[PaperBatchCase] = []
    for index, case in enumerate(request.cases):
        replacements: dict[str, str] = {}
        study: StudyInput | None = None
        recipe: PackagedStudyRecipe | None = None
        for key, value, model in (
            ("input", case.input, StudyInput),
            ("planner_recipe", case.planner_recipe, PackagedStudyRecipe),
            ("independent_object", case.independent_object, ValidationObjectSettings),
            ("async_settings", case.async_settings, AsyncSettings),
        ):
            if value is None:
                continue
            data = (request_file.parent / value).read_bytes()
            parsed: BaseModel = model.model_validate_json(data)
            if (
                isinstance(parsed, AsyncSettings)
                and case.mode == "asynchronous"
                and parsed.execution_mode != "asynchronous"
            ):
                raise ValueError(
                    "asynchronous batch mode requires asynchronous settings"
                )
            if isinstance(parsed, StudyInput):
                study = parsed
            if isinstance(parsed, PackagedStudyRecipe):
                recipe = parsed
            name = f"inputs/{index:04d}/{key}.json"
            contents[name] = data
            replacements[key] = name
        if study is None:
            raise ValueError(f"{case.label}: frozen case lacks a validated input")
        if study.candidate_configuration_sha256 and recipe is None:
            raise ValueError(f"{case.label}: production input requires planner recipe")
        if case.mode != "quality" and study.service_requests:
            raise ValueError(
                f"{case.label}: computation runner does not support service calls"
            )
        cases.append(
            PaperBatchCase.model_validate({**case.model_dump(), **replacements})
        )
    frozen = FrozenBatch(
        version="frozen-paper-batch-v2"
        if request.version == "paper-batch-request-v2"
        else "frozen-paper-batch-v1",
        request=PaperBatchRequest(version=request.version, cases=tuple(cases)),
        files_sha256={name: _hash(data) for name, data in contents.items()},
        package_files_sha256=package,
        environment=_environment(),
        wheel="package/" + wheel.name,
    )
    output.mkdir(parents=True, exist_ok=False)
    for name, data in contents.items():
        target = bundle_path(output, name)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(data)
    verify_bundle(output, frozen, require_marker=False)
    # Last-written marker; an interrupted copy is not an executable bundle.
    with (output / "manifest.json").open("x", encoding="utf-8") as stream:
        stream.write(frozen.model_dump_json(indent=2))
    return frozen


def result_inventory(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): _hash(path.read_bytes())
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def write_json(path: Path, document: object) -> None:
    with path.open("x", encoding="utf-8") as stream:
        json.dump(document, stream, ensure_ascii=False, indent=2, allow_nan=False)

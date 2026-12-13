"""Frozen package/input identity, owned failures and complete batch evidence."""

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

import pytest

from oilfield_energy.bootstrap.adapters.paper_bundle import freeze_bundle, verify_bundle
from oilfield_energy.bootstrap.paper_batch import run_bundle
from tests.support.baseline_study import small_study


@pytest.fixture(scope="module")
def wheel(tmp_path_factory):
    root = Path(__file__).resolve().parents[3]
    destination = tmp_path_factory.mktemp("paper-wheel")
    built = subprocess.run(
        [
            "uv",
            "build",
            str(root),
            "--wheel",
            "--no-sources",
            "--offline",
            "--no-build-isolation",
            "--python",
            sys.executable,
            "--out-dir",
            str(destination),
        ],
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert built.returncode == 0, built.stdout + built.stderr
    return next(destination.glob("*.whl"))


def request(tmp_path, count=1):
    (tmp_path / "input.json").write_text(
        small_study().model_dump_json(), encoding="utf-8"
    )
    path = tmp_path / "request.json"
    path.write_text(
        json.dumps(
            {
                "cases": [
                    {"label": f"case-{i}", "input": "input.json", "method": "P-common"}
                    for i in range(count)
                ]
            }
        ),
        encoding="utf-8",
    )
    return path


def test_freeze_requires_matching_wheel_and_rejects_file_or_manifest_drift(
    tmp_path, wheel
):
    frozen = freeze_bundle(request(tmp_path), wheel, tmp_path / "bundle")
    verify_bundle(tmp_path / "bundle", frozen)
    # The original preparation is not read after freezing.
    (tmp_path / "input.json").write_text("changed", encoding="utf-8")
    verify_bundle(tmp_path / "bundle", frozen)
    input_file = tmp_path / "bundle" / frozen.request.cases[0].input
    original = input_file.read_bytes()
    input_file.write_bytes(original + b" ")
    with pytest.raises(ValueError, match="content changed"):
        verify_bundle(tmp_path / "bundle", frozen)
    input_file.write_bytes(original)
    manifest = tmp_path / "bundle" / "manifest.json"
    changed = json.loads(manifest.read_text(encoding="utf-8"))
    changed["request"]["cases"][0]["method"] = "B1-common"
    manifest.write_text(json.dumps(changed), encoding="utf-8")
    with pytest.raises(ValueError, match="manifest changed"):
        verify_bundle(tmp_path / "bundle", frozen)


def test_real_owned_failure_is_retained_and_later_case_runs(
    tmp_path, wheel, monkeypatch
):
    freeze_bundle(request(tmp_path, 2), wheel, tmp_path / "bundle")
    from oilfield_energy.bootstrap import paper_batch

    original = subprocess.Popen
    calls = 0

    def launch(arguments, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            arguments = list(arguments)
            arguments[3] = "oilfield_energy.entrypoints.absent_test_worker"
        return original(arguments, **kwargs)

    monkeypatch.setattr(paper_batch.subprocess, "Popen", launch)
    assert not run_bundle(tmp_path / "bundle", tmp_path / "results")
    manifest = json.loads(
        (tmp_path / "results" / "batch.json").read_text(encoding="utf-8")
    )
    assert manifest[0]["status"] == "error"
    assert manifest[1]["status"] in ("certified", "uncertified")
    failed = tmp_path / "results" / "0000"
    assert (failed / "failure.json").exists() and (
        failed / "failed-files.json"
    ).exists()
    complete = tmp_path / "results" / "0001"
    assert (complete / "execution" / "P-common.json").exists()
    receipt = json.loads((complete / "receipt.json").read_text(encoding="utf-8"))
    for name, digest in receipt["files_sha256"].items():
        assert sha256((complete / name).read_bytes()).hexdigest() == digest
    assert json.loads(
        (complete / "execution" / "case-completion.json").read_text(encoding="utf-8")
    )["cold_process"]
    with pytest.raises(FileExistsError):
        run_bundle(tmp_path / "bundle", tmp_path / "results")


def test_frozen_paths_cannot_escape_bundle(tmp_path, wheel):
    frozen = freeze_bundle(request(tmp_path), wheel, tmp_path / "bundle")
    changed = frozen.model_copy(
        update={"files_sha256": {**frozen.files_sha256, "../input.json": "0" * 64}}
    )
    (tmp_path / "bundle" / "manifest.json").write_text(
        changed.model_dump_json(), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="escapes"):
        verify_bundle(tmp_path / "bundle", changed)


def test_computation_v2_freezes_settings_and_runs_resident_worker(tmp_path, wheel):
    from oilfield_energy.workflows.paper_realtime.contracts import AsyncSettings

    path = request(tmp_path)
    settings = tmp_path / "settings.json"
    settings.write_text(
        AsyncSettings(
            execution_mode="quality", launch_mode="resident_warm"
        ).model_dump_json(),
        encoding="utf-8",
    )
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["version"] = "paper-batch-request-v2"
    payload["cases"][0].update(mode="computational", async_settings="settings.json")
    path.write_text(json.dumps(payload), encoding="utf-8")
    frozen = freeze_bundle(path, wheel, tmp_path / "bundle")
    assert frozen.version == "frozen-paper-batch-v2"
    verify_bundle(tmp_path / "bundle", frozen)
    run_bundle(tmp_path / "bundle", tmp_path / "results")
    entry = json.loads((tmp_path / "results/batch.json").read_bytes())[0]
    assert entry["status"] in ("certified", "uncertified"), entry
    result = json.loads((tmp_path / "results/0000/execution/result.json").read_bytes())
    assert result["settings"]["launch_mode"] == "resident_warm"
    assert result["settings"]["execution_mode"] == "quality"

"""Publication and failure guarantees without invoking any numerical solver."""

import json
import pytest

from oilfield_energy.workflows.study_execution.adapters.local_archive import (
    LocalStudyArchive,
)
from oilfield_energy.workflows.study_execution.api import execute_batch, execute_study
from oilfield_energy.workflows.study_execution.contracts import StudyResult, StudyRun


def test_completed_rejection_keeps_result_identity_and_original_documents(tmp_path):
    original = object()
    request = object()

    output = tmp_path / "run"

    def runner(value):
        assert value is request
        assert json.loads((output / "study.json").read_text())["status"] == "running"
        return StudyResult(
            original,
            {"result.json": '{"algorithm": null, "status": "rejected"}'},
            False,
        )

    result = execute_study(
        StudyRun(request, '{"request": 17}'), runner, LocalStudyArchive(output)
    )
    assert result.value is original
    assert json.loads((output / "request.json").read_text()) == {"request": 17}
    assert json.loads((output / "result.json").read_text()) == {
        "algorithm": None,
        "status": "rejected",
    }
    assert json.loads((output / "study.json").read_text())["certified"] is False


def test_batch_continues_after_failure_and_distinguishes_rejection(tmp_path):
    error = RuntimeError("engine unavailable")

    def runner(value):
        if value == 0:
            raise error
        return StudyResult(value, {"result.json": str(value)}, value == 2)

    output = tmp_path / "batch"
    assert not execute_batch(
        [StudyRun(i, str(i)) for i in range(3)], runner, LocalStudyArchive(output)
    )
    rows = json.loads((output / "batch.json").read_text())
    assert [row["status"] for row in rows] == ["error", "uncertified", "certified"]
    assert json.loads((output / "0000/study.json").read_text())["status"] == "failed"
    assert json.loads((output / "0000/failure.json").read_text())["message"] == str(
        error
    )
    assert not (output / "0000/result.json").exists()
    assert (output / "0002/result.json").is_file()


def test_single_failure_preserves_exception_identity(tmp_path):
    error = ValueError("invalid computation")

    def runner(value):
        raise error

    output = tmp_path / "failed"
    with pytest.raises(ValueError) as caught:
        execute_study(StudyRun(0, "0"), runner, LocalStudyArchive(output))
    assert caught.value is error
    assert json.loads((output / "study.json").read_text())["status"] == "failed"


def test_existing_directory_prevents_compute_and_preserves_evidence(tmp_path):
    evidence = tmp_path / "result.json"
    evidence.write_bytes(b"original")

    def runner(value):
        pytest.fail("existing archives must be rejected before computation")

    with pytest.raises(FileExistsError):
        execute_study(StudyRun(0, "0"), runner, LocalStudyArchive(tmp_path))
    assert evidence.read_bytes() == b"original"


def test_interrupt_keeps_running_marker_and_is_not_swallowed_by_batch(tmp_path):
    def runner(value):
        raise KeyboardInterrupt

    output = tmp_path / "interrupted"
    with pytest.raises(KeyboardInterrupt):
        execute_batch(
            [StudyRun(0, "0"), StudyRun(1, "1")], runner, LocalStudyArchive(output)
        )
    assert json.loads((output / "0000/study.json").read_text())["status"] == "running"
    assert not (output / "0001").exists()
    assert not (output / "batch.json").exists()


def test_failed_atomic_replace_preserves_last_complete_file(monkeypatch, tmp_path):
    archive = LocalStudyArchive(tmp_path / "atomic")
    archive.create()
    archive.write_document("study.json", '{"status": "running"}')

    def fail_replace(*args):
        raise OSError("disk unavailable")

    monkeypatch.setattr(
        "oilfield_energy.workflows.study_execution.adapters.local_archive.os.replace",
        fail_replace,
    )
    with pytest.raises(OSError, match="disk unavailable"):
        archive.write_document("study.json", '{"status": "completed"}')
    assert (
        json.loads((tmp_path / "atomic/study.json").read_text())["status"] == "running"
    )
    assert [p.name for p in (tmp_path / "atomic").iterdir()] == ["study.json"]


@pytest.mark.parametrize(
    "name",
    [
        "../outside.json",
        "a/b.json",
        "a\\b.json",
        "C:outside.json",
        "..",
        "",
        "NUL.json",
        "a?.json",
        "trailing.",
    ],
)
def test_unsafe_document_and_child_names_are_rejected(tmp_path, name):
    archive = LocalStudyArchive(tmp_path / "safe")
    archive.create()
    with pytest.raises(ValueError):
        archive.write_document(name, "null")
    with pytest.raises(ValueError):
        archive.child(name)


def test_reserved_documents_cannot_forge_completion(tmp_path):
    def runner(value):
        return StudyResult(value, {"study.json": '{"status": "completed"}'}, True)

    output = tmp_path / "reserved"
    with pytest.raises(ValueError, match="reserved"):
        execute_study(StudyRun(0, "0"), runner, LocalStudyArchive(output))
    assert json.loads((output / "study.json").read_text())["status"] == "failed"


def test_expired_study_keeps_prepared_documents_without_completion(tmp_path):
    output = tmp_path / "expired"

    def deadline():
        assert (output / "result.json").is_file()
        assert json.loads((output / "study.json").read_bytes())["status"] == "running"
        raise TimeoutError("study budget expired")

    with pytest.raises(TimeoutError, match="study budget expired"):
        execute_study(
            StudyRun(0, "0"),
            lambda value: StudyResult(value, {"result.json": "0"}, True),
            LocalStudyArchive(output),
            authorize_completion=deadline,
        )

    assert json.loads((output / "study.json").read_bytes())["status"] == "failed"
    assert json.loads((output / "failure.json").read_bytes())["type"] == "TimeoutError"


def test_empty_batch_creates_nothing(tmp_path):
    output = tmp_path / "empty"
    with pytest.raises(ValueError, match="at least one"):
        execute_batch(
            [], lambda value: StudyResult(value, {}, True), LocalStudyArchive(output)
        )
    assert not output.exists()

"""Run once, preserve evidence, and publish completion only after its documents."""

from typing import Callable, Sequence, TypeVar

from .contracts import (
    BatchEntry,
    StudyArchive,
    StudyBatchManifest,
    StudyFailure,
    StudyPublication,
    StudyResult,
    StudyRun,
)

RequestT = TypeVar("RequestT")
ResultT = TypeVar("ResultT")
_RESERVED = frozenset({"request.json", "study.json", "failure.json", "batch.json"})


def execute_study(
    run: StudyRun[RequestT],
    runner: Callable[[RequestT], StudyResult[ResultT]],
    archive: StudyArchive,
    *,
    authorize_completion: Callable[[], object] | None = None,
) -> StudyResult[ResultT]:
    """Never overwrite a run; preserve rejection and propagate computation errors.

    No compute is attempted unless exclusive archive creation succeeds. A
    study.json with status=completed is the publication marker, written last.
    Earlier files alone do not establish completion. Interrupted runs remain
    running; exception failures receive diagnostics and a failed marker.
    """
    archive.create()
    archive.write_document("request.json", run.request_json)
    archive.write_document(
        "study.json",
        StudyPublication(status="running").model_dump_json(exclude_none=True),
    )
    try:
        if _RESERVED.intersection(run.inputs):
            raise ValueError("study input uses a reserved archive filename")
        for name, document in run.inputs.items():
            archive.write_document(name, document)
        result = runner(run.request)
        if (_RESERVED | run.inputs.keys()).intersection(result.documents):
            raise ValueError("study result uses a reserved archive filename")
        for name, document in result.documents.items():
            archive.write_document(name, document)
        if authorize_completion is not None:
            authorize_completion()
        archive.write_document(
            "study.json",
            StudyPublication(
                status="completed",
                certified=result.certified,
                documents=("request.json", *run.inputs, *result.documents),
            ).model_dump_json(),
        )
        return result
    except Exception as error:
        # Persistence errors also propagate; their chained exception retains
        # the computation error if failure publication itself cannot complete.
        archive.write_document(
            "failure.json",
            StudyFailure(type=type(error).__name__, message=str(error)).model_dump_json(),
        )
        archive.write_document(
            "study.json",
            StudyPublication(status="failed").model_dump_json(exclude_none=True),
        )
        raise


def execute_batch(
    runs: Sequence[StudyRun[RequestT]],
    runner: Callable[[RequestT], StudyResult[ResultT]],
    archive: StudyArchive,
    *,
    authorize_completion: Callable[[], object] | None = None,
) -> bool:
    """Run independent cases serially; return true only if all are certified.

    Individual Exception failures are recorded and do not suppress later runs.
    Interrupts (BaseException) propagate. A batch publication error propagates
    rather than reporting success. Empty batches are rejected before creation.
    """
    if not runs:
        raise ValueError("study batch must contain at least one request")
    archive.create()
    rows: list[BatchEntry] = []
    for index, run in enumerate(runs):
        name = f"{index:04d}"
        try:
            result = execute_study(
                run, runner, archive.child(name), authorize_completion=authorize_completion
            )
            status = "certified" if result.certified else "uncertified"
            rows.append(BatchEntry(run=name, status=status))
        except Exception as error:
            rows.append(
                BatchEntry(
                    run=name,
                    status="error",
                    type=type(error).__name__,
                    message=str(error),
                )
            )
    archive.write_document(
        "batch.json", StudyBatchManifest(tuple(rows)).model_dump_json(exclude_none=True)
    )
    return all(row.status == "certified" for row in rows)

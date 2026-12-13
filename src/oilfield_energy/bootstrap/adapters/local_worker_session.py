"""Apply the simulation execution workflow to one local attempt directory."""

import logging
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pydantic import JsonValue

from ...runtime.algorithm_trace import AlgorithmTrace
from ...runtime.job_files import atomic_write_json, utc_now, write_job_status
from ...runtime.live_journal import LiveJournal
from ...workflows.research_case.contracts_hour import HourStudyResult
from ...workflows.simulation.contracts_job import JobStatus
from ...workflows.simulation.prepared_fleet import SimulationInput
from ...workflows.simulation.session_execution import SimulationRunner, execute_session

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _LocalSession:
    directory: Path
    publish_result: Callable[[Path, object], None]

    def read_status(self) -> JobStatus:
        return JobStatus.model_validate_json(
            (self.directory / "status.json").read_text(encoding="utf-8")
        )

    def read_request(self) -> bytes:
        return (self.directory / "request.json").read_bytes()

    def write_status(self, status: JobStatus) -> None:
        write_job_status(self.directory, status)

    def start_display(self) -> Callable[[dict[str, JsonValue]], None]:
        return LiveJournal(self.directory).publish

    def start_trace(self) -> AlgorithmTrace | None:
        try:
            return AlgorithmTrace(LiveJournal(self.directory, channel="algorithm").publish)
        except OSError:
            logger.warning("Algorithm observation journal could not start", exc_info=True)
            return None

    def write_result(self, payload: object) -> None:
        self.publish_result(self.directory / "result.json", payload)

    def write_failure(self, error: Exception) -> None:
        text = "".join(traceback.format_exception(error))
        (self.directory / "error.txt").write_text(text, encoding="utf-8")


def run_local_session(
    session: Path,
    simulate: SimulationRunner,
    *,
    write_result: Callable[[Path, object], None] = atomic_write_json,
    load_research_case: Callable[[dict[str, object]], SimulationInput] | None = None,
    load_prepared_case: Callable[[object], SimulationInput] | None = None,
    run_hour_case: Callable[[dict[str, object]], HourStudyResult] | None = None,
) -> None:
    execute_session(
        _LocalSession(session, write_result),
        simulate,
        now=utc_now,
        load_research_case=load_research_case,
        load_prepared_case=load_prepared_case,
        run_hour_case=run_hour_case,
    )

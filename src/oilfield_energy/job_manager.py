"""单机网页仿真任务队列与独立工作进程管理。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from collections import OrderedDict
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from threading import RLock
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from .runtime.job_lease import JobRootLease
from .runtime.retention import RetentionCapacityError, RetentionPolicy
from .runtime.retention_store import (
    RetentionStore,
    StorageUsage,
    is_job_id,
    is_plain_directory,
)
from .runtime.job_budget import (
    JobExecutionLimits,
    JobExecutionRecord,
    JobQueueCapacityError,
)
from .runtime.worker_deadline import WorkerDeadline
from .runtime.worker_process import WorkerLaunch, WorkerLauncher, launch_worker
from .service import (
    ProgressUpdate,
    ResearchSimulationRequest,
    ScenarioType,
    SimulationResult,
    SimulationStage,
)
from .workflows.cluster_execution.contracts import RollingProgress
from .workflows.research_case.contracts_hour import FrozenFleetRun, FrozenHourRun, HourStudyInput, HourStudyResult
from .workflows.research_case.contracts_cluster_fleet import FrozenClusterFleetRun


class JobState(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


class JobStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")

    simulation_id: str
    name: str
    state: JobState
    created_at: str
    updated_at: str
    stage: str | None = None
    stage_label: str | None = None
    stage_sequence: int | None = None
    total_stages: int = Field(default=6, ge=1)
    rolling: RollingProgress | None = None
    result_available: bool = False
    error_code: str | None = None
    error_message: str | None = None
    result_kind: Literal["hourly_dispatch"] | None = Field(default=None, exclude_if=lambda value: value is None)
    local_operation_incomplete: Literal[True] | None = Field(default=None, exclude_if=lambda value: value is None)


class RunHistoryEntry(BaseModel):
    simulation_id: str
    name: str
    created_at: str
    state: JobState
    research: bool
    result_kind: Literal["hourly_dispatch"] | None = Field(default=None, exclude_if=lambda value: value is None)
    local_operation_incomplete: Literal[True] | None = Field(default=None, exclude_if=lambda value: value is None)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def atomic_write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix="", suffix=".tmp")
    temporary = Path(name)
    # Full second-level evidence is machine-read; indenting millions of values
    # delays publication while the manager is synchronizing the finished job.
    compact = path.name == "result.json"
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=None if compact else 2,
                      separators=(",", ":") if compact else None, allow_nan=False)
        # Windows readers may briefly hold a handle without delete sharing.
        for attempt in range(8):
            try:
                temporary.replace(path)
                return
            except PermissionError:
                if os.name != "nt" or attempt == 7:
                    raise
                time.sleep(0.01 * (attempt + 1))
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def write_job_status(session_dir: Path, status: JobStatus) -> None:
    atomic_write_json(session_dir / "status.json", status.model_dump(mode="json"))


def progress_status(base: JobStatus, update: ProgressUpdate) -> JobStatus:
    # The pure computation finishes before the worker/manager publish result.json.
    # Terminal status belongs exclusively to that publication boundary.
    if base.state not in {JobState.QUEUED, JobState.RUNNING}:
        return base
    saving = update.stage is SimulationStage.SUCCEEDED
    return base.model_copy(
        update={
            "state": JobState.RUNNING,
            "updated_at": utc_now(),
            "stage": SimulationStage.SERIALIZING.value
            if saving
            else update.stage.value,
            "stage_label": "正在保存仿真结果" if saving else update.label,
            "stage_sequence": update.sequence,
            "total_stages": update.total_stages,
            "rolling": update.rolling if update.rolling is not None else base.rolling,
        }
    )


def worker_exit_failure(log_path: Path, exit_code: int) -> tuple[str, str]:
    """Translate a process-level failure without exposing raw worker output."""
    try:
        log_tail = log_path.read_text(encoding="utf-8", errors="replace")[-16_384:]
    except OSError:
        log_tail = ""
    if (
        "Error while finding module specification for" in log_tail
        or "No module named " in log_tail
    ):
        return (
            "WORKER_IMPORT_FAILED",
            "仿真工作进程无法导入项目包；请在当前 Python 环境安装项目后重启仿真服务",
        )
    return "WORKER_EXITED", f"仿真工作进程异常退出，代码 {exit_code}"


class SimulationJobManager:
    """最多运行一个重型子进程，其余会话按创建顺序排队。"""

    def __init__(
        self,
        root: Path | None = None,
        *,
        worker_module: str = "oilfield_energy.entrypoints.simulation_worker",
        retention: RetentionPolicy = RetentionPolicy(),
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        monotonic_clock: Callable[[], float] = time.monotonic,
        execution_limits: JobExecutionLimits = JobExecutionLimits(),
        worker_launcher: WorkerLauncher = launch_worker,
    ) -> None:
        limits = JobExecutionLimits.model_validate(execution_limits.model_dump())
        project_root = Path(__file__).resolve().parents[2]
        self.root = (root or project_root / "results" / "web_sessions").resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._maintenance_lock = RLock()
        self._clock, self._monotonic = clock, monotonic_clock
        self._next_cleanup = 0.0
        self._retention_policy = retention
        self._storage_usage = StorageUsage()
        self._worker_module = worker_module
        self._worker_launcher = worker_launcher
        self._execution_limits = limits
        self._deadlines: dict[str, float] = {}
        # Keep the worker's BLAS policy with its queue entry until launch.
        self._queue: OrderedDict[str, bool] = OrderedDict()
        self._active_id: str | None = None
        self._active_process: subprocess.Popen[bytes] | None = None
        self._active_attempt: Path | None = None
        self._active_deadline: WorkerDeadline | None = None
        self._closed = False
        self._lease = JobRootLease(self.root)
        self._retention: RetentionStore | None = None
        try:
            self._recover_existing_sessions()
            self._retention = RetentionStore(self.root, retention)
            self._retention.record(
                self._clock(), "configured", policy=retention.model_dump()
            )
            self.cleanup(force=True)
        except Exception:
            if self._retention is not None:
                self._retention.close()
            self._lease.close()
            raise

    def _session_dir(self, simulation_id: str) -> Path:
        if not simulation_id or any(
            character not in "0123456789abcdef" for character in simulation_id
        ):
            raise KeyError("unknown simulation")
        lexical = self.root / simulation_id
        candidate = lexical.resolve()
        if (
            candidate.parent != self.root
            or candidate != lexical
            or lexical.is_symlink()
        ):
            raise KeyError("unknown simulation")
        return candidate

    def _read_status(self, simulation_id: str) -> JobStatus:
        path = self._session_dir(simulation_id) / "status.json"
        if not path.is_file():
            raise KeyError("unknown simulation")
        return JobStatus.model_validate_json(path.read_text(encoding="utf-8"))

    def _recover_existing_sessions(self) -> None:
        for status_path in self.root.glob("*/status.json"):
            try:
                if not is_job_id(status_path.parent.name) or not is_plain_directory(
                    status_path.parent
                ):
                    continue
                status = JobStatus.model_validate_json(
                    status_path.read_text(encoding="utf-8")
                )
                if status.simulation_id != status_path.parent.name:
                    continue
            except (OSError, ValueError):
                continue
            if status.state in {JobState.RUNNING, JobState.QUEUED}:
                write_job_status(
                    status_path.parent,
                    status.model_copy(
                        update={
                            "state": JobState.INTERRUPTED,
                            "stage": "interrupted",
                            "stage_label": "服务重启，任务已中断",
                            "result_available": False,
                            "updated_at": self._clock().isoformat(),
                            "error_code": "SERVICE_RESTARTED",
                            "error_message": "网页服务重启，原工作进程状态已失效",
                        }
                    ),
                )

    def _refresh(self) -> None:
        if self._closed:
            return
        for simulation_id in tuple(self._queue):
            if self._monotonic() >= self._deadlines[simulation_id]:
                del self._queue[simulation_id]
                self._timeout_job(self._read_status(simulation_id))
                del self._deadlines[simulation_id]
        if self._active_process is not None:
            self._collect_active()
        while self._active_process is None and self._queue:
            self._start_next()

    def _timeout_job(self, status: JobStatus) -> None:
        self._fail_job(
            status,
            "JOB_DEADLINE_EXCEEDED",
            "任务总时间预算已耗尽，未发布完成结果；这不表示数学模型不可行",
        )

    def _clear_active(self) -> None:
        """Called only after confirming the process and its watcher stopped."""
        if self._active_id is not None:
            self._deadlines.pop(self._active_id, None)
        self._active_id = None
        self._active_process = None
        self._active_attempt = None
        self._active_deadline = None

    def _collect_active(self) -> None:
        """Only the live coordinator publishes canonical status and results."""
        process, simulation_id, attempt = (
            self._active_process,
            self._active_id,
            self._active_attempt,
        )
        assert process is not None and simulation_id is not None and attempt is not None
        supervisor = self._active_deadline
        assert supervisor is not None
        exit_code = process.poll()
        current = self._read_status(simulation_id)
        if supervisor.expired or self._monotonic() >= self._deadlines[simulation_id]:
            supervisor.stop()
            self._timeout_job(current)
            self._clear_active()
            return
        try:
            reported = JobStatus.model_validate_json(
                (attempt / "status.json").read_bytes()
            )
            if reported.simulation_id != simulation_id:
                raise ValueError("worker status identity mismatch")
        except (OSError, ValueError):
            reported = None
        session = self._session_dir(simulation_id)
        if current.state is JobState.RUNNING:
            if exit_code is None:
                if (
                    reported is not None
                    and reported.state is JobState.RUNNING
                    and reported != current
                ):
                    write_job_status(session, reported)
            elif (
                exit_code == 0
                and reported is not None
                and reported.state is JobState.SUCCEEDED
            ):
                try:
                    raw = (attempt / "result.json").read_bytes()
                    if current.result_kind == "hourly_dispatch":
                        frozen = FrozenHourRun.model_validate_json((session / "request.json").read_bytes())
                        source = HourStudyInput.model_validate_json(frozen.study_json)
                        result = HourStudyResult.model_validate_json(raw)
                        if (
                            reported.result_kind != current.result_kind
                            or result.case_id != source.source_case_id
                            or result.source_input_sha256 != source.source_input_sha256
                            or result.study_input_sha256 != frozen.study_input_sha256
                            or result.code_sha256 != frozen.code_sha256
                            or result.runtime_versions != frozen.runtime_versions
                        ):
                            raise ValueError("hourly result provenance mismatch")
                    else:
                        result = SimulationResult.model_validate_json(raw)
                    del raw
                    atomic_write_json(
                        session / "result.json", result.model_dump(mode="json")
                    )
                    provenance = attempt / "input_provenance.json"
                    if provenance.is_file():
                        atomic_write_json(
                            session / provenance.name,
                            json.loads(provenance.read_bytes()),
                        )
                    if supervisor.try_complete():
                        write_job_status(
                            session,
                            reported.model_copy(
                                update={
                                    "result_available": True,
                                    "updated_at": self._clock().isoformat(),
                                }
                            ),
                        )
                    else:
                        self._timeout_job(current)
                except (OSError, ValueError):
                    self._fail_job(
                        current, "INVALID_WORKER_RESULT", "工作进程未提供完整有效结果"
                    )
            elif reported is not None and reported.state is JobState.FAILED:
                write_job_status(
                    session,
                    reported.model_copy(
                        update={"updated_at": self._clock().isoformat()}
                    ),
                )
            else:
                code, message = worker_exit_failure(session / "logs.txt", exit_code)
                self._fail_job(current, code, message)
        if exit_code is not None:
            supervisor.stop()
            self._clear_active()

    def _fail_job(self, status: JobStatus, code: str, message: str) -> None:
        write_job_status(
            self._session_dir(status.simulation_id),
            status.model_copy(
                update={
                    "state": JobState.FAILED,
                    "stage": "failed",
                    "stage_label": "仿真失败",
                    "updated_at": self._clock().isoformat(),
                    "result_available": False,
                    "error_code": code,
                    "error_message": message,
                }
            ),
        )

    def _start_next(self) -> None:
        simulation_id, single_optimizer = self._queue.popitem(last=False)
        session_dir = self._session_dir(simulation_id)
        status = self._read_status(simulation_id)
        if self._monotonic() >= self._deadlines[simulation_id]:
            self._timeout_job(status)
            del self._deadlines[simulation_id]
            return
        running = status.model_copy(
            update={
                "state": JobState.RUNNING,
                "updated_at": self._clock().isoformat(),
                "stage": "worker_starting",
                "stage_label": "正在启动独立仿真进程",
            }
        )
        write_job_status(session_dir, running)
        environment = os.environ.copy()
        environment.pop("PYTHONPATH", None)
        thread_settings = {}
        if single_optimizer:
            # Native libraries allocate thread workspaces during import.
            for key in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
                thread_settings[key] = environment.setdefault(key, "1")
        try:
            # Old workers never receive the canonical directory as their output.
            attempt = session_dir / "attempts" / uuid4().hex
            attempt.mkdir(parents=True, exist_ok=False)
            atomic_write_json(
                session_dir / "execution.json",
                {
                    "schema_version": "job-execution-v1",
                    "attempt_id": attempt.name,
                    "publication": "coordinator_only",
                    **({"thread_environment": thread_settings} if thread_settings else {}),
                },
            )
            for filename in (
                "request.json",
                "execution_policy.json",
            ):
                source = session_dir / filename
                if source.is_file():
                    shutil.copyfile(source, attempt / filename)
            write_job_status(attempt, running)
            with (session_dir / "logs.txt").open("ab") as log_handle:
                process = self._worker_launcher(
                    WorkerLaunch(
                        self._worker_module, attempt, environment, log_handle.fileno()
                    )
                )
            supervisor = WorkerDeadline(
                process,
                self._deadlines[simulation_id],
                clock=self._monotonic,
                interval_seconds=self._execution_limits.watchdog_interval_seconds,
            )
        except (OSError, RuntimeError):
            self._fail_job(running, "WORKER_START_FAILED", "无法启动仿真工作进程")
            del self._deadlines[simulation_id]
            return
        self._active_id = simulation_id
        self._active_process = process
        self._active_attempt = attempt
        self._active_deadline = supervisor

    def create(self, request: ResearchSimulationRequest, *, research: dict | None = None) -> JobStatus:
        # Keep admissions serialized with maintenance, but not with result reads
        # during recursive erasure. Lock order is always maintenance -> state.
        with self._maintenance_lock:
            self.cleanup(force=True)
            with self._lock:
                if self._closed:
                    raise RuntimeError("simulation job manager is closed")
                if not self._storage_usage.complete:
                    raise RetentionCapacityError(
                        "无法完整统计仿真任务占用，请检查任务目录权限及清理日志后重试"
                    )
                if self._storage_usage.bytes >= self._retention_policy.max_bytes:
                    raise RetentionCapacityError(
                        "仿真任务存储已达容量上限，自动清理后仍无足够空间；请等待运行任务结束或检查清理日志后重试"
                    )
                return self._create(request, research)

    def _create(self, request: ResearchSimulationRequest, research: dict | None = None) -> JobStatus:
        with self._lock:
            if self._closed:
                raise RuntimeError("simulation job manager is closed")
            self._refresh()
            if len(self._queue) >= self._execution_limits.max_queued_jobs:
                raise JobQueueCapacityError(
                    "等待队列已达配置上限，请等待已有任务结束后重试"
                )
            simulation_id = uuid4().hex
            admitted_tick = self._monotonic()
            admitted = self._clock()
            runtime_record = JobExecutionRecord(
                job_id=simulation_id,
                limits=self._execution_limits,
                admitted_at=admitted,
                deadline_at=admitted
                + timedelta(seconds=self._execution_limits.total_seconds),
            )
            deadline = admitted_tick + self._execution_limits.total_seconds
            session_dir = self._session_dir(simulation_id)
            session_dir.mkdir(parents=True, exist_ok=False)
            atomic_write_json(
                session_dir / "request.json", research if research is not None else request.model_dump(mode="json")
            )
            atomic_write_json(
                session_dir / "execution_policy.json",
                runtime_record.model_dump(mode="json"),
            )
            now = self._clock().isoformat()
            status = JobStatus(
                simulation_id=simulation_id,
                name=request.name,
                state=JobState.QUEUED,
                created_at=now,
                updated_at=now,
                stage="queued",
                stage_label="等待仿真进程",
                result_kind="hourly_dispatch" if research and research.get("research_version") == 2 else None,
            )
            write_job_status(session_dir, status)
            case = (research or {}).get("case") or {}
            profile = case.get("fleet_profile") or {}
            self._queue[simulation_id] = (
                request.scenario_type == ScenarioType.SINGLE_MICROGRID
                and profile.get("local_rules") is None
            )
            self._deadlines[simulation_id] = deadline
            self._refresh()
            return self._read_status(simulation_id)

    def recent_single_results(self) -> list[JobStatus]:
        return self._recent_results()

    @staticmethod
    def _retired_request(record: object) -> bool:
        if not isinstance(record, dict):
            return False
        request = record.get("request", record)
        if not isinstance(request, dict):
            return False
        events = request.get("events")
        return request.get("scenario_type") == "communication_fault" or (
            isinstance(events, list) and any(
                isinstance(event, dict) and event.get("event_type") in (
                    "communication_outage", "communication_packet_loss",
                )
                for event in events
            )
        )

    def _web_job_request(self, simulation_id: str) -> dict:
        try:
            record = json.loads((self._session_dir(simulation_id) / "request.json").read_bytes())
        except (FileNotFoundError, ValueError):
            return {}
        if self._retired_request(record):
            raise KeyError(simulation_id)
        return record if isinstance(record, dict) else {}

    def require_web_visible(self, simulation_id: str) -> None:
        """Keep retired jobs unavailable by ID while retaining their stored evidence."""
        self._web_job_request(simulation_id)

    def research_record(self, simulation_id: str) -> dict:
        return self._research_record(simulation_id, version=1)

    def fleet_record(self, simulation_id: str) -> FrozenFleetRun | None:
        try:
            raw = self._research_record(simulation_id, version=3)
        except KeyError:
            return None
        return FrozenFleetRun.model_validate(raw)

    def cluster_fleet_record(self, simulation_id: str) -> FrozenClusterFleetRun | None:
        try:
            raw = self._research_record(simulation_id, version=4)
        except KeyError:
            return None
        return FrozenClusterFleetRun.model_validate(raw)

    def is_local_research(self, simulation_id: str) -> bool:
        """Check whether a visible Web job requires local editor access."""
        record = self._web_job_request(simulation_id)
        return (
            record.get("research_version") == 2
            or record.get("research_version") in (3, 4) and not record.get("case", {}).get("portable", False)
        )

    def hour_record(self, simulation_id: str) -> FrozenHourRun:
        return FrozenHourRun.model_validate(self._research_record(simulation_id, version=2))

    def _research_record(self, simulation_id: str, *, version: int) -> dict:
        with self._lock:
            self._read_status(simulation_id)
            record = json.loads((self._session_dir(simulation_id) / "request.json").read_bytes())
            if self._retired_request(record) or record.get("research_version") != version:
                raise KeyError("not a research job")
            return record

    def research_runs(self, *, local_editor: bool = False) -> list[JobStatus]:
        with self._lock:
            statuses = []
            for session in self.root.iterdir():
                if not is_job_id(session.name) or not is_plain_directory(session):
                    continue
                try:
                    record = json.loads((session / "request.json").read_bytes())
                    if not isinstance(record, dict) or self._retired_request(record) or not (
                        record.get("research_version") == 1
                        or record.get("research_version") in (3, 4)
                        and (local_editor or record.get("case", {}).get("portable", False))
                    ):
                        continue
                    statuses.append(self._read_status(session.name))
                except (FileNotFoundError, ValueError, KeyError):
                    continue
            return sorted(statuses, key=lambda s: s.created_at, reverse=True)[:50]

    def run_history(self, scenario: str) -> list[RunHistoryEntry]:
        """Read retained requests and atomic status snapshots without blocking workers."""
        entries: list[tuple[datetime, RunHistoryEntry]] = []
        for session in self.root.iterdir():
            if not is_job_id(session.name) or not is_plain_directory(session):
                continue
            try:
                record = json.loads((session / "request.json").read_bytes())
                if self._retired_request(record):
                    continue
                research = isinstance(record, dict) and record.get("research_version") in (1, 2, 3, 4)
                request = record.get("request") if research else record
                if not isinstance(request, dict) or request.get("scenario_type", "single_microgrid") != scenario:
                    continue
                status = self._read_status(session.name)
                created = datetime.fromisoformat(status.created_at.replace("Z", "+00:00"))
                if created.tzinfo is None or status.simulation_id != session.name:
                    continue
                entry = RunHistoryEntry(simulation_id=status.simulation_id, name=status.name,
                                        created_at=status.created_at, state=status.state, research=research,
                                        result_kind=status.result_kind,
                                        local_operation_incomplete=status.local_operation_incomplete)
                entries.append((created, entry))
            except (FileNotFoundError, ValueError, KeyError):
                continue
        entries.sort(key=lambda item: (item[0], item[1].simulation_id), reverse=True)
        return [entry for _, entry in entries]

    def recent_patent2_results(self) -> list[JobStatus]:
        return self._recent_results(patent2=True)

    def _recent_results(self, *, patent2: bool = False) -> list[JobStatus]:
        """List retained completed fixed-example candidates, newest task first."""
        with self._lock:
            self._refresh()
            matches: list[JobStatus] = []
            for session in self.root.iterdir():
                try:
                    if not is_job_id(session.name) or not is_plain_directory(session):
                        continue
                    status = self._read_status(session.name)
                    created = datetime.fromisoformat(
                        status.created_at.replace("Z", "+00:00")
                    )
                    if created.tzinfo is None:
                        continue
                    if (
                        status.simulation_id != session.name
                        or status.state is not JobState.SUCCEEDED
                        or not status.result_available
                        or not (session / "result.json").is_file()
                    ):
                        continue
                    request = json.loads((session / "request.json").read_bytes())
                    if self._retired_request(request):
                        continue
                    if patent2:
                        if (
                            request.get("patent2_case") in {"normal", "low_energy"}
                            and request.get("scenario_type") == "cluster_coordination"
                        ):
                            matches.append(status)
                        continue
                    if (
                        request.get("scenario_type") == "single_microgrid"
                        and request.get("region") == "SC"
                        and request.get("steps") == 8
                        and request.get("storage_enabled") is True
                        and not request.get("events")
                        and request.get("single_boundary") is None
                        and request.get("single_research") is None
                    ):
                        matches.append(status)
                except (OSError, ValueError, TypeError, KeyError, AttributeError):
                    continue
            return sorted(
                matches,
                key=lambda item: (
                    datetime.fromisoformat(
                        item.created_at.replace("Z", "+00:00")
                    ).timestamp(),
                    item.simulation_id,
                ),
                reverse=True,
            )

    def algorithm_trace(
        self, simulation_id: str, after: int = 0, stream: str | None = None
    ) -> dict:
        return self.live(simulation_id, after, stream, channel="algorithm")

    def live(
        self, simulation_id: str, after: int = 0, stream: str | None = None, *,
        channel: Literal["live", "algorithm"] = "live",
    ) -> dict:
        from .live_journal import read_live

        with self._lock:
            self._read_status(simulation_id)
            session = self._session_dir(simulation_id)
            execution = session / "execution.json"
            if execution.is_file():
                attempt_id = json.loads(execution.read_bytes()).get("attempt_id")
                if not isinstance(attempt_id, str) or not is_job_id(attempt_id):
                    raise KeyError("invalid execution attempt")
                attempts = session / "attempts"
                attempt = attempts / attempt_id
                if (
                    not is_plain_directory(attempts)
                    or not is_plain_directory(attempt)
                    or attempt.resolve() != attempt
                ):
                    raise KeyError("invalid execution directory")
                return read_live(attempt, after, stream, channel=channel)
            # Compatibility with historical sessions written directly by a worker.
            return read_live(session, after, stream, channel=channel)

    def get(self, simulation_id: str) -> JobStatus:
        with self._lock:
            self._refresh()
            return self._read_status(simulation_id)

    def tick(self) -> None:
        with self._lock:
            self._refresh()
        self.cleanup()

    def _finished_at(self, simulation_id: str) -> datetime | None:
        with self._lock:
            if simulation_id == self._active_id or simulation_id in self._queue:
                return None
            status = self._read_status(simulation_id)
            if status.simulation_id != simulation_id:
                raise ValueError("job status identity mismatch")
            if status.state in {JobState.QUEUED, JobState.RUNNING}:
                return None
            # Terminal updated_at is immutable; old results need no schema migration.
            end = datetime.fromisoformat(status.updated_at.replace("Z", "+00:00"))
            if end.utcoffset() is None:
                raise ValueError("terminal timestamp has no timezone")
            return end

    def _retire(self, simulation_id: str, expected_end: datetime) -> bool:
        with self._lock:
            if self._closed or self._finished_at(simulation_id) != expected_end:
                return False
            assert self._retention is not None
            self._retention.retire(simulation_id)
            return True

    def cleanup(self, *, force: bool = False) -> None:
        """Startup/submission sweep, otherwise at most once per configured interval."""
        with self._maintenance_lock:
            if self._closed or (not force and self._monotonic() < self._next_cleanup):
                return
            self._next_cleanup = (
                self._monotonic() + self._retention_policy.interval_seconds
            )
            assert self._retention is not None
            self._storage_usage = self._retention.sweep(
                self._clock(), self._finished_at, self._retire
            )

    def close(self) -> None:
        with self._maintenance_lock:
            self._close()

    def _close(self) -> None:
        with self._lock:
            if self._closed:
                return
            pending = list(self._queue)
            self._queue.clear()
            try:
                if self._active_id is not None:
                    self.cancel(self._active_id)
                for job_id in pending:
                    self.cancel(job_id)
            finally:
                self._closed = True
                try:
                    if self._retention is not None:
                        self._retention.close()
                finally:
                    self._lease.close()

    def read_result(self, simulation_id: str) -> bytes:
        """Read a complete immutable snapshot before retention can retire its job."""
        with self._lock:
            return self.result_path(simulation_id).read_bytes()

    def result_path(self, simulation_id: str) -> Path:
        """Legacy lookup only; use read_result for a concurrency-safe snapshot."""
        with self._lock:
            self._refresh()
            status = self._read_status(simulation_id)
            path = self._session_dir(simulation_id) / "result.json"
            if status.state is not JobState.SUCCEEDED or not path.is_file():
                raise RuntimeError("simulation result is not available")
            return path

    def cancel(self, simulation_id: str) -> JobStatus:
        with self._lock:
            if self._closed:
                raise RuntimeError("simulation job manager is closed")
            self._refresh()
            status = self._read_status(simulation_id)
            if status.state in {
                JobState.SUCCEEDED,
                JobState.FAILED,
                JobState.CANCELLED,
                JobState.INTERRUPTED,
            }:
                return status
            if simulation_id in self._queue:
                del self._queue[simulation_id]
                self._deadlines.pop(simulation_id, None)
            elif simulation_id != self._active_id:
                self._deadlines.pop(simulation_id, None)
            if simulation_id == self._active_id and self._active_process is not None:
                assert self._active_deadline is not None
                self._active_deadline.stop()
                self._clear_active()
            cancelled = status.model_copy(
                update={
                    "state": JobState.CANCELLED,
                    "updated_at": self._clock().isoformat(),
                    "stage": "cancelled",
                    "stage_label": "仿真已取消",
                    "error_code": None,
                    "error_message": None,
                }
            )
            write_job_status(self._session_dir(simulation_id), cancelled)
            self._refresh()
            return cancelled


__all__ = [
    "JobState",
    "JobStatus",
    "SimulationJobManager",
    "atomic_write_json",
    "progress_status",
    "utc_now",
    "worker_exit_failure",
    "write_job_status",
]

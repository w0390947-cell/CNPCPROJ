"""Project numerical progress without granting the worker publication authority."""

from .contracts import ProgressUpdate, SimulationStage
from .contracts_job import JobState, JobStatus


def progress_status(base: JobStatus, update: ProgressUpdate, *, updated_at: str) -> JobStatus:
    # The pure computation finishes before the worker/manager publish result.json.
    # Terminal status belongs exclusively to that publication boundary.
    if base.state not in {JobState.QUEUED, JobState.RUNNING}:
        return base
    saving = update.stage is SimulationStage.SUCCEEDED
    return base.model_copy(
        update={
            "state": JobState.RUNNING,
            "updated_at": updated_at,
            "stage": SimulationStage.SERIALIZING.value if saving else update.stage.value,
            "stage_label": "正在保存仿真结果" if saving else update.label,
            "stage_sequence": update.sequence,
            "total_stages": update.total_stages,
            "rolling": update.rolling if update.rolling is not None else base.rolling,
        }
    )

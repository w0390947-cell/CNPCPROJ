"""Publish ordered progress from simulation orchestration."""

from collections.abc import Callable

from ..cluster_execution.contracts import RollingProgress
from .contracts import ProgressUpdate, SimulationStage

ProgressCallback = Callable[[ProgressUpdate], None]


def emit_progress(
    callback: ProgressCallback | None,
    stage: SimulationStage,
    label: str,
    sequence: int,
    *,
    rolling: RollingProgress | None = None,
    total_stages: int = 5,
) -> None:
    if callback is not None:
        callback(
            ProgressUpdate(
                stage=stage,
                label=label,
                sequence=sequence,
                rolling=rolling,
                total_stages=total_stages,
            )
        )

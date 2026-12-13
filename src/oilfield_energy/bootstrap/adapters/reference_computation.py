"""Repeated same-input R1/ADMM quality benchmark, never a control trajectory."""

import json
import os
from dataclasses import asdict
from pathlib import Path
from time import perf_counter

from pydantic import BaseModel, ConfigDict, Field

from oilfield_energy.runtime.parallel import run_single_threaded
from oilfield_energy.runtime.process_usage import own_process_usage

from .baseline_inputs import recipe_case
from .baseline_planner_contracts import PackagedStudyRecipe
from .coordination_reference import ReferenceWorkspace, solve_coordination_reference
from .reference_configuration import reference_configuration


class ReferenceWork(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    job_id: int = Field(ge=0)
    seconds: float = Field(gt=0, le=3600)


class ReferenceSession:
    def __init__(self, recipe: PackagedStudyRecipe, warm: bool):
        self.recipe = recipe
        self.workspace = ReferenceWorkspace() if warm else None
        self.jobs = 0

    def execute(self, directory: Path, launch: str) -> None:
        job = ReferenceWork.model_validate_json((directory / "job.json").read_bytes())
        before = self.workspace.reuses if self.workspace else 0
        started = perf_counter()
        case = recipe_case(self.recipe)
        result = run_single_threaded(
            lambda: solve_coordination_reference(
                case,
                reference_configuration(self.recipe),
                seconds=job.seconds,
                compare_admm=True,
                workspace=self.workspace,
            )
        )
        pending = directory / "decision.pending"
        pending.write_text(result.model_dump_json(), encoding="utf-8")
        resources = asdict(own_process_usage())
        resources.update(
            process_id=os.getpid(),
            worker_launch=launch,
            numerical_threads=1,
            prior_jobs_in_process=self.jobs,
            elapsed_seconds=perf_counter() - started,
            reference_workspace_reused=self.workspace is not None
            and self.workspace.reuses > before,
            scope="same-input convex R1/ADMM quality pair; whole-pair deadline; not online per-method latency competition",
        )
        (directory / "resources.json").write_text(
            json.dumps(resources, indent=2), encoding="utf-8"
        )
        pending.replace(directory / "decision.json")
        self.jobs += 1

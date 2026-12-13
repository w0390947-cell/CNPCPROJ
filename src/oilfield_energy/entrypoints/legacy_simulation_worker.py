"""Backward-compatible entry for unmanaged simulation worker invocations."""

import argparse
from collections.abc import Callable
from pathlib import Path

from ..bootstrap.adapters.local_worker_session import run_local_session
from ..bootstrap.simulation_worker import run_simulation
from ..runtime.job_files import atomic_write_json
from ..runtime.worker_lifetime import watch_owner_pipe
from ..workflows.research_case.contracts_hour import HourStudyResult
from ..workflows.simulation.prepared_fleet import SimulationInput


def run_session(
    session_dir: Path,
    *,
    managed: bool = False,
    load_research_case: Callable[[dict[str, object]], SimulationInput] | None = None,
    load_prepared_case: Callable[[object], SimulationInput] | None = None,
    run_hour_case: Callable[[dict[str, object]], HourStudyResult] | None = None,
) -> None:
    if managed:
        watch_owner_pipe()
    run_local_session(
        session_dir,
        run_simulation,
        write_result=atomic_write_json,
        load_research_case=load_research_case,
        load_prepared_case=load_prepared_case,
        run_hour_case=run_hour_case,
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--session", type=Path, required=True)
    parser.add_argument("--managed", action="store_true")
    args = parser.parse_args()
    run_session(args.session.resolve(), managed=args.managed)


if __name__ == "__main__":
    main()

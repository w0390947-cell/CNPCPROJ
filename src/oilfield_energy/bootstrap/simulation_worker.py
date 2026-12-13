"""Compose the worker's frozen input loaders and numerical service."""

from pathlib import Path

from .adapters.local_worker_session import run_local_session
from .adapters.simulation import run_simulation as run_simulation


def run_session(session: Path) -> None:
    """The process entrypoint already owns and watches its exclusive pipe."""
    from .adapters.prepared_study_case import load_prepared_study
    from .adapters.research_hour import run_frozen_hour
    from .adapters.simulation_input import load_simulation_input

    run_local_session(
        session,
        run_simulation,
        load_prepared_case=load_prepared_study,
        load_research_case=load_simulation_input,
        run_hour_case=run_frozen_hour,
    )

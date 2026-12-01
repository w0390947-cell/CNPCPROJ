"""Compatibility composition for the existing authoritative session handler."""

from pathlib import Path

from oilfield_energy.job_worker import run_session as _run_legacy_session
from .adapters.simulation_input import load_simulation_input
from .adapters.research_hour import run_frozen_hour


def run_session(session: Path) -> None:
    """The process entrypoint already owns and watches its exclusive pipe."""
    _run_legacy_session(
        session,
        managed=False,
        load_research_case=load_simulation_input,
        run_hour_case=run_frozen_hour,
    )

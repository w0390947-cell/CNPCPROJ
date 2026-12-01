# pyright: strict
"""Compatibility exports for the original E1-E4 catalog; use api.experiment_catalog."""

from .contracts_catalog import PhaseOneScenario as PhaseOneScenario
from .catalog import experiment_catalog


def phase_one_catalog() -> tuple[PhaseOneScenario, ...]:
    # Keep the old 22-case catalog and its serialized shape, including E5 exclusion.
    return tuple(
        PhaseOneScenario.model_validate(spec.model_dump())
        for spec in experiment_catalog()
        if spec.experiment != "E5"
    )

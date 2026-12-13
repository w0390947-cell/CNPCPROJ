"""Supported imports and module launch for the legacy worker."""

from .entrypoints.legacy_simulation_worker import (
    atomic_write_json as atomic_write_json,
)
from .entrypoints.legacy_simulation_worker import (
    main as main,
)
from .entrypoints.legacy_simulation_worker import (
    run_session as run_session,
)
from .entrypoints.legacy_simulation_worker import (
    run_simulation as run_simulation,
)

if __name__ == "__main__":
    main()

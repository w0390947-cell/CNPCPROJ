"""Supported Web API imports and legacy module launch."""

from .bootstrap.web_application import (
    HealthResponse as HealthResponse,
)
from .bootstrap.web_application import (
    app as app,
)
from .bootstrap.web_application import (
    create_app as create_app,
)
from .bootstrap.web_application import (
    health as health,
)
from .bootstrap.web_application import (
    patent2_inputs as patent2_inputs,
)
from .bootstrap.web_application import (
    router as router,
)
from .bootstrap.web_application import (
    run_quick_simulation as run_quick_simulation,
)
from .bootstrap.web_application import (
    run_simulation as run_simulation,
)
from .bootstrap.web_application import (
    service_health as service_health,
)
from .bootstrap.web_application import (
    single_example_inputs as single_example_inputs,
)
from .entrypoints.simulation_http import (
    _jobs as _jobs,  # pyright: ignore[reportPrivateUsage] Preserve FastAPI dependency identity.
)
from .entrypoints.simulation_http import (
    _local_job as _local_job,  # pyright: ignore[reportPrivateUsage] Legacy Web alias.
)
from .entrypoints.simulation_http import (
    cancel_simulation as cancel_simulation,
)
from .entrypoints.simulation_http import (
    create_patent2_run as create_patent2_run,
)
from .entrypoints.simulation_http import (
    create_simulation as create_simulation,
)
from .entrypoints.simulation_http import (
    get_simulation as get_simulation,
)
from .entrypoints.simulation_http import (
    get_simulation_result as get_simulation_result,
)
from .entrypoints.simulation_http import (
    patent2_runs as patent2_runs,
)
from .entrypoints.simulation_http import (
    recent_single_results as recent_single_results,
)
from .entrypoints.simulation_http import (
    run_history as run_history,
)
from .entrypoints.simulation_http import (
    simulation_algorithm_trace as simulation_algorithm_trace,
)
from .entrypoints.simulation_http import (
    simulation_live as simulation_live,
)
from .entrypoints.simulation_http import (
    stream_simulation_status as stream_simulation_status,
)
from .entrypoints.web import main as main

if __name__ == "__main__":
    main()

"""Supported optimization CLI imports and legacy module launch."""

from .bootstrap.adapters.cli_studies import (
    run as run,
)
from .bootstrap.adapters.cli_studies import (
    run_cluster as run_cluster,
)
from .bootstrap.adapters.cli_studies import (
    run_field_audit as run_field_audit,
)
from .bootstrap.adapters.cli_studies import (
    run_hierarchy as run_hierarchy,
)
from .bootstrap.adapters.cli_studies import (
    run_network_scenario_suite as run_network_scenario_suite,
)
from .bootstrap.adapters.cluster_study import (
    ClusterBatchLimits as ClusterBatchLimits,
)
from .bootstrap.adapters.cluster_study import (
    run_cluster_batch as run_cluster_batch,
)
from .entrypoints.optimization import main as main

if __name__ == "__main__":
    main()

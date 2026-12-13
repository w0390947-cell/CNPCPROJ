"""Compatibility imports for the original fixed-injection study entry point."""

from .bootstrap.adapters.network_scenario_archive import (
    write_network_scenario_outputs as write_network_scenario_outputs,
)
from .modules.power_flow.api import evaluate_operating_point as evaluate_operating_point
from .modules.power_flow.api import (
    operating_point_input_reasons as _point_invalid_reasons,  # noqa: F401  # pyright: ignore[reportUnusedImport] Legacy scenario alias.
)
from .modules.power_flow.contracts import (
    BranchFlowResult as BranchFlowResult,
)
from .modules.power_flow.contracts import (
    BusFlowResult as BusFlowResult,
)
from .modules.power_flow.contracts import (
    NetworkOperatingPoint as NetworkOperatingPoint,
)
from .modules.power_flow.contracts import (
    NetworkSecurityLimits as NetworkSecurityLimits,
)
from .modules.power_flow.contracts import (
    PointFlowResult as PointFlowResult,
)
from .modules.power_flow.contracts import (
    PointInputValidation as PointInputValidation,
)
from .modules.power_flow.contracts import (
    ScenarioStatus as ScenarioStatus,
)
from .modules.power_flow.contracts import (
    SecurityViolation as SecurityViolation,
)
from .workflows.study_execution.api import (
    build_network_scenarios as build_network_scenarios,
)
from .workflows.study_execution.api import (
    evaluate_network_scenarios as evaluate_network_scenarios,
)
from .workflows.study_execution.contracts import (
    NetworkScenario as NetworkScenario,
)
from .workflows.study_execution.contracts import (
    NetworkScenarioBatch as NetworkScenarioBatch,
)
from .workflows.study_execution.contracts import (
    NetworkScenarioResult as NetworkScenarioResult,
)
from .workflows.study_execution.contracts import (
    ScenarioStageResult as ScenarioStageResult,
)

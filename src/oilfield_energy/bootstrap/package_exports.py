"""Statically registered, on-demand providers for the legacy package API."""

import sys
from types import ModuleType

EXPORT_PROVIDERS: dict[str, tuple[str, str]] = {
    "ProjectCase": ("modules.dispatch.contracts_numerical", "ProjectCase"),
    "OptimizationResult": ("modules.dispatch.contracts", "OptimizationResult"),
    "ACConsistencyResult": ("workflows.simulation.ac_recovery", "ACConsistencyResult"),
    "ActuationArbiter": ("modules.control.api", "ActuationArbiter"),
    "HardCapReleaseGuard": ("modules.control.api", "HardCapReleaseGuard"),
    "ShanchengSafetyCoordinator": (
        "bootstrap.adapters.shancheng_protection",
        "ShanchengSafetyCoordinator",
    ),
    "FieldCaseBuilder": ("bootstrap.adapters.field_case_builder", "FieldCaseBuilder"),
    "FieldCaseReadiness": ("workflows.field_dataset.contracts", "FieldCaseReadiness"),
    "FieldDataNotReadyError": ("workflows.field_dataset.contracts", "FieldDataNotReadyError"),
    "MeasurementDirection": ("modules.measurements.contracts", "MeasurementDirection"),
    "ActiveMarginReporting": ("modules.control.contracts_shancheng", "ActiveMarginReporting"),
    "ActiveRequest": ("modules.control.contracts_shancheng", "ActiveRequest"),
    "ArbitratedStationCap": ("modules.control.contracts", "ArbitratedStationCap"),
    "CapIntentAction": ("modules.control.contracts", "CapIntentAction"),
    "ChannelAction": ("modules.control.contracts_shancheng", "ChannelAction"),
    "ChannelActuationFeedback": ("modules.control.contracts_shancheng", "ChannelActuationFeedback"),
    "CommandDisposition": ("modules.control.contracts_shancheng", "CommandDisposition"),
    "CommandEnvelope": ("modules.control.contracts_shancheng", "CommandEnvelope"),
    "DeviceStatus": ("modules.control.contracts_shancheng", "DeviceStatus"),
    "LegacyCommandFactory": ("bootstrap.adapters.shancheng_protection", "LegacyCommandFactory"),
    "ControlSignalValidity": ("modules.control.contracts", "SignalValidity"),
    "ReactiveRequest": ("modules.control.contracts_shancheng", "ReactiveRequest"),
    "SignalValidity": ("modules.control.contracts_shancheng", "SignalValidity"),
    "PlanningSecurityTrajectory": ("modules.dispatch.contracts", "PlanningSecurityTrajectory"),
    "HardProtectionStatus": ("modules.control.contracts", "HardProtectionStatus"),
    "PccSafetyConstraint": ("modules.control.contracts", "PccSafetyConstraint"),
    "ResourceSchedule": ("modules.dispatch.contracts", "ResourceSchedule"),
    "ResourceType": ("modules.dispatch.contracts", "ResourceType"),
    "BranchServiceState": ("modules.grid.contracts", "BranchServiceState"),
    "NetworkBranchKind": ("modules.grid.contracts", "NetworkBranchKind"),
    "NetworkBus": ("modules.grid.contracts", "NetworkBus"),
    "NetworkContingency": ("modules.grid.contracts", "NetworkContingency"),
    "NetworkDataProvenance": ("modules.grid.contracts", "NetworkDataProvenance"),
    "NetworkModelError": ("modules.grid.contracts", "NetworkModelError"),
    "NetworkModelV2": ("modules.grid.contracts", "NetworkModelV2"),
    "NetworkOperatingPoint": ("modules.power_flow.contracts", "NetworkOperatingPoint"),
    "NetworkScenario": ("workflows.study_execution.contracts", "NetworkScenario"),
    "NetworkScenarioBatch": ("workflows.study_execution.contracts", "NetworkScenarioBatch"),
    "NetworkSecurityLimits": ("modules.power_flow.contracts", "NetworkSecurityLimits"),
    "ScenarioStatus": ("modules.power_flow.contracts", "ScenarioStatus"),
    "NetworkOperatingMode": ("modules.grid.contracts", "NetworkOperatingMode"),
    "NetworkPhaseModel": ("modules.grid.contracts", "NetworkPhaseModel"),
    "NetworkReadiness": ("modules.grid.contracts", "NetworkReadiness"),
    "NetworkSwitch": ("modules.grid.contracts", "NetworkSwitch"),
    "SeriesBranch": ("modules.grid.contracts", "SeriesBranch"),
    "ShuntCompensator": ("modules.grid.contracts", "ShuntCompensator"),
    "ShuntKind": ("modules.grid.contracts", "ShuntKind"),
    "ShuntOperatingPoint": ("modules.grid.contracts", "ShuntOperatingPoint"),
    "SwitchState": ("modules.grid.contracts", "SwitchState"),
    "TransformerTapChanger": ("modules.grid.contracts", "TransformerTapChanger"),
    "TransformerTapPosition": ("modules.grid.contracts", "TransformerTapPosition"),
    "ReactiveAllocation": ("modules.control.contracts", "ReactiveAllocation"),
    "ReactiveCapability": ("modules.resources.contracts", "ReactiveCapability"),
    "SafetyAllocationResult": ("modules.control.contracts", "SafetyAllocationResult"),
    "ShanchengCapabilityReport": (
        "modules.control.contracts_shancheng",
        "ShanchengCapabilityReport",
    ),
    "ShanchengControlAlarm": ("modules.control.contracts_shancheng", "ShanchengControlAlarm"),
    "ShanchengControlConfig": ("modules.control.contracts_shancheng", "ShanchengControlConfig"),
    "ShanchengControlDecision": ("modules.control.contracts_shancheng", "ShanchengControlDecision"),
    "ShanchengControlMode": ("modules.control.contracts_shancheng", "ShanchengControlMode"),
    "ShanchengController": ("modules.control.api_shancheng", "ShanchengController"),
    "ShanchengDispatchCommand": ("modules.control.contracts_shancheng", "ShanchengDispatchCommand"),
    "ShanchengSetpoints": ("modules.control.contracts_shancheng", "ShanchengSetpoints"),
    "ShanchengTelemetry": ("modules.control.contracts_shancheng", "ShanchengTelemetry"),
    "StorageInterlocks": ("modules.control.contracts_shancheng", "StorageInterlocks"),
    "StorageTelemetry": ("modules.control.contracts_shancheng", "StorageTelemetry"),
    "StationActuationFeedback": ("modules.control.contracts", "StationActuationFeedback"),
    "StationCapIntent": ("modules.control.contracts", "StationCapIntent"),
    "SvgTelemetry": ("modules.control.contracts_shancheng", "SvgTelemetry"),
    "WindSetpoint": ("modules.control.contracts_shancheng", "WindSetpoint"),
    "WindTurbineTelemetry": ("modules.control.contracts_shancheng", "WindTurbineTelemetry"),
    "build_synthetic_case": ("bootstrap.adapters.project_dataset", "build_synthetic_case"),
    "audit_line_load_workbook": (
        "modules.measurements.adapters.workbook_audit",
        "audit_line_load_workbook",
    ),
    "build_project_asset_registry": (
        "bootstrap.adapters.field_project_inventory",
        "build_project_asset_registry",
    ),
    "calculate_shancheng_capabilities": (
        "modules.control.api_shancheng",
        "calculate_shancheng_capabilities",
    ),
    "internal_storage_active_to_southbound": (
        "modules.control.contracts_shancheng",
        "internal_storage_active_to_southbound",
    ),
    "internal_svg_reactive_to_southbound": (
        "modules.control.contracts_shancheng",
        "internal_svg_reactive_to_southbound",
    ),
    "internal_wind_active_to_southbound": (
        "modules.control.contracts_shancheng",
        "internal_wind_active_to_southbound",
    ),
    "internal_wind_reactive_to_southbound": (
        "modules.control.contracts_shancheng",
        "internal_wind_reactive_to_southbound",
    ),
    "import_short_circuit_workbook": (
        "modules.measurements.adapters.workbook_audit",
        "import_short_circuit_workbook",
    ),
    "build_planning_security_trajectories": (
        "modules.dispatch.api_planning_security",
        "build_planning_security_trajectories",
    ),
    "build_planning_security_trajectory": (
        "modules.dispatch.api_planning_security",
        "build_planning_security_trajectory",
    ),
    "estimate_reverse_flow_probability": (
        "modules.dispatch.api",
        "estimate_reverse_flow_probability",
    ),
    "assess_n_minus_one": ("modules.grid.api", "assess_n_minus_one"),
    "assess_network_model": ("modules.grid.api", "assess_network_model"),
    "build_network_scenarios": ("workflows.study_execution.api", "build_network_scenarios"),
    "evaluate_network_scenarios": ("workflows.study_execution.api", "evaluate_network_scenarios"),
    "write_network_scenario_outputs": (
        "bootstrap.adapters.network_scenario_archive",
        "write_network_scenario_outputs",
    ),
    "local_shancheng_setpoints": ("modules.control.api_shancheng", "local_shancheng_setpoints"),
    "northbound_active_target_to_internal": (
        "modules.control.contracts_shancheng",
        "northbound_active_target_to_internal",
    ),
    "northbound_reactive_target_to_internal": (
        "modules.control.contracts_shancheng",
        "northbound_reactive_target_to_internal",
    ),
    "solve_case_ac_consistent": ("bootstrap.adapters.reference_scip", "solve_case_ac_consistent"),
    "solve_case_misocp": ("bootstrap.adapters.reference_scip", "solve_case_misocp"),
    "solve_case": ("bootstrap.adapters.reference_highs", "solve_case"),
    "write_field_data_audit": ("bootstrap.adapters.field_audit_report", "write_field_data_audit"),
    "validate_resource_schedules": ("modules.dispatch.contracts", "validate_resource_schedules"),
    "validate_legacy_network_alignment": ("modules.grid.api", "validate_legacy_network_alignment"),
    "allocate_bounded_reactive_power": ("modules.control.api", "allocate_bounded_reactive_power"),
    "calculate_reactive_capabilities": (
        "workflows.simulation.resource_reactive",
        "calculate_reactive_capabilities",
    ),
}

__all__ = list(EXPORT_PROVIDERS)  # pyright: ignore[reportUnsupportedDunderAll]


def _provider(module: str) -> ModuleType:
    match module:
        case "bootstrap.adapters.field_audit_report":
            from ..bootstrap.adapters import field_audit_report as provider

            return provider
        case "bootstrap.adapters.field_case_builder":
            from ..bootstrap.adapters import field_case_builder as provider

            return provider
        case "bootstrap.adapters.field_project_inventory":
            from ..bootstrap.adapters import field_project_inventory as provider

            return provider
        case "bootstrap.adapters.network_scenario_archive":
            from ..bootstrap.adapters import network_scenario_archive as provider

            return provider
        case "bootstrap.adapters.project_dataset":
            from ..bootstrap.adapters import project_dataset as provider

            return provider
        case "bootstrap.adapters.reference_highs":
            from ..bootstrap.adapters import reference_highs as provider

            return provider
        case "bootstrap.adapters.reference_scip":
            from ..bootstrap.adapters import reference_scip as provider

            return provider
        case "bootstrap.adapters.shancheng_protection":
            from ..bootstrap.adapters import shancheng_protection as provider

            return provider
        case "modules.control.api":
            from ..modules.control import api as provider

            return provider
        case "modules.control.api_shancheng":
            from ..modules.control import api_shancheng as provider

            return provider
        case "modules.control.contracts":
            from ..modules.control import contracts as provider

            return provider
        case "modules.control.contracts_shancheng":
            from ..modules.control import contracts_shancheng as provider

            return provider
        case "modules.dispatch.api":
            from ..modules.dispatch import api as provider

            return provider
        case "modules.dispatch.api_planning_security":
            from ..modules.dispatch import api_planning_security as provider

            return provider
        case "modules.dispatch.contracts":
            from ..modules.dispatch import contracts as provider

            return provider
        case "modules.dispatch.contracts_numerical":
            from ..modules.dispatch import contracts_numerical as provider

            return provider
        case "modules.grid.api":
            from ..modules.grid import api as provider

            return provider
        case "modules.grid.contracts":
            from ..modules.grid import contracts as provider

            return provider
        case "modules.measurements.adapters.workbook_audit":
            from ..modules.measurements.adapters import workbook_audit as provider

            return provider
        case "modules.measurements.contracts":
            from ..modules.measurements import contracts as provider

            return provider
        case "modules.power_flow.contracts":
            from ..modules.power_flow import contracts as provider

            return provider
        case "modules.resources.contracts":
            from ..modules.resources import contracts as provider

            return provider
        case "workflows.field_dataset.contracts":
            from ..workflows.field_dataset import contracts as provider

            return provider
        case "workflows.simulation.ac_recovery":
            from ..workflows.simulation import ac_recovery as provider

            return provider
        case "workflows.simulation.resource_reactive":
            from ..workflows.simulation import resource_reactive as provider

            return provider
        case "workflows.study_execution.api":
            from ..workflows.study_execution import api as provider

            return provider
        case "workflows.study_execution.contracts":
            from ..workflows.study_execution import contracts as provider

            return provider

        case _:
            raise RuntimeError(f"Unregistered package export provider: {module}")


def __getattr__(name: str) -> object:
    if name not in EXPORT_PROVIDERS:
        raise AttributeError(f"module 'oilfield_energy' has no attribute {name!r}")
    module, attribute = EXPORT_PROVIDERS[name]
    value: object = getattr(_provider(module), attribute)
    setattr(sys.modules["oilfield_energy"], name, value)
    return value


def __dir__() -> list[str]:
    return sorted(set(vars(sys.modules["oilfield_energy"])) | set(__all__))

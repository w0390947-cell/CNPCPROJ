"""Compatibility exports for the deterministic Shancheng controller."""

from .bootstrap.adapters.shancheng_protection import LegacyCommandFactory as LegacyCommandFactory
from .modules.control.api_shancheng import (
    ShanchengController as ShanchengController,
)
from .modules.control.api_shancheng import (
    calculate_shancheng_capabilities as calculate_shancheng_capabilities,
)
from .modules.control.api_shancheng import (
    local_shancheng_setpoints as local_shancheng_setpoints,
)
from .modules.control.contracts_shancheng import (
    ActiveMarginReporting as ActiveMarginReporting,
)
from .modules.control.contracts_shancheng import (
    ActiveRequest as ActiveRequest,
)
from .modules.control.contracts_shancheng import (
    ChannelAction as ChannelAction,
)
from .modules.control.contracts_shancheng import (
    ChannelActuationFeedback as ChannelActuationFeedback,
)
from .modules.control.contracts_shancheng import (
    CommandDisposition as CommandDisposition,
)
from .modules.control.contracts_shancheng import (
    CommandEnvelope as CommandEnvelope,
)
from .modules.control.contracts_shancheng import (
    DeviceStatus as DeviceStatus,
)
from .modules.control.contracts_shancheng import (
    ReactiveRequest as ReactiveRequest,
)
from .modules.control.contracts_shancheng import (
    ShanchengCapabilityReport as ShanchengCapabilityReport,
)
from .modules.control.contracts_shancheng import (
    ShanchengControlAlarm as ShanchengControlAlarm,
)
from .modules.control.contracts_shancheng import (
    ShanchengControlConfig as ShanchengControlConfig,
)
from .modules.control.contracts_shancheng import (
    ShanchengControlDecision as ShanchengControlDecision,
)
from .modules.control.contracts_shancheng import (
    ShanchengControlMode as ShanchengControlMode,
)
from .modules.control.contracts_shancheng import (
    ShanchengDispatchCommand as ShanchengDispatchCommand,
)
from .modules.control.contracts_shancheng import (
    ShanchengSetpoints as ShanchengSetpoints,
)
from .modules.control.contracts_shancheng import (
    ShanchengTelemetry as ShanchengTelemetry,
)
from .modules.control.contracts_shancheng import (
    SignalValidity as SignalValidity,
)
from .modules.control.contracts_shancheng import (
    StorageInterlocks as StorageInterlocks,
)
from .modules.control.contracts_shancheng import (
    StorageTelemetry as StorageTelemetry,
)
from .modules.control.contracts_shancheng import (
    SvgTelemetry as SvgTelemetry,
)
from .modules.control.contracts_shancheng import (
    WindSetpoint as WindSetpoint,
)
from .modules.control.contracts_shancheng import (
    WindTurbineTelemetry as WindTurbineTelemetry,
)
from .modules.control.contracts_shancheng import (
    internal_storage_active_to_southbound as internal_storage_active_to_southbound,
)
from .modules.control.contracts_shancheng import (
    internal_svg_reactive_to_southbound as internal_svg_reactive_to_southbound,
)
from .modules.control.contracts_shancheng import (
    internal_wind_active_to_southbound as internal_wind_active_to_southbound,
)
from .modules.control.contracts_shancheng import (
    internal_wind_reactive_to_southbound as internal_wind_reactive_to_southbound,
)
from .modules.control.contracts_shancheng import (
    northbound_active_target_to_internal as northbound_active_target_to_internal,
)
from .modules.control.contracts_shancheng import (
    northbound_reactive_target_to_internal as northbound_reactive_target_to_internal,
)

__all__ = [
    "ActiveMarginReporting", "ActiveRequest", "ChannelAction",
    "ChannelActuationFeedback", "CommandDisposition", "CommandEnvelope",
    "DeviceStatus", "LegacyCommandFactory", "ReactiveRequest", "SignalValidity",
    "ShanchengCapabilityReport", "ShanchengControlAlarm", "ShanchengControlConfig",
    "ShanchengControlDecision", "ShanchengControlMode", "ShanchengController",
    "ShanchengDispatchCommand", "ShanchengSetpoints", "ShanchengTelemetry",
    "StorageInterlocks", "StorageTelemetry", "SvgTelemetry", "WindSetpoint",
    "WindTurbineTelemetry", "calculate_shancheng_capabilities",
    "internal_storage_active_to_southbound", "internal_svg_reactive_to_southbound",
    "internal_wind_active_to_southbound", "internal_wind_reactive_to_southbound",
    "local_shancheng_setpoints", "northbound_active_target_to_internal",
    "northbound_reactive_target_to_internal",
]

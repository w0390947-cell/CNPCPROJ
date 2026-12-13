"""Apply the regional planning-security policy to one operating snapshot."""

from .contracts import PlanningSecurityConfig, SecurityThresholdInput, SecurityThresholds
from .domain_security import calculate_load_change_rate as calculate_load_change_rate
from .domain_security import calculate_pv_penetration as calculate_pv_penetration
from .domain_security import calculate_risk_index as calculate_risk_index
from .domain_security import normalized_risk_features, require_finite


def calculate_thresholds(
    control_input: SecurityThresholdInput,
    *,
    config: PlanningSecurityConfig | None = None,
) -> SecurityThresholds:
    """计算一个判断时刻的安全阈值、风险限值和恢复阈值。

    阈值功率均按``maximum_load_mw``缩放。若区域PCC最大受电能力不足以
    容纳计算得到的恢复阈值，函数拒绝该配置，而不是静默破坏三重阈值
    的严格顺序。
    """
    cfg = config or PlanningSecurityConfig()
    time_minutes = require_finite("time_minutes", control_input.time_minutes)
    require_finite("pcc_power_mw", control_input.pcc_power_mw)
    current_load = require_finite("current_net_load_mw", control_input.current_net_load_mw)
    previous_load = require_finite("previous_net_load_mw", control_input.previous_net_load_mw)
    maximum_load = require_finite("maximum_load_mw", control_input.maximum_load_mw)
    pv_capacity = require_finite("pv_capacity_mw", control_input.pv_capacity_mw)
    probability = require_finite("reverse_flow_probability", control_input.reverse_flow_probability)
    p_grid_max = require_finite("p_grid_max_mw", control_input.p_grid_max_mw)

    if time_minutes < 0.0:
        raise ValueError("time_minutes must be nonnegative")
    if maximum_load <= 0.0:
        raise ValueError("maximum_load_mw must be positive")
    if pv_capacity < 0.0:
        raise ValueError("pv_capacity_mw must be nonnegative")
    if p_grid_max <= 0.0:
        raise ValueError("p_grid_max_mw must be positive")

    denominator_floor = maximum_load * cfg.load_change_denominator_floor_ratio
    load_change_rate = calculate_load_change_rate(
        current_load,
        previous_load,
        denominator_floor_mw=denominator_floor,
    )
    pv_penetration = calculate_pv_penetration(pv_capacity, maximum_load)
    (
        normalized_penetration,
        normalized_change_rate,
        risk_index,
        was_clipped,
    ) = normalized_risk_features(
        pv_penetration,
        load_change_rate,
        probability,
        cfg,
    )

    safety_threshold = maximum_load * (
        cfg.base_safety_margin_ratio + cfg.maximum_safety_increment_ratio * risk_index
    )
    risk_buffer = maximum_load * (
        cfg.maximum_risk_buffer_ratio
        - (cfg.maximum_risk_buffer_ratio - cfg.minimum_risk_buffer_ratio) * risk_index
    )
    restore_buffer = maximum_load * (
        cfg.minimum_restore_buffer_ratio
        + (cfg.maximum_restore_buffer_ratio - cfg.minimum_restore_buffer_ratio) * risk_index
    )
    risk_limit = safety_threshold - risk_buffer
    restore_threshold = safety_threshold + restore_buffer

    if not 0.0 < risk_limit < safety_threshold < restore_threshold:
        raise ValueError(
            "planning-security configuration does not produce strictly ordered positive thresholds"
        )
    if restore_threshold > p_grid_max:
        raise ValueError(
            "restore threshold exceeds p_grid_max_mw; adjust planning-security ratios or area capacity"
        )

    return SecurityThresholds(
        load_change_rate=load_change_rate,
        pv_penetration=pv_penetration,
        normalized_load_change_rate=normalized_change_rate,
        normalized_pv_penetration=normalized_penetration,
        reverse_flow_probability=probability,
        risk_index=risk_index,
        safety_threshold_mw=safety_threshold,
        risk_limit_mw=risk_limit,
        restore_threshold_mw=restore_threshold,
        risk_buffer_mw=risk_buffer,
        restore_buffer_mw=restore_buffer,
        was_clipped=was_clipped,
    )

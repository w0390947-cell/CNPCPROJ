"""Forecast-only scenario estimation of reverse-flow risk at the PCC."""

from math import ceil

import numpy as np
from numpy.typing import ArrayLike, NDArray

from .contracts_security import PlanningSecurityConfig


def estimate_reverse_flow_probability(
    load_forecast_mw: ArrayLike,
    wind_forecast_mw: ArrayLike,
    pv_forecast_mw: ArrayLike,
    *,
    dt_minutes: float,
    config: PlanningSecurityConfig,
    random_seed: int,
) -> NDArray[np.float64]:
    """用负荷/光伏预测误差场景估计窗口内至少一次倒送的概率。

    风电暂按计划预测确定值处理；该边界与项目参考文档保持一致，后续取得
    风电预测误差统计后可扩充场景接口，而无需改变计划模型约束。
    """
    load = np.asarray(load_forecast_mw, dtype=float)
    wind = np.asarray(wind_forecast_mw, dtype=float)
    pv = np.asarray(pv_forecast_mw, dtype=float)
    if load.ndim != 1 or wind.shape != load.shape or pv.shape != load.shape:
        raise ValueError("load, wind and PV forecasts must be one-dimensional and aligned")
    if (
        not np.all(np.isfinite(load))
        or not np.all(np.isfinite(wind))
        or not np.all(np.isfinite(pv))
    ):
        raise ValueError("planning forecasts must be finite")
    if np.min(load) < 0.0 or np.min(wind) < 0.0 or np.min(pv) < 0.0:
        raise ValueError("planning forecasts must be nonnegative")
    if not np.isfinite(dt_minutes) or dt_minutes <= 0.0:
        raise ValueError("dt_minutes must be positive and finite")

    rng = np.random.default_rng(random_seed)
    scenarios = config.planning_scenario_count
    load_error = rng.normal(
        0.0,
        config.planning_load_forecast_std_ratio,
        size=(scenarios, load.size),
    )
    pv_error = rng.normal(
        0.0,
        config.planning_pv_forecast_std_ratio,
        size=(scenarios, pv.size),
    )
    scenario_load = np.maximum(0.0, load[None, :] * (1.0 + load_error))
    scenario_pv = np.maximum(0.0, pv[None, :] * (1.0 + pv_error))
    # 与ADMM无网络聚合模型相同，规划期先加入确定性的有功损耗容许量。
    scenario_pcc = scenario_load + 0.008 * load[None, :] - wind[None, :] - scenario_pv

    horizon_steps = max(1, int(ceil(config.risk_probability_horizon_minutes / dt_minutes)))
    probability = np.zeros(load.size, dtype=float)
    for t in range(load.size):
        stop = min(load.size, t + horizon_steps)
        probability[t] = float(np.mean(np.any(scenario_pcc[:, t:stop] < 0.0, axis=1)))
    return probability

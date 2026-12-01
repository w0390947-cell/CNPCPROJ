"""Causal ordering of synchronous cluster planning and continuous execution."""

from collections.abc import Callable
from contextlib import nullcontext

from oilfield_energy.kernel.observability import ExecutionObserver

from .contracts import ExecutionPolicy, RollingProgress, RollingUpdate


def run_feedback_loop(
    *,
    total_minutes: int,
    policy: ExecutionPolicy,
    prepare: Callable[[int, int, int], RollingUpdate],
    advance: Callable[[int, int], dict[str, float]],
    progress: Callable[[str], None],
    rolling_progress: Callable[[RollingProgress], None] | None = None,
    on_update: Callable[[RollingUpdate], None] | None = None,
    trace: ExecutionObserver | None = None,
) -> tuple[RollingUpdate, ...]:
    """Advance only an adopted candidate or a retained certified continuation."""
    updates: list[RollingUpdate] = []
    total_windows = (total_minutes + policy.update_minutes - 1) // policy.update_minutes
    for start in range(0, total_minutes, policy.update_minutes):
        end = min(total_minutes, start + policy.update_minutes)
        horizon_end = min(total_minutes, start + policy.horizon_minutes)
        progress(
            f"滚动协调 {start // 60:02d}:{start % 60:02d}：反馈电量、更新目标并校核设备计划"
        )
        observation = RollingProgress(
            current_window=len(updates) + 1,
            completed_windows=len(updates),
            total_windows=total_windows,
            start_minute=start,
            end_minute=end,
            total_minutes=total_minutes,
            phase="preparing",
        )
        if rolling_progress is not None:
            rolling_progress(observation)
        try:
            if trace is not None:
                trace.handoff(
                    "feedback" if start else "execution", "rolling",
                    "cycle_feedback" if start else "initial_state", minute=start,
                )
            with trace.span("rolling", minute=start) if trace is not None else nullcontext():
                update = prepare(start, end, horizon_end)
        except (ValueError, RuntimeError, FloatingPointError) as exc:
            update = RollingUpdate(
                start_minute=start,
                end_minute=end,
                horizon_end_minute=horizon_end,
                status="unknown",
                reason=f"滚动准备失败，未执行后续计划：{exc}",
            )
        if (update.start_minute, update.end_minute) != (start, end) or (
            update.horizon_end_minute != horizon_end
            and not (
                policy.reserve_delivery is not None
                and update.horizon_end_minute >= horizon_end
            )
        ):
            raise ValueError("rolling evidence does not match the requested window")
        if on_update is not None:
            on_update(update)
        if not update.adopted and not update.continuation_available:
            updates.append(update)
            if rolling_progress is not None:
                rolling_progress(observation.model_copy(update={"phase": "stopped"}))
            break
        if rolling_progress is not None:
            rolling_progress(observation.model_copy(update={"phase": "executing"}))
        try:
            if trace is not None:
                trace.handoff(
                    "rolling", "devices",
                    "target_policy" if update.adopted else "retained_policy", minute=start,
                )
            with trace.span("devices", minute=start) if trace is not None else nullcontext():
                energy = advance(start, end)
        except (ValueError, RuntimeError, FloatingPointError) as exc:
            updates.append(
                update.model_copy(
                    update={"status": "unknown", "reason": f"分钟执行中止：{exc}"}
                )
            )
            if on_update is not None:
                on_update(updates[-1])
            if rolling_progress is not None:
                rolling_progress(observation.model_copy(update={"phase": "stopped"}))
            break
        updates.append(update.model_copy(update={"actual_end_energy_mwh": energy}))
        if on_update is not None:
            on_update(updates[-1])
        if rolling_progress is not None:
            rolling_progress(
                observation.model_copy(
                    update={
                        "phase": "completed",
                        "completed_windows": len(updates),
                    }
                )
            )
    return tuple(updates)

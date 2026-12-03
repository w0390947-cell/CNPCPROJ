"""Use joint rolling proposals under the existing cluster commit authority."""

from collections.abc import Callable
from dataclasses import dataclass

from pydantic import ValidationError

from oilfield_energy.modules.dispatch.contracts import (
    AssessedIntervalPlanFailure, OptimizationQuality, UncertifiedIntervalPlan,
)
from oilfield_energy.modules.resources.contracts import DeviceState, TubeCommand
from oilfield_energy.modules.studies.contracts import ExternalCycle

from .contracts import RegionalExecution
from .contracts_safety import (
    ClusterForecast,
    ClusterSafetyDomain,
    ClusterSafetyEvidence,
    ClusterSafetyStep,
)
from .safety_network import bind_cluster_domain
from .safety_controller import ClusterSafetyController
from .safety_commands import terminal_energy_commands


@dataclass(frozen=True)
class FleetClusterWindow:
    start_minute: int
    regions: tuple[RegionalExecution, ...]
    failure: str = ""
    ac_assessed: bool = False
    failed_quality: OptimizationQuality | None = None


@dataclass(frozen=True)
class FleetClusterFeedback:
    windows: tuple[FleetClusterWindow, ...]
    safety: ClusterSafetyEvidence


def run_device_feedback(
    domain: ClusterSafetyDomain,
    *,
    update_minutes: int,
    propose: Callable[[int, tuple[DeviceState, ...]], tuple[RegionalExecution, ...]],
    observe: Callable[[int], tuple[ClusterForecast, ...]],
    external: Callable[[int], tuple[ExternalCycle, ...]] | None = None,
    on_window: Callable[[FleetClusterWindow], None] | None = None,
    on_step: Callable[[ClusterSafetyStep], None] | None = None,
    terminal_energy_bounds: dict[str, dict[str, tuple[float, float]]] | None = None,
    energy_checkpoints: dict[int, dict[str, dict[str, tuple[float, float]]]] | None = None,
    controller: ClusterSafetyController | None = None,
    scale_rejected_economic: bool = False,
) -> FleetClusterFeedback:
    """Propose from completed observations and commit each minute jointly."""
    if update_minutes < 1:
        raise ValueError("cluster update interval must be positive")
    if controller is None:
        try:
            controller = ClusterSafetyController(domain)
        except ValueError as error:
            return FleetClusterFeedback((), ClusterSafetyEvidence(domain=bind_cluster_domain(domain), failure=str(error)))
    elif controller.domain is not domain or controller.minute != 0:
        raise ValueError("prepared cluster controller must belong to this domain at minute zero")
    names = tuple(region.region for region in domain.regions)
    windows: list[FleetClusterWindow] = []
    target: tuple[TubeCommand, ...] = ()
    failure = ""
    total = len(domain.regions[0].forecasts)
    command_window_changed = False
    for minute in range(total):
        if minute % update_minutes == 0:
            command_window_changed = False
            target = ()
            try:
                regions = propose(minute, controller.states)
                if tuple(plan.region for plan in regions) != names or any(
                    plan.status != "passed" or plan.time_minutes[:1] != (minute,)
                    for plan in regions
                ):
                    raise ValueError(
                        "cluster candidate differs from the decision clock or members"
                    )
                target = tuple(
                    TubeCommand(
                        p_mw=tuple(
                            plan.resource_p_mw[r.resource_id][0]
                            for r in region.devices.resources
                        ),
                        q_mvar=tuple(
                            plan.resource_q_mvar[r.resource_id][0]
                            for r in region.devices.resources
                        ),
                    )
                    for region, plan in zip(domain.regions, regions, strict=True)
                )
                window = FleetClusterWindow(minute, regions)
            except ValidationError:
                raise
            except UncertifiedIntervalPlan as error:
                window = FleetClusterWindow(
                    minute, (), str(error), ac_assessed=error.ac_assessed,
                    failed_quality=error.quality if isinstance(error, AssessedIntervalPlanFailure) else None,
                )
            except (ValueError, FloatingPointError, RuntimeError, TimeoutError) as error:
                window = FleetClusterWindow(minute, (), str(error))
            windows.append(window)
            if on_window is not None:
                on_window(window)
        reason = windows[-1].failure
        command = None
        bounds = (energy_checkpoints or {}).get(minute + 1)
        if minute + 1 == total and terminal_energy_bounds:
            bounds = {**terminal_energy_bounds, **(bounds or {})}
        if target:
            try:
                command = controller.commands_for_endpoints(target)
                offset = minute - windows[-1].start_minute
                command = tuple(
                    plan.nominal_commands[offset] if plan.nominal_commands and not command_window_changed else projected
                    for plan, projected in zip(windows[-1].regions, command, strict=True)
                )
                if bounds:
                    adjusted = terminal_energy_commands(domain, minute, controller.states, command, bounds)
                    if adjusted != command:
                        reason = "根据实际电量与设备响应修正期末储能指令。"
                        command = adjusted
            except ValidationError:
                raise
            except ValueError as error:
                reason = str(error)
        try:
            step = controller.advance(
                observe(minute),
                command,
                reason,
                external=external(minute) if external is not None else None,
                command_energy_bounds=bounds,
                scale_rejected_economic=scale_rejected_economic,
            )
            command_window_changed = command_window_changed or step.source == "scheduled_command"
        except ValidationError:
            raise
        except ValueError as error:
            failure = str(error)
            break
        finally:
            if on_step is not None and len(controller.steps) == minute + 1:
                on_step(controller.steps[-1])
        if controller.failure:
            failure = controller.failure
            break
    evidence = controller.evidence()
    if failure:
        evidence = evidence.model_copy(update={"failure": failure})
    return FleetClusterFeedback(tuple(windows), evidence)

"""Select the numerical horizon on the planning grid and identify its source."""

from collections.abc import Callable
from dataclasses import dataclass

from oilfield_energy.modules.resources.contracts import DeviceState

from .contracts_unified import RollingPlanningWindow, SingleEconomicProposal


@dataclass(frozen=True)
class RollingPlanner:
    configured_minutes: int
    solve: Callable[[int, DeviceState, int], SingleEconomicProposal]
    latest_storage_deadline: int = 0
    reusable_reference: SingleEconomicProposal | None = None

    def window(self, start: int, state: DeviceState, total: int, period: int) -> RollingPlanningWindow:
        deadline = self.latest_storage_deadline if self.latest_storage_deadline > start else None
        end = RollingPlanningWindow.coverage_end(start, self.configured_minutes, total, period, deadline)
        reuse = (start == 0 and end == total and self.reusable_reference is not None
                and self.reusable_reference.initial == state)
        return RollingPlanningWindow(
            start_minute=start, end_minute=end, configured_minutes=self.configured_minutes,
            storage_deadline_minute=deadline, source="reference" if reuse else "rolling", status="planning",
        )

    def obtain(self, window: RollingPlanningWindow, state: DeviceState) -> SingleEconomicProposal:
        if window.source == "reference":
            assert self.reusable_reference is not None
            return self.reusable_reference
        return self.solve(window.start_minute, state, window.end_minute)

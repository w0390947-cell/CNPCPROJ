"""Regional PV decisions based on past measurements; one decision per minute."""

from collections import deque

from oilfield_energy.modules.dispatch.api import calculate_thresholds
from oilfield_energy.modules.dispatch.contracts import SecurityThresholdInput

from .contracts_local_pv import LocalOperatingRules, LocalPvDecision


class LocalPvController:
    def __init__(
        self,
        rules: LocalOperatingRules,
        rated: float,
        peak_load: float,
        import_limit: float,
    ):
        self.rules = rules
        self.rated = rated
        self.peak_load = peak_load
        self.import_limit = import_limit
        self.cap = rated
        self.imports: deque[float] = deque(maxlen=15)
        self.risk_samples: deque[bool] = deque(maxlen=5)
        self.last_change = -rules.recovery_wait_minutes
        self.restore_increment = 0.0
        self.release_target = 0.0
        self.last_release_output = None

    def decide(self, minute: int, received: float, available: float) -> LocalPvDecision:
        previous = self.imports[0] if len(self.imports) == 15 else received
        self.imports.append(received)
        thresholds = calculate_thresholds(
            SecurityThresholdInput(
                minute,
                received,
                received,
                previous,
                self.peak_load,
                self.rated,
                sum(p < 0 for p in self.imports) / len(self.imports),
                self.import_limit,
            )
        )
        risk = received < thresholds.risk_limit_mw
        output = min(self.cap, available)
        if received <= thresholds.safety_threshold_mw:
            self.last_change = minute
        self.risk_samples.append(risk)
        action = "follow" if self.cap == self.rated else "hold"
        emergency = (
            abs(thresholds.load_change_rate) >= self.rules.emergency_change_fraction
        )
        if risk and available > 0:
            action = "debounce"
            if emergency or sum(self.risk_samples) >= 3:
                self.cap = max(
                    0.0, output - (thresholds.safety_threshold_mw - received)
                )
                self.release_target = max(self.release_target, available)
                self.restore_increment = (
                    self.release_target - self.cap
                ) * self.rules.recovery_step_fraction
                self.last_release_output = None
                self.last_change = minute
                self.risk_samples.clear()
                action = "emergency" if emergency else "curtail"
        elif (
            self.cap < self.rated
            and received > thresholds.restore_threshold_mw
            and minute - self.last_change >= self.rules.recovery_wait_minutes
            and (
                self.last_release_output is None
                or output >= self.last_release_output - 1e-8
            )
            and available > self.cap
        ):
            # Hold the previous cap through weather dips and verify delivery of
            # the last increment before releasing the next one.
            increase = min(
                self.restore_increment, received - thresholds.safety_threshold_mw
            )
            self.cap += min(increase, available - self.cap)
            self.last_release_output = self.cap
            if self.cap >= max(self.release_target, available) - 1e-9:
                self.cap = self.rated
                self.release_target = 0.0
                self.last_release_output = None
            self.last_change = minute
            action = "restore"
        return LocalPvDecision(
            before_import_mw=received,
            risk_mw=thresholds.risk_limit_mw,
            safety_mw=thresholds.safety_threshold_mw,
            restore_mw=thresholds.restore_threshold_mw,
            cap_mw=self.cap,
            action=action,
        )

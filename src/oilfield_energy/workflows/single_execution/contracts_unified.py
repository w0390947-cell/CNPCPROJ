"""One execution chain and its separately reported safety/tracking evidence."""

from typing import Literal

from pydantic import Field, model_validator

from oilfield_energy.modules.control.contracts import (
    BalancePolicy,
)
from oilfield_energy.modules.dispatch.api import purchased_energy_choice
from oilfield_energy.modules.dispatch.contracts import (
    CostRates,
    PQPlanningWitness,
    SingleEconomicObjective,
    StorageEnergyCheckpoint,
)
from oilfield_energy.modules.power_flow.contracts import PowerInterval, RadialEnvelope
from oilfield_energy.modules.resources.contracts import (
    DeviceBox,
    DeviceModel,
    DeviceState,
    MultiDeviceBox,
    MultiDeviceModel,
    TubeCommand,
)
from oilfield_energy.modules.studies.contracts import (
    DeviceCommandEvent,
    DeviceCommandReceipt,
    ExecutionTrace,
)
from oilfield_energy.workflows.cluster_execution.contracts import RegionalExecution

from .contracts_domain import BoundedBusLoad, FirmGeneration, SingleValue
from .contracts_preparation import PreparedUnifiedCycle
from .contracts_renewable_forecast import RenewablePacketAdmission, RenewableRevisionDecision
from .contracts_tasks import HardTaskAssessment, TaskContinuation, TerminalEnergyTask


class SingleResearchPolicy(SingleValue, frozen=True):
    version: Literal["single-research-v3"] = "single-research-v3"
    source: str = "Configurable research bounds for the seeded synthetic study; not field-validated limits"
    load_relative_error: float = Field(default=0.025, ge=0, lt=1)
    wind_nameplate_error: float = Field(default=0.05, ge=0, lt=1)
    pv_nameplate_error: float = Field(default=0.15, ge=0, lt=1)
    settling_resolution: float = Field(default=0.0001, gt=0, le=0.001)
    backup_maximum_steps: int = Field(default=90, ge=10, le=240)
    planning_pf_tangent_fraction: float = Field(default=0.6, gt=0, le=1)
    forecast_interpolation: Literal["linear", "hold"] = "linear"
    # Older bounded-change certificates used the next baseline for end-of-minute tracking.
    track_outgoing_load_envelope: bool = Field(default=False, exclude_if=lambda value: not value)
    project_standby_exchange: bool = Field(default=False, exclude_if=lambda value: not value)
    preserve_idle_inventory: bool = Field(default=False, exclude_if=lambda value: not value)
    # Zero preserves the whole-box proof and certificate digests of older studies.
    finite_backup_ac_bisections: int = Field(default=0, ge=0, le=5, exclude_if=lambda value: value == 0)
    check_finite_load_switch: bool = Field(default=False, exclude_if=lambda value: not value)
    separate_held_renewable_availability: bool = Field(default=False, exclude_if=lambda value: not value)
    pace_finite_energy_return: bool = Field(default=False, exclude_if=lambda value: not value)
    finite_energy_return_schedule: Literal["minute_energy", "held_power"] = Field(
        default="minute_energy", exclude_if=lambda value: value == "minute_energy",
    )
    storage_tracking_reserve_mwh: float = Field(default=0.002, ge=0)
    energy_reference_cost_cny_per_mwh: float = Field(default=50, ge=0)
    certified_economic_candidates: int = Field(default=3, ge=1, le=8)
    allocation_search_budget: int = Field(default=6, ge=1, le=32)
    renewable_command_reserve_mw: float = Field(default=0.02, ge=0)
    reactive_regulator_reference_fraction: float = Field(default=0.7, gt=0, lt=1)
    terminal_persistence: Literal["last_forecast_envelope"] = "last_forecast_envelope"
    within_step_disturbance: Literal["zero_order_hold", "bounded_load_change"] = (
        "zero_order_hold"
    )
    # Missing in archived domains, whose replay stops at the first failed premise.
    recertify_forecast_excursions: bool = Field(default=False, exclude_if=lambda value: not value)
    retain_certified_external_successor: bool = Field(
        default=False, exclude_if=lambda value: not value,
    )

    @model_validator(mode="after")
    def switch_premises(self) -> "SingleResearchPolicy":
        if self.check_finite_load_switch and not (
            self.forecast_interpolation == "hold"
            and self.track_outgoing_load_envelope
            and self.within_step_disturbance == "bounded_load_change"
        ):
            raise ValueError("a split finite load switch requires a declared held load profile")
        if self.separate_held_renewable_availability and self.forecast_interpolation != "hold":
            raise ValueError("separate renewable availability requires a declared held profile")
        return self


class SingleForecastEnvelope(SingleValue, frozen=True):
    loads: tuple[BoundedBusLoad, ...]
    generation: tuple[FirmGeneration, ...]


class StoragePlanScope(SingleValue, frozen=True):
    last_deadline_minute: int = Field(gt=0)
    external_pcc_target: tuple[float, float] | None = None


class OpeningRenewableAvailability(SingleValue, frozen=True):
    """Affine lower availability over the first minute of a held native forecast."""

    start_mw: float = Field(ge=0)
    end_mw: float = Field(ge=0)

    @model_validator(mode="after")
    def descending(self) -> "OpeningRenewableAvailability":
        if self.end_mw > self.start_mw:
            raise ValueError("opening availability may only decrease")
        return self


class FiniteBackupPurchaseComparison(SingleValue, frozen=True):
    """Full-horizon envelopes on the same gross PCC purchase basis."""

    reference_mwh: PowerInterval
    selected_mwh: PowerInterval

    @model_validator(mode="after")
    def strict_purchase_improvement(self) -> "FiniteBackupPurchaseComparison":
        if self.selected_mwh.low < 0 or self.selected_mwh.high >= self.reference_mwh.low:
            raise ValueError(
                "selected finite backup must bound a strict reduction in gross PCC purchase"
            )
        return self


class FiniteBackup(SingleValue, frozen=True):
    """Candidate commands indexed by absolute simulation minute, including the last cycle."""

    source: Literal["dispatch_reference", "linear_ac_dispatch"] = Field(
        default="dispatch_reference", exclude_if=lambda value: value == "dispatch_reference",
    )
    anticipates_load_drops: bool = Field(default=False, exclude_if=lambda value: not value)
    purchase_comparison: FiniteBackupPurchaseComparison | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )

    commands: tuple[TubeCommand, ...] = Field(min_length=1)
    checkpoints: tuple[StorageEnergyCheckpoint, ...] = ()
    required_receiving_branches: tuple[int, ...] = Field(default=(), exclude_if=lambda value: not value)
    receiving_planning_margin_mw: float | None = Field(default=None, gt=0, exclude_if=lambda value: value is None)

    def check_energy(self, minute: int, box: DeviceBox) -> None:
        for point in self.checkpoints:
            if point.minute != minute:
                continue
            if not isinstance(box, MultiDeviceBox) or point.storage_id not in box.storage_energy_mwh:
                raise ValueError("finite backup checkpoint lacks a matching storage state")
            energy = box.storage_energy_mwh[point.storage_id]
            if energy.low < point.low_mwh or energy.high > point.high_mwh:
                raise ValueError(f"第 {minute} 分钟末 {point.storage_id} 电量不能保证在目标区间内")


class UnifiedDomain(SingleValue, frozen=True):
    version: Literal["unified-single-v7", "unified-single-v8", "unified-single-v9"] = (
        "unified-single-v8"
    )
    research: SingleResearchPolicy
    bound_source: str | None = Field(default=None, exclude=True, min_length=1)
    network: RadialEnvelope
    devices: DeviceModel
    forecasts: tuple[SingleForecastEnvelope, ...]
    # Endpoint minus start load, on each forecast minute and bus.
    load_changes: tuple[tuple[BoundedBusLoad, ...], ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    terminal_command: TubeCommand
    # Applies even when the rolling controller uses an invariant standby.
    receiving_branches: tuple[int, ...] = Field(default=(), exclude_if=lambda value: not value)
    finite_backup: FiniteBackup | None = Field(default=None, exclude_if=lambda value: value is None)
    # Frozen reference through the last protected deadline. Absent in historical runs.
    command_energy_schedule: FiniteBackup | None = Field(default=None, exclude_if=lambda value: value is None)

    p_band_mw: float = Field(gt=0)
    q_band_mvar: float = Field(gt=0)
    response_steps: int = Field(ge=1)
    context_id: str
    energy_task: TerminalEnergyTask | None = None
    additional_energy_tasks: tuple[TerminalEnergyTask, ...] = Field(default=(), exclude_if=lambda v: not v)

    economic_prices_cny_per_mwh: tuple[float, ...] = ()
    economic_rates: CostRates | None = None
    economic_objective: SingleEconomicObjective = Field(default="cost", exclude_if=lambda v: v == "cost")
    finite_purchase_dispatch: bool = Field(default=False, exclude_if=lambda value: not value)
    device_command_events: tuple[DeviceCommandEvent, ...] = Field(default=(), exclude_if=lambda value: not value)

    replan_on_command_release: bool = Field(default=False, exclude_if=lambda value: not value)

    storage_plan_scope: StoragePlanScope | None = Field(default=None, exclude_if=lambda value: value is None)
    record_pcc_commitments: bool = Field(default=False, exclude_if=lambda value: not value)
    opening_renewable_availability: dict[str, OpeningRenewableAvailability] = Field(
        default_factory=dict, exclude_if=lambda value: not value,
    )

    @property
    def execution_receiving_branches(self) -> tuple[int, ...]:
        finite = self.finite_backup.required_receiving_branches if self.finite_backup else ()
        return tuple(dict.fromkeys((*self.receiving_branches, *finite)))

    @property
    def protected_energy_schedule(self) -> FiniteBackup | None:
        return self.command_energy_schedule or self.finite_backup

    @property
    def records_tracking_commitments(self) -> bool:
        return (
            self.record_pcc_commitments
            or self.finite_purchase_dispatch
            or self.replan_on_command_release
            or self.storage_plan_scope is not None
        )

    def uses_storage_plan(self, start: int) -> bool:
        return self.storage_plan_scope is not None and start < self.storage_plan_scope.last_deadline_minute

    def planning_starts(self, total: int, interval: int) -> list[int]:
        if self.finite_purchase_dispatch:
            return []
        starts = set(range(0, total, interval))
        if self.replan_on_command_release:
            # Same-device intervals cannot overlap. A contiguous successor keeps ownership.
            takeovers = {(e.device_id, e.start_minute) for e in self.device_command_events}
            starts.update(e.end_minute for e in self.device_command_events
                          if e.end_minute < total and (e.device_id, e.end_minute) not in takeovers)
        return sorted(starts)

    def automatic_window(self, start: int, total: int, interval: int) -> tuple[int, bool]:
        grid_end = min((start // interval + 1) * interval, total)
        end = automatic_target_end(self.device_command_events, start, grid_end)
        interrupted = start % interval != 0 or end < grid_end
        short = self.replan_on_command_release and interrupted and 0 < end - start < self.response_steps
        return end, short

    @property
    def energy_tasks(self) -> tuple[TerminalEnergyTask, ...]:
        return (self.energy_task, *self.additional_energy_tasks) if self.energy_task else ()

    @model_validator(mode="after")
    def coverage(self) -> "UnifiedDomain":
        versions = {
            "unified-single-v7": "unified-device-v1",
            "unified-single-v8": "cluster-device-v1",
            "unified-single-v9": "unified-multi-device-v1",
        }
        if not self.forecasts or self.devices.version != versions[self.version]:
            raise ValueError(
                "unified execution requires its explicit physical model and forecast bounds"
            )
        if len(set(self.receiving_branches)) != len(self.receiving_branches) or any(
            not 0 <= index < len(self.network.branches) for index in self.receiving_branches
        ):
            raise ValueError("receiving scope must name distinct in-service branches")
        if self.finite_purchase_dispatch and (
            self.economic_objective != "purchased_energy" or self.finite_backup is None
            or not isinstance(self.devices, MultiDeviceModel) or self.devices.step_minutes != 1
            or self.research.forecast_interpolation != "hold"
            or self.device_command_events
            or self.storage_plan_scope is not None and self.storage_plan_scope.external_pcc_target is not None
        ):
            raise ValueError("finite purchase dispatch requires a complete plan without an external PCC obligation")
        if self.opening_renewable_availability:
            renewable = {r.resource_id: r for r in self.devices.resources if r.kind in ("wind", "pv")}
            if (
                self.version != "unified-single-v9" or self.devices.step_minutes != 1
                or self.research.forecast_interpolation != "hold"
                or any(
                    key not in renewable
                    or bound.start_mw > renewable[key].p.high or bound.end_mw < renewable[key].p.low
                    for key, bound in self.opening_renewable_availability.items()
                )
            ):
                raise ValueError("opening availability does not match the held renewable forecast")
        protected = self.command_energy_schedule
        deadline = max((p.minute for p in protected.checkpoints), default=0) if protected else 0
        for schedule, end in ((self.finite_backup, len(self.forecasts)), (protected, deadline)):
            if schedule is None:
                continue
            pcs = {r.resource_id for r in self.devices.resources if r.kind == "storage"}
            if (end > len(self.forecasts) or len(schedule.commands) != end
                    or any(len(c.p_mw) != len(self.devices.resources) or len(c.q_mvar) != len(self.devices.resources)
                           for c in schedule.commands)
                    or any(p.storage_id not in pcs or not 1 <= p.minute <= end or p.low_mwh > p.high_mwh
                           for p in schedule.checkpoints)):
                raise ValueError("energy schedule must match its deadlines and installed equipment")
            branches = schedule.required_receiving_branches
            if len(set(branches)) != len(branches) or any(
                not 0 <= branch < len(self.network.branches) for branch in branches
            ):
                raise ValueError("finite receiving requirement must name distinct in-service branches")
            if schedule.receiving_planning_margin_mw is not None and not branches:
                raise ValueError("a receiving planning reserve requires a receiving scope")
        if self.additional_energy_tasks and (self.energy_task is None or not isinstance(self.devices, MultiDeviceModel)):
            raise ValueError("additional terminal tasks require independent storage devices")
        if self.energy_tasks and isinstance(self.devices, MultiDeviceModel):
            ids = [task.resource_id for task in self.energy_tasks]
            if (len(set(ids)) != len(ids) or not set(ids) <= {s.resource_id for s in self.devices.storages}
                    or len({t.deadline_step for t in self.energy_tasks}) != 1):
                raise ValueError("terminal tasks require distinct installed PCS and a common study deadline")
        buses = set(self.network.buses)
        if any(r.bus not in buses for r in self.devices.resources):
            raise ValueError("device bus is outside the execution network")
        if len(self.terminal_command.p_mw) != len(self.devices.resources) or len(
            self.terminal_command.q_mvar
        ) != len(self.devices.resources):
            raise ValueError("terminal command resource axis differs")
        if self.economic_rates is not None and len(
            self.economic_prices_cny_per_mwh
        ) != len(self.forecasts):
            raise ValueError("economic prices must cover the exact forecast clock")
        if self.load_changes and (
            self.research.within_step_disturbance != "bounded_load_change"
            or len(self.load_changes) != len(self.forecasts)
            or any(
                tuple(b.bus for b in row) != self.network.buses
                for row in self.load_changes
            )
        ):
            raise ValueError(
                "minute load changes must match the forecast clock and bus axis"
            )
        renewable = {
            r.resource_id for r in self.devices.resources if r.kind in ("wind", "pv")
        }
        for forecast in self.forecasts:
            if (
                len(forecast.loads) != len(buses)
                or {b.bus for b in forecast.loads} != buses
            ):
                raise ValueError("forecast load identities differ")
            if (
                len(forecast.generation) != len(renewable)
                or {r.resource_id for r in forecast.generation} != renewable
            ):
                raise ValueError("forecast generation identities differ")
        return self


class AllocationTrial(SingleValue, frozen=True):
    construction: int = Field(ge=0)
    status: Literal["certified", "construction_unproven"]
    reason: str = ""
    intervention: float | None = Field(default=None, ge=0)
    economic_cost_cny: float | None = None
    forecast_purchased_mwh: float | None = Field(default=None, ge=0, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def evidence(self) -> "AllocationTrial":
        if self.status == "certified":
            if self.intervention is None or self.reason:
                raise ValueError("certified allocation requires a score and no failure")
        elif (
            not self.reason
            or self.intervention is not None
            or self.economic_cost_cny is not None
            or self.forecast_purchased_mwh is not None
        ):
            raise ValueError(
                "unproven allocation requires its failure, not a fabricated score"
            )
        return self


class TargetTrackingCertificate(SingleValue, frozen=True):
    scope: Literal["finite_forecast_box_feedback"] = "finite_forecast_box_feedback"
    target_p_mw: float
    target_q_mvar: float
    # A retained absolute deadline can precede a newly admitted forecast origin.
    deadline_step: int
    guaranteed_until_step: int = Field(gt=0)
    nominal: TubeCommand
    construction: int = Field(default=0, ge=0)
    standby_goal: TubeCommand | None = Field(default=None, exclude_if=lambda v: v is None)
    allocation_trials: tuple[AllocationTrial, ...] = ()
    policies: tuple[BalancePolicy, ...]
    tubes: tuple[DeviceBox, ...]
    pcc_p_mw: tuple[PowerInterval | None, ...]
    pcc_q_mvar: tuple[PowerInterval | None, ...]

    @model_validator(mode="after")
    def dimensions(self) -> "TargetTrackingCertificate":
        n = len(self.policies)
        if (
            not n
            or len(self.tubes) != n + 1
            or len(self.pcc_p_mw) != n
            or len(self.pcc_q_mvar) != n
        ):
            raise ValueError("tracking certificate axes differ")
        if self.allocation_trials:
            certified = [x for x in self.allocation_trials if x.status == "certified"]
            energy_scores = [(x.forecast_purchased_mwh, x.economic_cost_cny or 0.0, x.construction)
                             for x in certified if x.forecast_purchased_mwh is not None]
            expected = purchased_energy_choice(energy_scores) if energy_scores else min(
                certified,
                key=lambda x: (
                    x.intervention if x.intervention is not None else float("inf"),
                    x.economic_cost_cny or 0.0,
                    x.construction,
                ),
                default=None,
            )
            expected_index = expected.construction if isinstance(expected, AllocationTrial) else expected
            if (
                tuple(x.construction for x in self.allocation_trials)
                != tuple(range(len(self.allocation_trials)))
                or not certified
                or self.construction != expected_index
            ):
                raise ValueError(
                    "allocation selection differs from certified intervention/cost evidence"
                )
        return self


class UnifiedPlanCertificate(SingleValue, frozen=True):
    start_step: int = Field(ge=0)
    initial: DeviceBox
    commands: tuple[TubeCommand, ...]
    terminal: DeviceBox
    network_proof_digest: str
    tracking: TargetTrackingCertificate | None = None
    task_continuation: TaskContinuation | None = None
    task_reason: str = ""

    @model_validator(mode="after")
    def feedback_prefix(self) -> "UnifiedPlanCertificate":
        if self.task_continuation is not None and self.task_reason:
            raise ValueError("a certified task cannot carry a certification failure")
        t = self.tracking
        if t is not None and (
            t.tubes[0] != self.initial
            or t.guaranteed_until_step != self.start_step + len(t.policies)
            or tuple(p.base for p in t.policies) != self.commands[: len(t.policies)]
        ):
            raise ValueError("tracking policy differs from the certified prefix")
        return self


class TargetAdmission(SingleValue, frozen=True):
    start_step: int = Field(ge=0)
    end_step: int = Field(gt=0)
    origin: Literal["economic", "external", "retained"]
    requested_p_mw: float
    requested_q_mvar: float
    nominal: TubeCommand
    attempted_targets: tuple[tuple[float, float], ...] = ()
    plan: UnifiedPlanCertificate | None = None
    reason: str = ""
    candidate_economic_costs_cny: tuple[float | None, ...] = ()
    candidate_purchased_mwh: tuple[float | None, ...] = Field(default=(), exclude_if=lambda v: not v)
    candidate_outcomes: tuple[Literal["certified", "construction_unproven"], ...] = ()
    candidate_reasons: tuple[str, ...] = ()
    selected_candidate: int | None = Field(default=None, ge=0)
    economic_scope: Literal["firm_forecast_midpoint_feedback_prefix"] = (
        "firm_forecast_midpoint_feedback_prefix"
    )
    selection_rule: Literal["original_target_then_intervention_then_cost", "purchased_energy_then_cost"] = (
        "original_target_then_intervention_then_cost"
    )

    @property
    def accepted(self) -> bool:
        return self.plan is not None

    @model_validator(mode="after")
    def decision(self) -> "TargetAdmission":
        if self.selected_candidate is not None and self.selected_candidate >= len(
            self.attempted_targets
        ):
            raise ValueError("selected target candidate is missing")
        if len(self.candidate_outcomes) != len(self.attempted_targets) or len(
            self.candidate_reasons
        ) != len(self.attempted_targets):
            raise ValueError("each target search requires its outcome and diagnostic")
        if any(
            (outcome == "certified") == bool(reason)
            for outcome, reason in zip(
                self.candidate_outcomes, self.candidate_reasons, strict=True
            )
        ):
            raise ValueError("target outcome differs from its certification diagnostic")
        if (
            self.candidate_outcomes
            and self.candidate_outcomes[0] == "certified"
            and self.selection_rule == "original_target_then_intervention_then_cost"
            and (self.selected_candidate != 0 or len(self.attempted_targets) != 1)
        ):
            raise ValueError(
                "a certified original target excludes alternate-target search"
            )
        if (
            self.selected_candidate is not None
            and self.candidate_outcomes[self.selected_candidate] != "certified"
        ):
            raise ValueError("selected target has no certificate")
        if self.plan is None and self.selected_candidate is not None:
            raise ValueError("rejected target cannot have a selected candidate")
        if (self.plan is not None) != ("certified" in self.candidate_outcomes):
            raise ValueError(
                "target adoption differs from search certification outcomes"
            )
        if self.plan is not None and self.selected_candidate is None:
            raise ValueError("accepted target requires a selected candidate")
        if self.candidate_economic_costs_cny and len(
            self.candidate_economic_costs_cny
        ) != len(self.attempted_targets):
            raise ValueError("candidate costs must match attempted targets")
        if self.candidate_purchased_mwh and len(self.candidate_purchased_mwh) != len(self.attempted_targets):
            raise ValueError("candidate purchases must match attempted targets")
        if self.selected_candidate is not None and self.selected_candidate >= len(
            self.attempted_targets
        ):
            raise ValueError("selected target candidate is missing")
        if self.end_step <= self.start_step:
            raise ValueError("target admission horizon is empty")
        if not self.attempted_targets or (self.plan is None and not self.reason):
            raise ValueError(
                "target admission requires attempts and a rejection reason"
            )
        if self.origin in ("external", "retained") and self.attempted_targets != (
            (self.requested_p_mw, self.requested_q_mvar),
        ):
            raise ValueError("external target cannot be rewritten during admission")
        if self.plan is not None:
            purchases = [
                (energy, self.candidate_economic_costs_cny[i] or 0.0, i)
                for i, energy in enumerate(self.candidate_purchased_mwh)
                if energy is not None
            ]
            ranked = [
                (cost, i)
                for i, cost in enumerate(self.candidate_economic_costs_cny)
                if cost is not None
            ]
            expected = (
                purchased_energy_choice(purchases)
                if self.selection_rule == "purchased_energy_then_cost" and purchases
                else 0
                if self.selection_rule == "original_target_then_intervention_then_cost"
                and ranked and self.candidate_economic_costs_cny[0] is not None
                else min(ranked)[1]
                if ranked
                else self.selected_candidate
            )
            if self.selected_candidate != expected:
                raise ValueError(
                    "selected candidate violates original-target priority or forecast cost ordering"
                )
            t = self.plan.tracking
            if (
                t is None
                or self.plan.start_step != self.start_step
                or t.guaranteed_until_step != self.end_step
            ):
                raise ValueError(
                    "target admission has no matching tracking certificate"
                )
            pair = (t.target_p_mw, t.target_q_mvar)
            if (
                not self.attempted_targets
                or self.attempted_targets[
                    self.selected_candidate
                    if self.selected_candidate is not None
                    else -1
                ]
                != pair
                or t.nominal != self.nominal
            ):
                raise ValueError("accepted target differs from its recorded search")
            if self.origin in ("external", "retained") and pair != (
                self.requested_p_mw,
                self.requested_q_mvar,
            ):
                raise ValueError("external target cannot be rewritten")
        return self


class RollingPlanningWindow(SingleValue, frozen=True):
    start_minute: int = Field(ge=0)
    end_minute: int = Field(gt=0)
    configured_minutes: int = Field(gt=0)
    storage_deadline_minute: int | None = None
    source: Literal["rolling", "reference"]
    status: Literal["planning", "available", "unavailable"]
    reason: str = ""

    execution_end_minute: int | None = Field(default=None, exclude_if=lambda value: value is None)
    admission_note: str = Field(default="", exclude_if=lambda value: not value)

    @staticmethod
    def coverage_end(start: int, configured: int, total: int, period: int, deadline: int | None) -> int:
        end = min(start - start % period + configured, total)
        if deadline is not None:
            end = max(end, ((deadline + period - 1) // period) * period)
        return end


class SingleEconomicProposal(SingleValue, frozen=True):
    start_step: int = Field(ge=0)
    initial: DeviceState
    command: TubeCommand | None = None
    target_p_mw: float
    target_q_mvar: float
    result: RegionalExecution
    planning_pf_targets: tuple[float, ...] = ()
    pq_witness: PQPlanningWitness | None = None
    target_origin: Literal["economic", "external"] = "economic"


class ForecastExcursion(SingleValue, frozen=True):
    second: int = Field(ge=0)
    subject: str
    constraint: Literal["boundary_load", "boundary_availability", "minute_load",
                        "endpoint_load_change", "minute_availability", "opening_availability"]


class UnifiedStep(SingleValue, frozen=True):
    step: int = Field(ge=0)
    before: DeviceState
    after: DeviceState
    command: TubeCommand
    proposed_command: TubeCommand | None = None
    candidate_fraction: float = Field(default=0, ge=0, le=1)
    observed: SingleForecastEnvelope
    disposition: Literal["economic", "retained_feedback", "backup", "terminal", "scheduled_command"]
    proposal_reason: str = ""
    plan_index: int = Field(ge=0)
    plan_offset: int = Field(ge=0)
    requested_p_mw: float
    requested_q_mvar: float
    deadline_step: int = Field(ge=0)
    pcc_p_mw: PowerInterval | None
    pcc_q_mvar: PowerInterval | None
    tracking_certified: bool
    tracking_committed: bool | None = Field(default=None, exclude_if=lambda value: value is None)

    @property
    def tracking_due(self) -> bool:
        return self.tracking_committed is not False and self.step + 1 >= self.deadline_step

    # Additive display evidence. Historical records keep None; never manufacture it.
    cycle_evidence: PreparedUnifiedCycle | None = None
    simulation: ExecutionTrace | None = None
    renewable_packet_admission: RenewablePacketAdmission | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    renewable_revisions: tuple[RenewableRevisionDecision, ...] = Field(
        default=(), exclude_if=lambda value: not value,
    )
    external_continuation: Literal["not_required", "certified", "unproven"] = (
        "not_required"
    )
    external_failure: str = ""
    first_forecast_excursion: ForecastExcursion | None = Field(default=None, exclude_if=lambda v: v is None)
    device_command_receipts: tuple[DeviceCommandReceipt, ...] = Field(default=(), exclude_if=lambda value: not value)
    command_energy_bounds: dict[str, tuple[float, float]] = Field(default_factory=dict, exclude_if=lambda value: not value)


def cycle_tracking_status(
    rows: tuple[UnifiedStep, ...], admission_status: str,
) -> Literal["passed", "violated", "not_assessed", "not_applicable"]:
    assessed = [row for row in rows if row.tracking_due]
    if assessed:
        return "passed" if all(row.tracking_certified for row in assessed) else "violated"
    return "not_applicable" if admission_status == "not_applicable" else "not_assessed"


def automatic_target_end(events: tuple[DeviceCommandEvent, ...], start: int, end: int) -> int:
    """Keep a newly issued PCC promise clear of scheduled device ownership."""
    if any(event.start_minute <= start < event.end_minute for event in events):
        return start
    return min((event.start_minute for event in events if start < event.start_minute < end), default=end)


def window_admission_status(
    admissions: tuple[TargetAdmission, ...], total: int, interval: int,
    domain: UnifiedDomain,
) -> Literal["passed", "rejected", "not_assessed", "not_applicable"]:
    if any(not a.accepted for a in admissions):
        return "rejected"
    windows = {(a.start_step, a.end_step) for a in admissions}
    expected = automatic_target_windows(domain, total, interval)
    if (domain.storage_plan_scope is not None or domain.finite_purchase_dispatch) and not expected and not windows:
        return "not_applicable"
    return "passed" if expected and windows == expected else "not_assessed"


def automatic_target_windows(
    domain: UnifiedDomain, total: int, interval: int,
) -> set[tuple[int, int]]:
    windows: set[tuple[int, int]] = set()
    starts = domain.planning_starts(total, interval)
    if not starts:
        return windows
    for start, next_start in zip(starts, [*starts[1:], total], strict=True):
        if domain.uses_storage_plan(start):
            scope = domain.storage_plan_scope
            assert scope is not None
            if scope.external_pcc_target is not None:
                windows.add((start, next_start))
            continue
        end, short = domain.automatic_window(start, total, interval)
        if end > start and not short:
            windows.add((start, end))
    return windows


class UnifiedExecution(SingleValue, frozen=True):
    version: Literal["unified-single-v7", "unified-single-v8", "unified-single-v9"] = (
        "unified-single-v8"
    )
    domain: UnifiedDomain
    initial: DeviceState
    status: Literal["passed", "unproven", "assumption_violated"]
    reason: str = ""
    requested_steps: int = Field(ge=1)
    update_steps: int = Field(default=15, ge=1)
    steps: tuple[UnifiedStep, ...] = ()
    plans: tuple[UnifiedPlanCertificate, ...] = ()
    terminal_proof_digest: str
    tracking_status: Literal["passed", "violated", "not_assessed", "not_applicable"]
    tracking_scope: Literal["completed_cycle_pcc"] = "completed_cycle_pcc"
    economic_proposals: tuple[SingleEconomicProposal, ...] = ()
    planning_windows: tuple[RollingPlanningWindow, ...] = Field(default=(), exclude_if=lambda v: not v)
    target_admissions: tuple[TargetAdmission, ...] = ()
    target_admission_status: Literal["passed", "rejected", "not_assessed", "not_applicable"] = (
        "not_assessed"
    )
    # Absent on archived runs that assessed only the recorded windows.
    assess_all_windows: bool = Field(default=False, exclude_if=lambda value: not value)
    hard_task: HardTaskAssessment = HardTaskAssessment(
        guarantee="not_required", outcome="not_required"
    )

    @property
    def pcc_requirements_satisfied(self) -> bool:
        return (self.target_admission_status in ("passed", "not_applicable")
                and self.tracking_status in ("passed", "not_applicable"))

    @property
    def expected_automatic_windows(self) -> set[tuple[int, int]]:
        return automatic_target_windows(
            self.domain, self.requested_steps, self.update_steps,
        )

    @model_validator(mode="after")
    def chain(self) -> "UnifiedExecution":
        if self.domain.finite_backup is not None:
            end = len(self.domain.finite_backup.commands)
            if (end != self.requested_steps or end != len(self.domain.forecasts) or self.terminal_proof_digest
                    or any(p.start_step + len(p.commands) != end for p in self.plans)):
                raise ValueError("finite backup coverage differs from the selected simulation interval")
        if self.version != self.domain.version:
            raise ValueError("recorded execution and domain versions differ")
        proposals = {p.start_step: p for p in self.economic_proposals}
        if self.planning_windows and not proposals.keys() <= {w.start_minute for w in self.planning_windows}:
            raise ValueError("economic proposal has no recorded planning window")
        starts = self.domain.planning_starts(self.requested_steps, self.update_steps)
        if [w.start_minute for w in self.planning_windows] != starts[:len(self.planning_windows)]:
            raise ValueError("rolling planning starts differ from the execution clock")
        ends = dict(zip(starts, [*starts[1:], self.requested_steps] if starts else [], strict=True))
        for window in self.planning_windows:
            start, end = window.start_minute, window.end_minute
            deadline = window.storage_deadline_minute
            if self.domain.records_tracking_commitments and window.execution_end_minute != ends[start]:
                raise ValueError("rolling execution interval differs from controller handoff")
            if (not start < end <= self.requested_steps
                    or deadline is not None and not start < deadline <= end
                    or end != window.coverage_end(start, window.configured_minutes, self.requested_steps, self.update_steps, deadline)
                    or window.source == "reference" and (start != 0 or end != self.requested_steps)
                    or window.status == "planning"):
                raise ValueError("invalid archived rolling planning window")
            proposal = proposals.get(start)
            available = proposal is not None and proposal.command is not None and proposal.result.status == "passed"
            if available != (window.status == "available"):
                raise ValueError("rolling window outcome differs from its proposal")
            if proposal is not None and proposal.pq_witness is not None:
                inputs = proposal.pq_witness.inputs
                if end - start != inputs.clock.boundary(inputs.planning_steps):
                    raise ValueError("rolling window coverage differs from its numerical witness")
        if len({p.start_step for p in self.economic_proposals}) != len(
            self.economic_proposals
        ):
            raise ValueError("duplicate economic proposal")
        if len({a.start_step for a in self.target_admissions}) != len(
            self.target_admissions
        ):
            raise ValueError("duplicate target admission")
        admission_status = (
            "not_assessed"
            if not self.target_admissions
            else "passed"
            if all(a.accepted for a in self.target_admissions)
            else "rejected"
        )
        if self.assess_all_windows:
            admission_status = window_admission_status(
                self.target_admissions, self.requested_steps, self.update_steps, self.domain,
            )
        if self.target_admission_status != admission_status:
            raise ValueError("target acceptance conclusion differs from its evidence")
        if self.domain.finite_purchase_dispatch and (
            not self.assess_all_windows or self.economic_proposals or self.target_admissions
            or self.tracking_status != cycle_tracking_status(self.steps, self.target_admission_status)
        ):
            raise ValueError("finite purchase dispatch has unexpected tracking evidence")
        scope = self.domain.storage_plan_scope
        if scope is not None:
            if not self.assess_all_windows:
                raise ValueError("storage-plan evidence must assess every required PCC window")
            if scope.last_deadline_minute > self.requested_steps:
                raise ValueError("storage plan deadline exceeds the execution clock")
            for window in self.planning_windows:
                deadline = scope.last_deadline_minute if self.domain.uses_storage_plan(window.start_minute) else None
                if window.storage_deadline_minute != deadline:
                    raise ValueError("PCC assessment scope differs from the storage planning deadline")
            for proposal in self.economic_proposals:
                target = (proposal.target_p_mw, proposal.target_q_mvar) if proposal.target_origin == "external" else None
                if scope.external_pcc_target != target:
                    raise ValueError("PCC obligation differs from the frozen external target")
            if not {(a.start_step, a.end_step) for a in self.target_admissions} <= self.expected_automatic_windows:
                raise ValueError("target admission outside declared PCC assessment windows")
            if self.tracking_status != cycle_tracking_status(self.steps, self.target_admission_status):
                raise ValueError("PCC tracking conclusion differs from its committed minutes")
        elif self.tracking_status == "not_applicable" and not self.domain.finite_purchase_dispatch:
            raise ValueError("PCC exemption requires an explicit assessment scope")
        task = self.domain.energy_task
        if task is None:
            if (
                self.hard_task.guarantee != "not_required"
                or self.hard_task.outcome != "not_required"
            ):
                raise ValueError("hard task assessment has no declared task")
        else:
            initial_certified = bool(
                self.plans and self.plans[0].task_continuation is not None
            )
            maintained = initial_certified and all(
                p.task_continuation is not None for p in self.plans
            )
            guarantee = (
                "assumption_violated"
                if self.status == "assumption_violated"
                else "maintained"
                if maintained
                else "unproven"
            )
            outcome = "pending"
            if len(self.steps) >= task.deadline_step:
                after = self.steps[task.deadline_step - 1].after
                outcome = "met" if all(t.energy_mwh.contains(t.measured_energy(after))
                                       for t in self.domain.energy_tasks) else "missed"
            if (
                self.hard_task.guarantee != guarantee
                or self.hard_task.outcome != outcome
                or self.hard_task.initial_certified != initial_certified
                or any(
                    (p.task_continuation.task != task or not p.task_continuation.covers(self.domain.additional_energy_tasks))
                    for p in self.plans
                    if p.task_continuation is not None
                )
            ):
                raise ValueError("hard task assessment differs from its evidence")
        state = self.initial
        pending_held_plan: int | None = None
        receiving_branches = set(self.domain.execution_receiving_branches)
        for k, row in enumerate(self.steps):
            if row.external_continuation == "unproven" and (
                not row.external_failure
                or k != len(self.steps) - 1
                or self.status not in ("unproven", "assumption_violated")
                or self.reason != row.external_failure
            ):
                raise ValueError(
                    "uncertified external continuation must terminate with its failure"
                )
            if (
                row.step != k
                or row.before != state
                or row.plan_index >= len(self.plans)
            ):
                raise ValueError("unified evidence has a causal gap")
            plan = self.plans[row.plan_index]
            held = row.simulation is not None and row.simulation.method == "renewable_held_affine_segments"
            opening = row.renewable_packet_admission is not None
            if (
                held != (opening or pending_held_plan is not None)
                or opening and pending_held_plan is not None
                or pending_held_plan is not None and row.plan_index != pending_held_plan
                or held and (plan.tracking is not None or row.cycle_evidence is not None)
                or not held and row.renewable_revisions
            ):
                raise ValueError("renewable packet evidence has a gap or overlaps another command policy")
            pending_held_plan = row.plan_index if opening else None
            cycle = row.cycle_evidence
            if (
                row.simulation
                and row.simulation.external
                and (
                    row.simulation.device.samples[0].state != row.before
                    or row.simulation.device.samples[-1].state != row.after
                    or cycle is not None
                    and cycle.command != row.command
                    or row.pcc_p_mw != row.simulation.tracking_endpoint.pcc_p_mw
                    or row.pcc_q_mvar != row.simulation.tracking_endpoint.pcc_q_mvar
                )
            ):
                raise ValueError("external execution differs from its recorded path")
            if (
                receiving_branches and row.simulation is not None and row.simulation.external is not None
                and row.external_continuation == "certified"
                and (
                    bool(row.simulation.parent_receiving_branches)
                    or not receiving_branches <= (row.simulation.feeder_receiving_lower_mw or {}).keys()
                )
            ):
                raise ValueError("certified execution lacks its required receiving evidence")
            if cycle is not None and (
                cycle.transition.command != row.command
                or not cycle.path_network.certified
                or not cycle.endpoint_network.certified
            ):
                raise ValueError("command admission evidence is not certified")
            if (
                cycle is not None
                and not (row.simulation and row.simulation.external)
                and (
                    cycle.command != row.command
                    or cycle.predicted_endpoint != row.after
                    or cycle.transition.command != row.command
                    or not cycle.path_network.certified
                    or not cycle.endpoint_network.certified
                    or cycle.endpoint_network.pcc_p_mw != row.pcc_p_mw
                    or cycle.endpoint_network.pcc_q_mvar != row.pcc_q_mvar
                    or len(cycle.path_network.voltage_bounds)
                    != len(self.domain.network.buses)
                    or len(cycle.path_network.branch_mva_upper)
                    != len(self.domain.network.branches)
                    or len(cycle.endpoint_network.voltage_bounds)
                    != len(self.domain.network.buses)
                    or len(cycle.endpoint_network.branch_mva_upper)
                    != len(self.domain.network.branches)
                )
            ):
                raise ValueError(
                    "cycle display evidence differs from the executed certificate"
                )
            if self.domain.records_tracking_commitments:
                committed = plan.tracking is not None and k < plan.tracking.guaranteed_until_step
                if row.tracking_committed != committed:
                    raise ValueError("minute tracking scope differs from its certificate")
            if row.plan_offset != k - plan.start_step:
                raise ValueError("backup clock was reset")
            command = (
                plan.commands[row.plan_offset]
                if row.plan_offset < len(plan.commands)
                else self.domain.terminal_command
            )
            feedback_policy = plan.tracking is not None and row.plan_offset < len(
                plan.tracking.policies
            )
            recovery = plan.task_continuation
            recovery_offset = k - recovery.recovery_start_step if recovery else -1
            energy_feedback = recovery is not None and 0 <= recovery_offset < len(
                recovery.policies
            )
            if not feedback_policy and not energy_feedback and row.command != command:
                raise ValueError("executed command differs from its safety certificate")
            if energy_feedback:
                assert recovery is not None
                policy = recovery.policies[recovery_offset]
                if row.command.q_mvar != policy.base.q_mvar or any(
                    a != b
                    for a, b, r in zip(
                        row.command.p_mw,
                        policy.base.p_mw,
                        self.domain.devices.resources,
                        strict=True,
                    )
                    if r.kind != "storage"
                ):
                    raise ValueError(
                        "executed command differs from its energy feedback"
                    )
            if feedback_policy:
                assert plan.tracking is not None
                policy = plan.tracking.policies[row.plan_offset]
                for actual, base, weights in (
                    (row.command.p_mw, policy.base.p_mw, policy.weights(False)),
                    (row.command.q_mvar, policy.base.q_mvar, policy.weights(True)),
                ):
                    if len(actual) != len(base) or any(
                        a != b
                        for i, (a, b) in enumerate(zip(actual, base, strict=True))
                        if not weights[i]
                    ):
                        raise ValueError(
                            "executed command differs from its feedback policy"
                        )
            state = row.after
        if self.status == "passed" and (
            len(self.steps) != self.requested_steps or not self.plans or pending_held_plan is not None
        ):
            raise ValueError("safety success requires the complete executed chain")
        if self.tracking_status == "passed" and (
            not any(r.tracking_due for r in self.steps)
            or any(
                not r.tracking_certified
                for r in self.steps
                if r.tracking_due
            )
        ):
            raise ValueError("tracking success lacks deadline evidence")
        for proposal in self.economic_proposals:
            expected = (
                self.steps[proposal.start_step].before
                if proposal.start_step < len(self.steps)
                else state
            )
            if proposal.start_step > len(self.steps) or proposal.initial != expected:
                raise ValueError(
                    "economic replanning did not inherit the actual completed state"
                )
        return self

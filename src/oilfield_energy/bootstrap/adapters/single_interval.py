"""Bind independent interval schedules to the standard minute execution ports."""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from fractions import Fraction as F
from hashlib import sha256
from math import hypot, sqrt
from time import monotonic
from typing import Literal

from pydantic import ValidationError

from oilfield_energy.kernel.observability import ExecutionObserver
from oilfield_energy.modules.dispatch.adapters.interval_incumbent import IntervalIncumbent
from oilfield_energy.modules.dispatch.adapters.interval_scip import (
    SCIP_FEASIBILITY_TOLERANCE,
    solve_intervals,
)
from oilfield_energy.modules.dispatch.adapters.interval_trace import IntervalTrace
from oilfield_energy.modules.dispatch.api import (
    forecast_pcc_reserve,
    pq_witness_violation,
    replay_pq_storage,
    solve_for_quality,
)
from oilfield_energy.modules.dispatch.contracts import (
    PURCHASE_ENERGY_TOLERANCE_MWH,
    AssessedIntervalPlanFailure,
    ComputationQualityPolicy,
    IntervalDispatchInput,
    IntervalDispatchSolution,
    IntervalNetworkReserve,
    IntervalNoSolution,
    IntervalStorage,
    OptimizationAttempt,
    PQPlanningWitness,
    ReactivePlanningPolicy,
    UncertifiedIntervalPlan,
)
from oilfield_energy.modules.power_flow.api import require_ac_certificate
from oilfield_energy.modules.power_flow.contracts import (
    ACBoxCertificate,
    NetworkEnvelopeFailure,
    PowerFactorEnvelopeFailure,
    PowerInterval,
)
from oilfield_energy.modules.resources.api import linear_storage_energy, point_box
from oilfield_energy.modules.resources.contracts import (
    DeviceState,
    MultiDeviceModel,
    MultiDeviceState,
    StorageEnergyParameters,
    TubeCommand,
)
from oilfield_energy.workflows.cluster_execution.api import (
    ForecastReplan,
    ForecastReview,
    ReserveKey,
    forecast_ac_check,
    load_deviation,
    scheduled_box,
)
from oilfield_energy.workflows.cluster_execution.contracts import (
    ExecutionCheck,
    RegionalExecution,
)
from oilfield_energy.workflows.single_execution.api import unified_network_box
from oilfield_energy.workflows.single_execution.contracts import (
    BoundedBusLoad,
    SingleEconomicProposal,
    SingleForecastEnvelope,
    UnifiedDomain,
)

from .interval_pf_recovery import (
    PFHeadroom,
    candidate_ac_span,
    certified_interval_plan,
    record_pf_recovery,
)
from .single_interval_path import assess_nominal_path
from .single_planning import prepare_joint_pq

_TOLERANCE = 1e-6
IntervalProposal = tuple[SingleEconomicProposal, tuple[tuple[ACBoxCertificate, ...], ...]]
_CertifiedProposal = tuple[
    IntervalProposal, tuple[ExecutionCheck, ...], dict[ReserveKey, IntervalNetworkReserve]
]
_RefinementStatus = Literal["accepted", "rejected", "no_time"]


def checkpoint_transition(
    inputs: IntervalDispatchInput, policy: ReactivePlanningPolicy
) -> ReactivePlanningPolicy:
    offset = max(
        (inputs.clock.locate(row.minute)[1] for row in inputs.storage_checkpoints), default=0
    )
    return policy.model_copy(update={"transition_minutes": max(policy.transition_minutes, offset)})


def first_interval_commands(witness: PQPlanningWitness | None) -> tuple[TubeCommand, ...]:
    if witness is None:
        return ()
    return witness.minute_commands(0)


def _point(value: float) -> PowerInterval:
    return PowerInterval(low=value, high=value)


def _bounded(value: float, lo: float, hi: float, key: str) -> float:
    if value < lo - _TOLERANCE or value > hi + _TOLERANCE:
        raise ValueError(f"{key} interval dispatch violates a device capability")
    return min(hi, max(lo, value))


@dataclass(frozen=True)
class IntervalNumericalPorts:
    """Solve the remaining window from the completed device state."""

    domain: UnifiedDomain
    inputs: IntervalDispatchInput
    region: str
    transition: ReactivePlanningPolicy | None = None
    trace: ExecutionObserver | None = None
    certified_reserves: tuple[IntervalNetworkReserve, ...] = ()
    quality_policy: ComputationQualityPolicy | None = None
    # One numeric hint per job; port replacements for its successive windows share it.
    storage_modes: dict[tuple[str, int], bool] | None = field(
        default=None, compare=False, repr=False
    )
    rolling_feasibility_start: bool = False

    def __post_init__(self) -> None:
        domain, inputs = self.domain, self.inputs
        if not isinstance(domain.devices, MultiDeviceModel):
            raise ValueError("interval fleet planning requires the independent device axis")
        ids = {d.id: d.bus for d in (*inputs.storage, *inputs.renewables, *inputs.svgs)}
        if (
            ids != {r.resource_id: r.bus for r in domain.devices.resources}
            or tuple(inputs.buses) != domain.network.buses
            or len(inputs.purchase_price) * inputs.step_minutes != len(domain.forecasts)
        ):
            raise ValueError("interval planning fleet, buses or clock differ")
        if (
            {d.id for d in inputs.storage} != {s.resource_id for s in domain.devices.storages}
            or {d.id for d in inputs.renewables}
            != {r.resource_id for r in domain.devices.resources if r.kind in ("wind", "pv")}
            or {d.id for d in inputs.svgs}
            != {r.resource_id for r in domain.devices.resources if r.kind == "svg"}
        ):
            raise ValueError("interval planning and physical resource capabilities differ")

    @property
    def terminal_targets(self) -> dict[str, float]:
        return {d.id: d.terminal_mwh for d in self.inputs.storage if d.terminal_mwh is not None}

    def reference_targets(self, plan: RegionalExecution, stop: int) -> dict[str, float]:
        energy = plan.storage_energy_by_id_mwh or {}
        return {key: energy[key][stop] for key in self.terminal_targets}

    def window(
        self,
        step: int,
        state: DeviceState,
        *,
        stop_period: int | None = None,
        terminal_mwh: dict[str, float] | None = None,
    ) -> IntervalDispatchInput:
        if not isinstance(state, MultiDeviceState):
            raise ValueError(
                "interval fleet planning requires a completed independent storage state"
            )
        start, offset = divmod(step, self.inputs.step_minutes)
        if not 0 <= step < len(self.domain.forecasts) or (offset and self.transition is None):
            raise ValueError("rolling interval planning requires a declared boundary")
        current = self.inputs
        stop = len(current.purchase_price) if stop_period is None else stop_period
        if not start < stop <= len(current.purchase_price):
            raise ValueError("rolling interval planning requires a valid ending period")
        if state.storage_energy_mwh.keys() != {d.id for d in current.storage}:
            raise ValueError("completed state and interval PCS identities differ")
        if terminal_mwh is not None and terminal_mwh.keys() != self.terminal_targets.keys():
            raise ValueError("reference terminal energy must cover the declared storage targets")

        def intermediate_bounds(device: IntervalStorage) -> tuple[float, float] | None:
            final = device.terminal_bounds(current.terminal_energy_tolerance_mwh)
            if terminal_mwh is not None or stop == len(current.purchase_price) or final is None:
                return None
            hours = (len(current.purchase_price) - stop) * current.step_minutes / 60
            return (
                max(device.minimum_mwh, final[0] - hours * device.power_mw * device.eta_charge),
                min(device.capacity_mwh, final[1] + hours * device.power_mw / device.eta_discharge),
            )

        return replace(
            current,
            elapsed_first=offset,
            storage=tuple(
                replace(
                    d,
                    initial_mwh=state.storage_energy_mwh[d.id],
                    reachable_mwh=intermediate_bounds(d),
                    terminal_mwh=d.terminal_mwh if terminal_mwh is None else terminal_mwh.get(d.id),
                )
                for d in current.storage
            ),
            renewables=tuple(
                replace(d, available_mw=d.available_mw[start:stop]) for d in current.renewables
            ),
            p_load_mw=current.p_load_mw[start:stop],
            q_load_mvar=current.q_load_mvar[start:stop],
            purchase_price=current.purchase_price[start:stop],
            storage_checkpoints=tuple(
                replace(checkpoint, minute=checkpoint.minute - step)
                for checkpoint in current.storage_checkpoints
                if step < checkpoint.minute <= stop * current.step_minutes
            ),
        )

    def propose(
        self,
        step: int,
        state: DeviceState,
        *,
        stop_period: int | None = None,
        terminal_mwh: dict[str, float] | None = None,
    ) -> SingleEconomicProposal:
        return self.propose_with_network(
            step, state, stop_period=stop_period, terminal_mwh=terminal_mwh
        )[0]

    def propose_with_network(
        self,
        step: int,
        state: DeviceState,
        *,
        stop_period: int | None = None,
        terminal_mwh: dict[str, float] | None = None,
        source: str = "rolling",
        on_certified_reserves: Callable[[tuple[IntervalNetworkReserve, ...]], None] | None = None,
    ) -> IntervalProposal:
        inputs = self.window(step, state, stop_period=stop_period, terminal_mwh=terminal_mwh)
        energy_first = self.domain.economic_objective == "purchased_energy"
        periods = range(len(inputs.purchase_price))
        forecasts = tuple(
            self.domain.forecasts[
                step + inputs.clock.boundary(t) : step + inputs.clock.boundary(t + 1)
            ]
            for t in periods
        )
        reserves: dict[ReserveKey, IntervalNetworkReserve] = {}
        for t in periods:
            nominal_p, nominal_q = sum(inputs.p_load_mw[t]), sum(inputs.q_load_mvar[t])
            # The endpoint also starts the following transition, under that minute's loads.
            next_minute = step + inputs.clock.boundary(t + 1)
            boundary = (
                self.domain.forecasts[next_minute : next_minute + 1]
                if self.transition is not None
                else ()
            )
            deviations = tuple(
                load_deviation(
                    nominal_p,
                    nominal_q,
                    [bus.p_mw for bus in f.loads],
                    [bus.q_mvar for bus in f.loads],
                )
                for f in (*forecasts[t], *boundary)
            )
            reserves[self.region, t] = (
                self.certified_reserves[step // inputs.step_minutes + t]
                if self.certified_reserves
                else forecast_pcc_reserve((deviations,), inputs.min_power_factor)
            )
        plan = (
            prepare_joint_pq(
                self.domain,
                state,
                step=step,
                periods=len(inputs.purchase_price),
                interval=inputs.step_minutes,
                polygon_sides=16,
                policy=checkpoint_transition(inputs, self.transition),
            )
            if self.transition is not None
            else None
        )

        scope = IntervalTrace(self.trace, minute=step, region=self.region)
        initial_reserves = reserves.copy()
        learned_reserves: dict[ReserveKey, IntervalNetworkReserve] = {}
        model_digest = None
        incumbent = None
        last_request = inputs

        def solve_and_check(margins: PFHeadroom, seconds: float) -> IntervalProposal:
            nonlocal model_digest, incumbent, last_request
            request = replace(
                inputs,
                solver_seconds=seconds,
                minimize_purchased_energy=energy_first,
                network_reserve=tuple(reserves[self.region, t] for t in periods),
                pf_headroom_mvar=tuple(
                    margins.get((self.region, step + inputs.clock.boundary(t)), 0.0)
                    for t in periods
                )
                if margins
                else (),
            )
            last_request = request
            model_digest = sha256(
                repr((request.network_reserve, request.pf_headroom_mvar)).encode()
            ).hexdigest()
            if (self.quality_policy or energy_first) and (
                incumbent is None or incumbent.model_digest != model_digest
            ):
                incumbent = IntervalIncumbent(model_digest)
            solution = solve_intervals(
                request,
                joint_pq=plan,
                trace=scope,
                incumbent=incumbent,
                storage_modes=self.storage_modes,
                feasibility_start=source == "reference" or self.rolling_feasibility_start,
            )
            try:
                with candidate_ac_span(scope) as begin_ac:
                    return check_candidate(solution, begin_ac)
            except ForecastReplan as rejection:
                # Keep independent replay feedback for the same physical window
                # even when this tier has no time to solve the revised model.
                learned_reserves.update(rejection.reserves)
                raise

        def check_candidate(
            solution: IntervalDispatchSolution, begin_ac: Callable[[], None]
        ) -> IntervalProposal:
            review = ForecastReview(reserves, SCIP_FEASIBILITY_TOLERANCE)
            proposal = self.realize(step, state, inputs, solution, review, begin_ac=begin_ac)
            review.finish()
            assert proposal is not None
            evidence: list[tuple[ACBoxCertificate, ...]] = []
            for t in periods:
                box = scheduled_box(self.domain.devices, proposal.result, t)
                certificates: list[ACBoxCertificate] = []
                for offset, forecast in enumerate(forecasts[t]):
                    minute = step + inputs.clock.boundary(t) + offset
                    # The scheduled device box is fixed throughout this period.
                    if certificates and forecast == forecasts[t][offset - 1]:
                        cert = certificates[-1]
                    else:
                        cert = unified_network_box(self.domain, box, forecast)
                    certificates.append(cert)
                    try:
                        require_ac_certificate(
                            cert, self.region, minute, inputs.min_power_factor, "minute forecast AC"
                        )
                    except (NetworkEnvelopeFailure, PowerFactorEnvelopeFailure) as failure:
                        by_bus = {b.bus: b for b in forecast.loads}
                        review.reject(
                            t,
                            failure,
                            self.domain.network,
                            base=inputs.base_mva,
                            maximum_p=inputs.pcc_max_mw,
                            minimum_pf=inputs.min_power_factor,
                            model_p=solution.pcc_p_mw[t],
                            model_q=solution.pcc_q_mvar[t],
                            loads=(
                                tuple(by_bus[b].p_mw for b in inputs.buses),
                                tuple(by_bus[b].q_mvar for b in inputs.buses),
                            ),
                        )
                evidence.append(tuple(certificates))
            review.finish()
            witness = solution.pq_witness
            if witness is not None:

                def reject_path(
                    t: int,
                    offset: int,
                    cert: ACBoxCertificate,
                    model_p: float,
                    model_q: float,
                ) -> None:
                    minute = step + inputs.clock.boundary(t) + offset
                    try:
                        require_ac_certificate(
                            cert, self.region, minute, inputs.min_power_factor, "名义设备过渡 AC"
                        )
                    except (NetworkEnvelopeFailure, PowerFactorEnvelopeFailure) as failure:
                        # Use the exact minute of the rejected transition. The
                        # forecast review needs these loads for branch and
                        # voltage corrections, including at a period boundary.
                        by_bus = {b.bus: b for b in self.domain.forecasts[minute].loads}
                        affected = (t - 1, t) if t and not offset else (t,)
                        for index in affected:
                            review.reject(
                                index,
                                failure,
                                self.domain.network,
                                base=inputs.base_mva,
                                maximum_p=inputs.pcc_max_mw,
                                minimum_pf=inputs.min_power_factor,
                                model_p=model_p,
                                model_q=model_q,
                                loads=(
                                    tuple(by_bus[b].p_mw for b in inputs.buses),
                                    tuple(by_bus[b].q_mvar for b in inputs.buses),
                                ),
                            )

                held_points = tuple(
                    TubeCommand(
                        p_mw=tuple(
                            proposal.result.resource_p_mw[r.resource_id][t]
                            for r in self.domain.devices.resources
                        ),
                        q_mvar=tuple(
                            proposal.result.resource_q_mvar[r.resource_id][t]
                            for r in self.domain.devices.resources
                        ),
                    )
                    for t in periods
                )
                cost, purchased, path_check = assess_nominal_path(
                    self.domain, self.inputs, witness, held_points, reject_path
                )
                review.finish()
                proposal = proposal.model_copy(
                    update={
                        "result": proposal.result.model_copy(
                            update={
                                "economic_cost_cny": cost
                                + (proposal.result.economic_cost_cny or 0)
                                - sum(
                                    inputs.clock.duration(t)
                                    / 60
                                    * proposal.result.p_mw[t]
                                    * inputs.purchase_price[t]
                                    for t in periods
                                ),
                                "checks": (*proposal.result.checks, path_check),
                                "forecast_purchased_mwh": purchased if energy_first else None,
                            }
                        )
                    }
                )
            return proposal, tuple(evidence)

        def refine_cost(
            candidate: IntervalProposal,
            deadline: float,
        ) -> tuple[IntervalProposal, _RefinementStatus]:
            primary = candidate[0].result
            assert (
                primary.solver_objective_mwh is not None
                and primary.forecast_purchased_mwh is not None
            )
            remaining = deadline - monotonic()
            if remaining <= 0:
                return candidate, "no_time"
            request = replace(
                last_request,
                solver_seconds=remaining,
                minimize_purchased_energy=False,
                purchase_energy_limit_mwh=primary.solver_objective_mwh
                + PURCHASE_ENERGY_TOLERANCE_MWH,
            )
            try:
                solution = solve_intervals(request, joint_pq=plan, trace=scope, incumbent=incumbent)
                if monotonic() >= deadline:
                    return candidate, "no_time"
                with candidate_ac_span(scope) as begin_ac:
                    proposal, evidence = check_candidate(solution, begin_ac)
            except ValidationError:
                raise
            except (ValueError, ForecastReplan):
                return candidate, "rejected"
            if monotonic() >= deadline:
                return candidate, "no_time"
            refined = proposal.result
            assert refined.forecast_purchased_mwh is not None
            assert primary.economic_cost_cny is not None and refined.economic_cost_cny is not None
            if (
                refined.forecast_purchased_mwh
                > primary.forecast_purchased_mwh + PURCHASE_ENERGY_TOLERANCE_MWH
                or refined.economic_cost_cny > primary.economic_cost_cny
            ):
                return candidate, "rejected"
            result = refined.model_copy(
                update={
                    "solver_stop_reason": primary.solver_stop_reason,
                    "solver_relative_gap": primary.solver_relative_gap,
                    "solver_objective_cny": None,
                    "solver_lower_bound_cny": None,
                    "solver_objective_mwh": primary.solver_objective_mwh,
                    "solver_lower_bound_mwh": primary.solver_lower_bound_mwh,
                }
            )
            return (proposal.model_copy(update={"result": result}), evidence), "accepted"

        def attempt(
            seconds: float,
        ) -> tuple[_CertifiedProposal | UncertifiedIntervalPlan, OptimizationAttempt]:
            deadline = monotonic() + seconds
            reserves.clear()
            reserves.update(initial_reserves)
            reserves.update(learned_reserves)
            try:
                candidate, checks = certified_interval_plan(
                    solve_and_check,
                    {self.region: inputs.base_mva},
                    seconds,
                    reserves=reserves,
                    trace=scope,
                    source=source,
                )
            except UncertifiedIntervalPlan as error:
                cause = error.__cause__
                status = cause.status if isinstance(cause, IntervalNoSolution) else "uncertified"
                return error, OptimizationAttempt(
                    budget_seconds=seconds,
                    feasible=False,
                    solver_status=status,
                    budget_exhausted=error.budget_exhausted,
                    reason=str(error),
                )
            secondary_status: _RefinementStatus | None = None
            if energy_first:
                candidate, secondary_status = refine_cost(candidate, deadline)
            result = candidate[0].result
            return (candidate, checks, reserves.copy()), OptimizationAttempt(
                budget_seconds=seconds,
                feasible=True,
                solver_status=result.solver_stop_reason or "unknown",
                objective_cny=result.economic_cost_cny
                if energy_first
                else result.solver_objective_cny,
                relative_gap=result.solver_relative_gap,
                model_lower_bound_cny=result.solver_lower_bound_cny,
                model_digest=model_digest,
                objective_mwh=result.solver_objective_mwh,
                model_lower_bound_mwh=result.solver_lower_bound_mwh,
                forecast_purchased_mwh=result.forecast_purchased_mwh,
                secondary_status=secondary_status,
            )

        quality = None
        if self.quality_policy is None:
            selected, _ = attempt(inputs.solver_seconds)
        else:
            selected, quality = solve_for_quality(attempt, self.quality_policy)
        if isinstance(selected, UncertifiedIntervalPlan):
            if quality is not None:
                raise AssessedIntervalPlanFailure(selected, quality) from selected
            raise selected
        (proposal, evidence), checks, selected_reserves = selected
        bounds = [
            (c.pcc_p_mw, c.pcc_q_mvar)
            for row in evidence
            for c in row
            if c.pcc_p_mw is not None and c.pcc_q_mvar is not None
        ]
        check = forecast_ac_check(
            step, bounds, inputs.min_power_factor if inputs.enforce_power_factor else None
        )
        result = record_pf_recovery(proposal.result, (*checks, check))
        if quality is not None:
            result = result.model_copy(update={"optimization_quality": (quality,)})
        proposal = proposal.model_copy(update={"result": result})
        if on_certified_reserves is not None:
            on_certified_reserves(tuple(selected_reserves[self.region, t] for t in periods))
        return proposal, evidence

    def realize(
        self,
        step: int,
        state: DeviceState,
        inputs: IntervalDispatchInput,
        candidate: IntervalDispatchSolution,
        review: ForecastReview,
        *,
        begin_ac: Callable[[], None] | None = None,
    ) -> SingleEconomicProposal | None:
        periods = range(len(inputs.purchase_price))
        available = {d.id: d.available_mw for d in inputs.renewables}
        resources = self.domain.devices.resources
        p_mw: dict[str, tuple[float, ...]] = {}
        q_mvar: dict[str, tuple[float, ...]] = {}
        energies: dict[str, tuple[float, ...]] = {}
        for r in resources:
            key = r.resource_id
            if r.kind == "storage":
                power = tuple(
                    d - c
                    for d, c in zip(
                        candidate.storage_discharge_mw[key],
                        candidate.storage_charge_mw[key],
                        strict=True,
                    )
                )
            elif r.kind == "svg":
                power = (0.0,) * len(periods)
            else:
                power = candidate.wind_pv_mw[key]
            p_mw[key] = tuple(
                _bounded(
                    value,
                    r.p.low,
                    min(r.p.high, available[key][t]) if key in available else r.p.high,
                    key,
                )
                for t, value in enumerate(power)
            )

            def q_limit(active: float) -> float:
                apparent_limit = sqrt(max(0.0, r.s_mva**2 - active**2))
                return (
                    min(apparent_limit, r.q_over_p * active)
                    if r.q_over_p is not None
                    else apparent_limit
                )

            q_mvar[key] = tuple(
                _bounded(q, max(r.q.low, -q_limit(p)), min(r.q.high, q_limit(p)), key)
                for p, q in zip(p_mw[key], candidate.resource_q_mvar[key], strict=True)
            )
        storage_power = tuple(sum(p_mw[d.id][t] for d in inputs.storage) for t in periods)
        witness = candidate.pq_witness
        if witness is not None and pq_witness_violation(witness) > _TOLERANCE:
            raise ValueError("interval reference P/Q witness does not replay")
        replay = replay_pq_storage(witness, tolerance_mwh=_TOLERANCE) if witness else {}
        throughput = 0.0
        for d in inputs.storage:
            energy = F(d.initial_mwh)
            trajectory = [float(energy)]
            parameters = StorageEnergyParameters(inputs.step_minutes, d.eta_charge, d.eta_discharge)
            for t, power in enumerate(p_mw[d.id]):
                charge, discharge = (
                    candidate.storage_charge_mw[d.id][t],
                    candidate.storage_discharge_mw[d.id][t],
                )
                if not -_TOLERANCE <= min(charge, discharge) <= _TOLERANCE:
                    raise ValueError("simultaneous charging and discharging: " + d.id)
                p = F(power)
                if witness is not None:
                    energy = F(replay[d.id].energy_mwh[t + 1])
                else:
                    energy += linear_storage_energy(p, p, parameters)
                if (
                    abs(float(energy) - candidate.storage_energy_mwh[d.id][t]) > _TOLERANCE
                    or not d.minimum_mwh - _TOLERANCE <= energy <= d.capacity_mwh + _TOLERANCE
                ):
                    raise ValueError("interval PCS energy replay failed: " + d.id)
                trajectory.append(_bounded(float(energy), d.minimum_mwh, d.capacity_mwh, d.id))
            bounds = d.terminal_bounds(inputs.terminal_energy_tolerance_mwh)
            if (
                bounds is not None
                and not bounds[0] - _TOLERANCE <= float(energy) <= bounds[1] + _TOLERANCE
            ):
                raise ValueError("interval PCS terminal energy differs: " + d.id)
            for checkpoint in inputs.storage_checkpoints:
                if checkpoint.storage_id != d.id:
                    continue
                actual = (
                    replay[d.id].minute_energy_mwh[checkpoint.minute]
                    if witness
                    else trajectory[checkpoint.minute // inputs.step_minutes]
                )
                if (
                    not checkpoint.low_mwh - _TOLERANCE
                    <= actual
                    <= checkpoint.high_mwh + _TOLERANCE
                ):
                    raise ValueError("interval PCS energy checkpoint differs: " + d.id)
            energies[d.id] = tuple(trajectory)
            throughput += (
                replay[d.id].throughput_mwh
                if witness
                else inputs.step_minutes / 60 * sum(abs(p) for p in p_mw[d.id])
            )

        grid_p: list[float] = []
        grid_q: list[float] = []
        if begin_ac is not None:
            begin_ac()
        for t in periods:
            p = tuple(p_mw[r.resource_id][t] for r in resources)
            q = tuple(q_mvar[r.resource_id][t] for r in resources)
            box = point_box(
                MultiDeviceState(
                    p_mw=p,
                    q_mvar=q,
                    storage_energy_mwh={d.id: energies[d.id][t] for d in inputs.storage},
                )
            )
            forecast = SingleForecastEnvelope(
                loads=tuple(
                    BoundedBusLoad(bus=b, p_mw=_point(p), q_mvar=_point(q))
                    for b, p, q in zip(
                        inputs.buses,
                        inputs.p_load_mw[t],
                        inputs.q_load_mvar[t],
                        strict=True,
                    )
                ),
                generation=(),
            )
            cert = unified_network_box(self.domain, box, forecast)
            minute = step + inputs.clock.boundary(t)
            try:
                pcc_p, pcc_q = require_ac_certificate(
                    cert,
                    self.region,
                    minute,
                    self.domain.network.pf_min,
                    "independent interval AC witness",
                )
            except (PowerFactorEnvelopeFailure, NetworkEnvelopeFailure) as failure:
                review.reject(
                    t,
                    failure,
                    self.domain.network,
                    base=inputs.base_mva,
                    maximum_p=inputs.pcc_max_mw,
                    minimum_pf=inputs.min_power_factor,
                    model_p=candidate.pcc_p_mw[t],
                    model_q=candidate.pcc_q_mvar[t],
                    loads=(
                        tuple(b.p_mw for b in forecast.loads),
                        tuple(b.q_mvar for b in forecast.loads),
                    ),
                )
                continue
            grid_p.append((pcc_p.low + pcc_p.high) / 2)
            grid_q.append((pcc_q.low + pcc_q.high) / 2)
        if len(grid_p) != len(periods):
            return None
        actual_p, actual_q = tuple(grid_p), tuple(grid_q)
        cost = (
            sum(
                inputs.clock.duration(t) / 60 * actual_p[t] * inputs.purchase_price[t]
                for t in periods
            )
            + inputs.storage_throughput_price * throughput
        )
        deviation = max(
            hypot(p - cp, q - cq)
            for p, q, cp, cq in zip(
                actual_p,
                actual_q,
                candidate.pcc_p_mw,
                candidate.pcc_q_mvar,
                strict=True,
            )
        )
        return SingleEconomicProposal(
            start_step=step,
            initial=state,
            command=TubeCommand(
                p_mw=tuple(p_mw[r.resource_id][0] for r in resources),
                q_mvar=tuple(q_mvar[r.resource_id][0] for r in resources),
            ),
            target_p_mw=actual_p[0] if inputs.pcc_target is None else inputs.pcc_target.p_mw,
            target_q_mvar=actual_q[0] if inputs.pcc_target is None else inputs.pcc_target.q_mvar,
            target_origin="economic" if inputs.pcc_target is None else "external",
            pq_witness=witness,
            result=RegionalExecution(
                region=self.region,
                status="passed",
                solver_stop_reason=candidate.status,
                solver_relative_gap=(
                    candidate.relative_gap
                    # A regional PQ witness establishes a trajectory, not a global bound.
                    if candidate.status != "distributed_feasible" and (
                        candidate.objective_mwh is not None
                        or candidate.objective_lower_bound_cny is not None
                        or witness
                    )
                    else None
                ),
                solver_objective_cny=(
                    candidate.objective_cny
                    if candidate.objective_mwh is None
                    and (candidate.objective_lower_bound_cny is not None or witness)
                    else None
                ),
                solver_lower_bound_cny=candidate.objective_lower_bound_cny,
                solver_objective_mwh=candidate.objective_mwh,
                solver_lower_bound_mwh=candidate.objective_lower_bound_mwh,
                forecast_purchased_mwh=(
                    sum(inputs.clock.duration(t) / 60 * max(0.0, actual_p[t]) for t in periods)
                    if self.domain.economic_objective == "purchased_energy"
                    else None
                ),
                time_minutes=tuple(float(step + inputs.clock.boundary(t)) for t in periods),
                p_mw=actual_p,
                q_mvar=actual_q,
                p_target_mw=tuple(
                    inputs.pcc_target.p_mw
                    if inputs.pcc_target and inputs.pcc_target.applies(t)
                    else actual_p[t]
                    for t in periods
                ),
                q_target_mvar=tuple(
                    inputs.pcc_target.q_mvar
                    if inputs.pcc_target and inputs.pcc_target.applies(t)
                    else actual_q[t]
                    for t in periods
                ),
                storage_power_mw=storage_power,
                resource_p_mw=p_mw,
                resource_q_mvar=q_mvar,
                storage_energy_by_id_mwh=energies,
                economic_cost_cny=cost,
                checks=(
                    ExecutionCheck(
                        code="JOINT_PQ_PLAN" if witness else "INTERVAL_PLAN",
                        label="Device energy and independent interval AC",
                        status="passed",
                        reason=f"Branch-flow/PCC replay deviation {deviation:.3g} MVA",
                    ),
                ),
            ),
        )

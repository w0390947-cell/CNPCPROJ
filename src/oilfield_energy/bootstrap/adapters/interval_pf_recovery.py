"""Share one solver deadline across forecast and numerical certificate re-plans."""

from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from math import acos, isfinite, tan
from time import monotonic
from typing import TypeVar

from pydantic import ValidationError

from oilfield_energy.modules.dispatch.adapters.interval_scip import SCIP_FEASIBILITY_TOLERANCE
from oilfield_energy.modules.dispatch.adapters.interval_trace import IntervalTrace
from oilfield_energy.modules.dispatch.contracts import (
    IntervalNetworkReserve,
    IntervalNoSolution,
    UncertifiedIntervalPlan,
)
from oilfield_energy.modules.power_flow.contracts import (
    NetworkEnvelopeFailure,
    PowerFactorEnvelopeFailure,
)
from oilfield_energy.workflows.cluster_execution.api import ForecastReplan, ReserveKey
from oilfield_energy.workflows.cluster_execution.contracts import ExecutionCheck, RegionalExecution

T = TypeVar("T")
PFHeadroom = Mapping[tuple[str | None, int], float]


@contextmanager
def candidate_ac_span(trace: IntervalTrace) -> Iterator[Callable[[], None]]:
    """Open at the first AC replay, after device checks, and close once per candidate."""
    with ExitStack() as stack:
        started = False

        def begin() -> None:
            nonlocal started
            if not started:
                trace.handoff("misocp", "ac_check", "candidate_plan")
                stack.enter_context(trace.span("ac_check"))
                started = True

        try:
            yield begin
        except (ForecastReplan, PowerFactorEnvelopeFailure, NetworkEnvelopeFailure, UncertifiedIntervalPlan):
            # A completed engineering assessment can reject a candidate.
            # Preserve that decision for the planner without labelling it a runtime error.
            stack.close()
            raise


def interval_headroom(
    margins: PFHeadroom, region: str | None, start: int, step: int, periods: int,
) -> tuple[float, ...]:
    if not margins:
        return ()
    return tuple(margins.get((region, start + t * step), 0.0) for t in range(periods))


def certified_interval_plan(
    solve_and_check: Callable[[PFHeadroom, float], T],
    base_mva: Mapping[str | None, float], seconds: float,
    *, clock: Callable[[], float] = monotonic,
    reserves: dict[ReserveKey, IntervalNetworkReserve] | None = None,
    trace: IntervalTrace = IntervalTrace(), source: str = "rolling",
) -> tuple[T, tuple[ExecutionCheck, ...]]:
    deadline = clock() + seconds
    margins: dict[tuple[str | None, int], float] = {}
    attempts: list[tuple[str, float, float, float]] = []
    forecast_checks: list[ExecutionCheck] = []
    remaining = seconds
    input_source = source
    ac_rejected = False
    while True:
        trace.handoff(input_source, "misocp", "model_inputs")
        try:
            result = solve_and_check(margins, remaining)
        except ForecastReplan as rejection:
            ac_rejected = True
            remaining = deadline - clock()
            if reserves is None or remaining <= 0:
                reason = "规划时间已用尽" if remaining <= 0 else "本次规划无法更新预测余量"
                raise UncertifiedIntervalPlan(
                    f"{rejection}。{reason}，未取得通过逐分钟校核的计划。",
                    budget_exhausted=remaining <= 0,
                ) from rejection
            reserves.update(rejection.reserves)
            input_source = "ac_check"
            pcc_margins = "；".join(
                f"{region or '集群'}时段 {period + 1}，"
                f"受电下限裕量 {r.import_low_mw:.12g} MW，"
                f"正、负无功裕量 {r.pf_positive_mvar:.12g}、{r.pf_negative_mvar:.12g} Mvar"
                for (region, period), r in rejection.reserves.items()
                if r.import_low_mw or r.pf_positive_mvar or r.pf_negative_mvar
            )
            forecast_checks.append(ExecutionCheck(
                code="FORECAST_REPLAN", label="独立交流校核触发整窗重算", status="passed",
                reason=f"{rejection}。调整规划余量，剩余求解时间 {remaining:.6g} s。"
                       + (pcc_margins + "。" if pcc_margins else ""),
            ))
        except PowerFactorEnvelopeFailure as failure:
            slope = tan(acos(failure.minimum))
            excess = failure.q_abs - slope * failure.p_low
            # Translate the solver residual scale from pu and MW/Mvar into
            # Mvar on |Q| - tan(phi) P. Allow for both planning and AC replay.
            scale = SCIP_FEASIBILITY_TOLERANCE * max(1.0, base_mva[failure.region]) * (1 + slope)
            key = (failure.region, failure.minute)
            remaining = deadline - clock()
            if (
                key in margins or failure.p_low <= 0 or slope <= 0
                or not isfinite(excess) or excess > 2 * scale or remaining <= 0
            ):
                raise UncertifiedIntervalPlan(
                    f"{failure}。已重算 {len(attempts)} 次，未取得通过校核的计划。",
                    budget_exhausted=remaining <= 0,
                ) from failure
            headroom = max(0.0, excess) + 2 * scale
            margins[key] = headroom
            input_source = "ac_check"
            attempts.append((str(failure), failure.minimum, headroom, remaining))
        except ValidationError:
            raise
        except ValueError as error:
            if forecast_checks:
                raise UncertifiedIntervalPlan(
                    f"{forecast_checks[-1].reason} 重算未取得通过校核的计划。{error}",
                    ac_assessed=ac_rejected or bool(attempts) or not isinstance(error, IntervalNoSolution),
                    budget_exhausted=isinstance(error, IntervalNoSolution) and error.status == "timelimit",
                ) from error
            if reserves and isinstance(error, IntervalNoSolution) and any(
                row != IntervalNetworkReserve() for row in reserves.values()
            ):
                remaining = deadline - clock()
                if remaining <= 0:
                    raise UncertifiedIntervalPlan(
                        f"预测余量模型未取得计划，规划时间已用尽。{error}",
                        ac_assessed=bool(attempts), budget_exhausted=True,
                    ) from error
                # Projected demand ignores nonlinear changes in losses. A
                # failed search with this reserve does not prove infeasibility.
                reserves.update(dict.fromkeys(reserves, IntervalNetworkReserve()))
                input_source = source
                forecast_checks.append(ExecutionCheck(
                    code="FORECAST_REPLAN", label="按逐分钟交流证据重新搜索", status="passed",
                    reason=f"初始预测余量模型未给出候选计划（{error}）。改用独立校核反馈搜索。",
                ))
                continue
            if not attempts:
                if isinstance(error, (IntervalNoSolution, NetworkEnvelopeFailure)):
                    raise UncertifiedIntervalPlan(
                        str(error), ac_assessed=isinstance(error, NetworkEnvelopeFailure),
                        budget_exhausted=isinstance(error, IntervalNoSolution) and error.status == "timelimit",
                    ) from error
                raise
            raise UncertifiedIntervalPlan(
                f"{attempts[0][0]}。已重算 {len(attempts)} 次，未取得通过校核的计划。重算返回 {error}",
                budget_exhausted=isinstance(error, IntervalNoSolution) and error.status == "timelimit",
            ) from error
        else:
            numerical_checks = tuple(
                ExecutionCheck(
                    code="PF_REPLAN", label="功率因数临界方案重算", status="passed",
                    limit=minimum,
                    reason=f"{diagnosis}。规划预留 {headroom:.12g} Mvar，剩余求解时间 {budget:.6g} s。"
                           "最终方案通过原始交流校核，求解器终止状态仅适用于本次重算模型。",
                )
                for diagnosis, minimum, headroom, budget in attempts
            )
            return result, (*forecast_checks, *numerical_checks)


def record_pf_recovery(plan: RegionalExecution, checks: tuple[ExecutionCheck, ...]) -> RegionalExecution:
    if not checks:
        return plan
    return plan.model_copy(update={"checks": (*plan.checks, *checks)})

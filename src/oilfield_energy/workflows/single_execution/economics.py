"""Reprice the admitted feedback prefix on the same declared forecast basis."""

from fractions import Fraction as F
from math import fsum

from oilfield_energy.modules.control.api import (
    balance_policy_command,
)
from oilfield_energy.modules.dispatch.api import evaluate_economics
from oilfield_energy.modules.power_flow.api import certified_ac_loss_bounds
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.api import (
    execute_tube_command,
    linear_power_means,
    midpoint_state,
    point_box,
)
from oilfield_energy.modules.resources.contracts import (
    TubeBox,
)

from .contracts_unified import UnifiedDomain, UnifiedPlanCertificate
from .network import device_model_at, forecast_at, unified_network_box


def admitted_policy_economics(
    domain: UnifiedDomain, plan: UnifiedPlanCertificate
) -> tuple[float | None, float | None]:
    """Forecast-midpoint cost estimate, not realized cost or a robust cost bound.

    Renewable opportunity is the firm envelope. Extra availability would add
    the same curtailment constant to every same-window candidate. The agreed
    whole-study economic KPI is evaluated separately with its original basis.
    """
    if domain.economic_rates is None or plan.tracking is None:
        return None, None
    from_state = plan.initial
    energy = (
        (from_state.energy_mwh,)
        if isinstance(from_state, TubeBox)
        else tuple(from_state.storage_energy_mwh.values())
    )
    if any(x.low != x.high for x in (*from_state.p_mw, *from_state.q_mvar, *energy)):
        raise ValueError("repricing requires the completed point state")

    state = midpoint_state(from_state)
    prices: list[float] = []
    imports: list[float] = []
    curtailed: list[float] = []
    charge: list[float] = []
    discharge: list[float] = []
    losses: list[float] = []
    storages = tuple(
        i for i, r in enumerate(domain.devices.resources) if r.kind == "storage"
    )
    for offset, policy in enumerate(plan.tracking.policies):
        k = plan.start_step + offset
        f = forecast_at(domain, k)
        loads = tuple(
            b.model_copy(
                update={
                    "p_mw": PowerInterval(
                        low=(b.p_mw.low + b.p_mw.high) / 2,
                        high=(b.p_mw.low + b.p_mw.high) / 2,
                    ),
                    "q_mvar": PowerInterval(
                        low=(b.q_mvar.low + b.q_mvar.high) / 2,
                        high=(b.q_mvar.low + b.q_mvar.high) / 2,
                    ),
                }
            )
            for b in f.loads
        )
        p = float(sum((F(b.p_mw.low) for b in loads), F(0)))
        q = float(sum((F(b.q_mvar.low) for b in loads), F(0)))
        model = device_model_at(domain, k)
        command = balance_policy_command(model, state, policy, p, q)
        before = state
        state = execute_tube_command(model, state, command)
        # Midpoint quadrature for quasi-static AC cost; storage throughput uses
        # the exact signed trajectory areas, including charge/discharge reversal.
        midpoint = before.model_copy(
            update={
                "p_mw": tuple(
                    (a + b) / 2 for a, b in zip(before.p_mw, state.p_mw, strict=True)
                ),
                "q_mvar": tuple(
                    (a + b) / 2
                    for a, b in zip(before.q_mvar, state.q_mvar, strict=True)
                ),
            }
        )
        ac = unified_network_box(
            domain, point_box(midpoint), f.model_copy(update={"loads": loads})
        )
        if not ac.certified or ac.pcc_p_mw is None:
            raise ValueError("adopted-policy forecast repricing has no AC witness")
        lp, _ = certified_ac_loss_bounds(domain.network, ac)
        available = {
            r.resource_id: min(
                r.p.high,
                next(
                    v.minimum_available_mw
                    for v in f.generation
                    if v.resource_id == r.resource_id
                ),
            )
            for r in model.resources
            if r.kind in ("wind", "pv")
        }
        prices.append(domain.economic_prices_cny_per_mwh[k])
        imports.append((ac.pcc_p_mw.low + ac.pcc_p_mw.high) / 2)
        curtailed.append(
            sum(
                max(0, available[r.resource_id] - midpoint.p_mw[i])
                for i, r in enumerate(model.resources)
                if r.resource_id in available
            )
        )
        throughput = tuple(
            linear_power_means(F(before.p_mw[i]), F(state.p_mw[i])) for i in storages
        )
        charge.append(float(sum((c for _, c in throughput), F(0))))
        discharge.append(float(sum((d for d, _ in throughput), F(0))))
        losses.append((lp.low + lp.high) / 2)
    hours = domain.devices.step_minutes / 60
    cost = evaluate_economics(
        price_cny_per_mwh=prices,
        import_mw=imports,
        curtailed_mw=curtailed,
        charge_mw=charge,
        discharge_mw=discharge,
        loss_mw=losses,
        dt_hours=hours,
        rates=domain.economic_rates,
    ).economic_cost_cny
    return cost, hours * fsum(max(0.0, value) for value in imports)

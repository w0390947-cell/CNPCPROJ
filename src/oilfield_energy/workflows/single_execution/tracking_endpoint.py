"""Certify a minute-end PCC tracking band for one causal feedback policy."""

from fractions import Fraction as F

from oilfield_energy.kernel.enclosures import lower, upper
from oilfield_energy.modules.control.api import certify_balance_policy
from oilfield_energy.modules.control.contracts import (
    BalancePolicy,
    MultiDevicePolicyTransition,
    PolicyTransition,
)
from oilfield_energy.modules.power_flow.api import (
    certified_ac_loss_bounds,
    refine_ac_balance_certificate,
)
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.contracts import (
    DeviceBox,
    TubeCommand,
    DeviceModel,
    MultiDeviceBox,
)

from .contracts_unified import SingleForecastEnvelope, UnifiedDomain
from .load_dynamics import bus_changes, endpoint_forecast
from .network import forecast_at, unified_network_box


def _net_bounds(
    setpoint: float | None,
    error: float,
    outputs: tuple[PowerInterval, ...],
    load: PowerInterval,
    change_low: F,
    change_high: F,
) -> tuple[F, F]:
    if setpoint is None:
        return (
            F(load.low) + change_low - sum((F(x.high) for x in outputs), F(0)),
            F(load.high) + change_high - sum((F(x.low) for x in outputs), F(0)),
        )
    return F(setpoint) + change_low - F(error), F(setpoint) + change_high + F(error)


def reference_losses(
    domain: UnifiedDomain,
    box: DeviceBox,
    forecast: SingleForecastEnvelope,
) -> tuple[float, float]:
    """Use the certified scale of network losses to seed allocation."""
    if isinstance(box, MultiDeviceBox):
        ac = unified_network_box(domain, box, forecast)
        if ac.certified:
            p, q = certified_ac_loss_bounds(domain.network, ac)
            return (p.low + p.high) / 2, (q.low + q.high) / 2
    return 0.025, 0.04


def certify_balance_endpoint(
    domain: UnifiedDomain,
    k: int,
    model: DeviceModel,
    box: DeviceBox,
    base: TubeCommand,
    pw: tuple[float, ...],
    qw: tuple[float, ...],
    total_p: PowerInterval,
    total_q: PowerInterval,
    target: tuple[float, float],
) -> tuple[
    BalancePolicy,
    PolicyTransition | MultiDevicePolicyTransition,
    PowerInterval,
    PowerInterval,
]:
    moving = domain.research.within_step_disturbance == "bounded_load_change"
    changes = bus_changes(domain, k) if moving else ()
    zero = F(0)
    dp_lo = sum((F(b.p_mw.low) for b in changes), zero)
    dp_hi = sum((F(b.p_mw.high) for b in changes), zero)
    dq_lo = sum((F(b.q_mvar.low) for b in changes), zero)
    dq_hi = sum((F(b.q_mvar.high) for b in changes), zero)
    # The feedback still reads L_start. Subtract the predicted load
    # increment from its net-demand setpoint to target L_end.
    feedforward = (float((dp_lo + dp_hi) / 2), float((dq_lo + dq_hi) / 2))
    loss_offsets = reference_losses(domain, box, forecast_at(domain, k))
    offsets = feedforward if moving else loss_offsets
    # If a scheduled load step would saturate a regulator, try partial
    # compensation. The same full disturbance still enters every proof.
    fallback = iter(
        [(feedforward[0] * weight, feedforward[1] * weight) for weight in (0.5, 0.0)]
        if moving and any(feedforward)
        else ()
    )
    end_forecast = endpoint_forecast(domain, k, forecast_at(domain, k))
    best = None
    best_error = float("inf")
    for _ in range(5):
        try:
            policy = BalancePolicy(
                base=base,
                p_participation=pw if any(pw) else (),
                q_participation=qw if any(qw) else (),
                net_p_mw=target[0] - offsets[0] if any(pw) else None,
                net_q_mvar=target[1] - offsets[1] if any(qw) else None,
            )
            transition = certify_balance_policy(model, box, policy, total_p, total_q)
            ac = unified_network_box(
                domain,
                transition.endpoint,
                end_forecast,
            )
            p_lo, p_hi = _net_bounds(
                policy.net_p_mw,
                transition.balance_p_error_mw,
                transition.endpoint.p_mw,
                total_p,
                dp_lo,
                dp_hi,
            )
            q_lo, q_hi = _net_bounds(
                policy.net_q_mvar,
                transition.balance_q_error_mvar,
                transition.endpoint.q_mvar,
                total_q,
                dq_lo,
                dq_hi,
            )
            ac = refine_ac_balance_certificate(
                domain.network,
                ac,
                PowerInterval(low=lower(p_lo), high=upper(p_hi)),
                PowerInterval(low=lower(q_lo), high=upper(q_hi)),
            )
            if not ac.certified:
                raise ValueError("tracking endpoint AC certificate: " + ac.reason)
            lp, lq = certified_ac_loss_bounds(domain.network, ac)
            ep = PowerInterval(
                low=lower(p_lo + F(lp.low)), high=upper(p_hi + F(lp.high))
            )
            eq = PowerInterval(
                low=lower(q_lo + F(lq.low)), high=upper(q_hi + F(lq.high))
            )
        except ValueError:
            if best is not None:
                break
            alternative = next(fallback, None)
            if alternative is None:
                if not isinstance(box, MultiDeviceBox):
                    raise
                break
            offsets = alternative
            continue
        error = max(
            max(abs(ep.low - target[0]), abs(ep.high - target[0])) / domain.p_band_mw,
            max(abs(eq.low - target[1]), abs(eq.high - target[1])) / domain.q_band_mvar,
        )
        if (
            max(abs(ep.low - target[0]), abs(ep.high - target[0])) <= domain.p_band_mw
            and max(abs(eq.low - target[1]), abs(eq.high - target[1]))
            <= domain.q_band_mvar
            and error < best_error
        ):
            best, best_error = (policy, transition, ep, eq), error
        if best is not None and not moving:
            break
        revised = (
            feedforward[0] + (lp.low + lp.high) / 2,
            feedforward[1] + (lq.low + lq.high) / 2,
        )
        if revised == offsets:
            break
        offsets = revised
    if best is None and isinstance(box, MultiDeviceBox):
        # Saturated or absent actuators may still satisfy the full band under
        # the declared load envelope without an adjustable residual channel.
        policy = BalancePolicy(base=base)
        transition = certify_balance_policy(model, box, policy, total_p, total_q)
        ac = unified_network_box(domain, transition.endpoint, end_forecast)
        p, q = ac.pcc_p_mw, ac.pcc_q_mvar
        if (
            ac.certified
            and p is not None
            and q is not None
            and max(abs(p.low - target[0]), abs(p.high - target[0])) <= domain.p_band_mw
            and max(abs(q.low - target[1]), abs(q.high - target[1]))
            <= domain.q_band_mvar
        ):
            return policy, transition, p, q
    if best is None:
        raise ValueError(
            "endpoint load change and AC losses exceed requested tracking bands"
            if moving
            else "loss enclosure cannot certify the requested tracking bands"
        )
    return best

# pyright: strict
"""Causal storage references; physical integration belongs to resources."""

from fractions import Fraction as F

from oilfield_energy.modules.resources.api import linear_storage_energy
from oilfield_energy.modules.resources.contracts import DeviceModel, TubeDeviceModel, TubeState
from oilfield_energy.workflows.baseline_study.api import single_storage_model
from oilfield_energy.workflows.baseline_study.contracts import Frame, StudyInput
from oilfield_energy.workflows.cluster_execution.api import cluster_model_at


def storage_axis(model: DeviceModel) -> int:
    return next(i for i, resource in enumerate(model.resources) if resource.kind == "storage")


def energy_after_braking(model: TubeDeviceModel, state: TubeState) -> float:
    """Energy after a one-minute linear stop; reachability is checked separately."""
    p = state.p_mw[storage_axis(model)]
    return state.energy_mwh + float(linear_storage_energy(F(p), F(0), model))


def recovery_reference(
    study: StudyInput,
    frame: Frame,
    targets: tuple[float, ...],
    *,
    reverse: bool = False,
) -> tuple[float, ...]:
    models = tuple(
        single_storage_model(cluster_model_at(r, frame.minute)) for r in study.domain.regions
    )
    deficits = tuple(
        max(0.0, (s.energy_mwh - t) if reverse else (t - s.energy_mwh))
        for t, s in zip(targets, frame.states, strict=True)
    )
    duration = max(
        d
        / (
            m.resources[storage_axis(m)].p.high / m.eta_discharge
            if reverse
            else -m.resources[storage_axis(m)].p.low * m.eta_charge
        )
        for d, m in zip(deficits, models, strict=True)
    )
    powers: list[float] = []
    for model, state, target, deficit in zip(models, frame.states, targets, deficits, strict=True):
        axis = storage_axis(model)
        resource = model.resources[axis]
        desired = (
            (
                deficit * model.eta_discharge / duration
                if reverse
                else -deficit / (model.eta_charge * duration)
            )
            if duration
            else 0.0
        )

        # Solve a two-segment reference near the target: current -> endpoint -> 0.
        # No clipping of actual energy and no claim that the network admits it.
        def stopped_energy(endpoint: float) -> float:
            return state.energy_mwh + float(
                linear_storage_energy(F(state.p_mw[axis]), F(endpoint), model)
                + linear_storage_energy(F(endpoint), F(0), model)
            )

        lo, hi = resource.p.low, resource.p.high
        if stopped_energy(lo) >= target >= stopped_energy(hi):
            for _ in range(64):
                mid = (lo + hi) / 2
                if stopped_energy(mid) > target:
                    lo = mid
                else:
                    hi = mid
            stopping = (lo + hi) / 2
            desired = (
                (min(desired, stopping) if reverse else max(desired, stopping))
                if deficit > 0
                else stopping
            )
        powers.append(desired)
    return tuple(powers)

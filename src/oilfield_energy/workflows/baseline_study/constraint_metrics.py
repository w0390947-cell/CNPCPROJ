# pyright: strict
"""Signed residuals of recorded actual states against the authoritative model limits."""

from math import hypot, sqrt
from fractions import Fraction
from oilfield_energy.modules.resources.api import linear_storage_energy
from oilfield_energy.workflows.cluster_execution.api import cluster_model_at
from .contracts import StudyInput, StudyResult, ObjectSample, PhysicalStep
from .contracts_assessment import ConstraintMarginSummary

# Units and physical observation tolerances match plant.py; PF residuals are MW,
# not dimensionless differences of power factors near zero active power.
SPECS = {
    "voltage": ("pu", 1e-6),
    "branch_sending": ("MVA", 1e-6),
    "branch_receiving": ("MVA", 1e-6),
    "regional_pcc": ("MW", 1e-6),
    "regional_pf": ("MW", 1e-6),
    "cluster_import": ("MW", 1e-6),
    "cluster_pf": ("MW", 1e-6),
    "energy": ("MWh", 1e-9),
    "device_p": ("MW", 0.0),
    "device_q": ("Mvar", 0.0),
    "device_s": ("MVA", 0.0),
    "device_q_over_p": ("Mvar", 0.0),
    "active_ramp": ("MW/min", 1e-9),
    "aggregate_q_ramp": ("Mvar/min", 1e-9),
}


def sample_margins(
    study: StudyInput, minute: int, sample: ObjectSample
) -> dict[str, tuple[tuple[float, str], ...]]:
    values: dict[str, list[tuple[float, str]]] = {k: [] for k in SPECS}

    def put(key: str, value: float, entity: str) -> None:
        values[key].append((value, entity))

    p = q = 0.0
    for region, state, network in zip(
        study.domain.regions, sample.states, sample.networks, strict=True
    ):
        model = cluster_model_at(region, minute)
        identity = region.region
        put(
            "energy",
            min(
                state.energy_mwh - model.energy_mwh.low,
                model.energy_mwh.high - state.energy_mwh,
            ),
            identity,
        )
        for resource, active, reactive in zip(
            model.resources, state.p_mw, state.q_mvar, strict=True
        ):
            key = identity + ":" + resource.resource_id
            put("device_p", min(active - resource.p.low, resource.p.high - active), key)
            put(
                "device_q",
                min(reactive - resource.q.low, resource.q.high - reactive),
                key,
            )
            put("device_s", resource.s_mva - hypot(active, reactive), key)
            if resource.q_over_p is not None:
                put(
                    "device_q_over_p",
                    resource.q_over_p * max(0.0, active) - abs(reactive),
                    key,
                )
        if network is None:
            continue
        limits = region.network
        for bus, voltage in zip(limits.buses, network.voltage_pu, strict=True):
            put(
                "voltage",
                min(voltage - limits.voltage_min_pu, limits.voltage_max_pu - voltage),
                identity + ":" + bus,
            )
        for i, (line, sending, receiving) in enumerate(
            zip(
                limits.branches, network.sending_mva, network.receiving_mva, strict=True
            )
        ):
            put("branch_sending", line.rating_mva - sending, f"{identity}:branch-{i}")
            put(
                "branch_receiving",
                line.rating_mva - receiving,
                f"{identity}:branch-{i}",
            )
        put(
            "regional_pcc",
            min(
                network.pcc_p_mw - limits.pcc_min_mw,
                limits.pcc_max_mw - network.pcc_p_mw,
            ),
            identity,
        )
        put(
            "regional_pf",
            max(0.0, network.pcc_p_mw) * sqrt(1 - limits.pf_min**2)
            - abs(network.pcc_q_mvar) * limits.pf_min,
            identity,
        )
        p += network.pcc_p_mw
        q += network.pcc_q_mvar
    if all(n is not None for n in sample.networks):
        put("cluster_import", min(p, study.domain.import_limit_mw - p), "cluster")
        put(
            "cluster_pf",
            max(0.0, p) * sqrt(1 - study.domain.pf_target**2)
            - abs(q) * study.domain.pf_target,
            "cluster",
        )
    return {k: tuple(v) for k, v in values.items()}


def constraint_margins(
    study: StudyInput, result: StudyResult
) -> tuple[ConstraintMarginSummary, ...]:
    return physical_constraint_margins(study, result.steps)


def physical_constraint_margins(
    study: StudyInput, steps: tuple[PhysicalStep, ...]
) -> tuple[ConstraintMarginSummary, ...]:
    readings: dict[str, list[tuple[float, str, float]]] = {k: [] for k in SPECS}
    missing = {k: 0 for k in SPECS}
    unknown_seconds = {k: 0.0 for k in SPECS}
    violated_seconds = {k: 0.0 for k in SPECS}
    observations = {k: 0 for k in SPECS}
    network_keys = {
        "voltage",
        "branch_sending",
        "branch_receiving",
        "regional_pcc",
        "regional_pf",
        "cluster_import",
        "cluster_pf",
    }
    transitions = {"active_ramp", "aggregate_q_ramp"}
    inapplicable = set[str]()
    if not any(r.network.branches for r in study.domain.regions):
        inapplicable.update(("branch_sending", "branch_receiving"))
    if not any(
        x.q_over_p is not None
        for r in study.domain.regions
        for x in r.devices.resources
    ):
        inapplicable.add("device_q_over_p")

    def record(
        key: str,
        values: tuple[tuple[float, str], ...],
        time: float,
        weight: float,
        unknown: bool,
    ) -> None:
        if key in inapplicable:
            return
        if values:
            value, entity = min(values)
            readings[key].append((value, entity, time))
            observations[key] += 1
            if value < -SPECS[key][1]:
                violated_seconds[key] += weight
        if unknown or not values:
            missing[key] += 1
            unknown_seconds[key] += weight

    for step in steps:
        expected = tuple(range(0, 61, study.settings.sampling_seconds))
        available = {s.second: s for s in step.samples}
        if len(available) != len(step.samples) or any(
            k not in expected for k in available
        ):
            raise ValueError("actual margin observation clock differs")
        for second in expected:
            sample = available.get(second)
            weight = study.settings.sampling_seconds * (0.5 if second in (0, 60) else 1)
            values = sample_margins(study, step.minute, sample) if sample else {}
            for key in SPECS.keys() - transitions:
                record(
                    key,
                    values.get(key, ()),
                    step.minute + second / 60,
                    weight,
                    sample is None
                    or (
                        key in network_keys and any(n is None for n in sample.networks)
                    ),
                )
        active: list[tuple[float, str]] = []
        reactive: list[tuple[float, str]] = []
        for region, before, after in zip(
            study.domain.regions, step.before, step.after, strict=True
        ):
            model = cluster_model_at(region, step.minute)
            active.extend(
                (x.ramp_p_mw - abs(b - a), region.region + ":" + x.resource_id)
                for x, a, b in zip(
                    model.resources, before.p_mw, after.p_mw, strict=True
                )
            )
            reactive.append(
                (
                    model.aggregate_q_ramp_mvar
                    - sum(
                        abs(b - a)
                        for a, b in zip(before.q_mvar, after.q_mvar, strict=True)
                    ),
                    region.region,
                )
            )
        record("active_ramp", tuple(active), step.minute + 1, 60, False)
        record("aggregate_q_ramp", tuple(reactive), step.minute + 1, 60, False)
    summaries: list[ConstraintMarginSummary] = []
    for key, (unit, tolerance) in SPECS.items():
        worst = min(readings[key]) if readings[key] else None
        summaries.append(
            ConstraintMarginSummary(
                constraint=key,
                unit=unit,
                tolerance=tolerance,
                minimum=worst[0] if worst else None,
                worst_entity=worst[1] if worst else None,
                worst_minute=worst[2] if worst else None,
                maximum_violation=max(0.0, -worst[0]) if worst else None,
                sampled_violation_seconds=violated_seconds[key],
                unknown_seconds=unknown_seconds[key],
                observed_samples=observations[key],
                unknown_samples=missing[key],
                scope="minute_transition"
                if key in transitions
                else "sampled_actual; duration_trapezoidal_not_continuous_proof",
            )
        )
    return tuple(summaries)


def linear_energy_margin(
    study: StudyInput, result: StudyResult
) -> ConstraintMarginSummary:
    """Exact critical points under the declared linear-power object only."""
    values: list[tuple[float, float, str]] = []
    for step in result.steps:
        for region, before, after in zip(
            study.domain.regions, step.before, step.after, strict=True
        ):
            model = cluster_model_at(region, step.minute)
            i = next(i for i, r in enumerate(model.resources) if r.kind == "storage")
            a, b = Fraction(before.p_mw[i]), Fraction(after.p_mw[i])
            times = [Fraction(0), Fraction(1)]
            if a * b < 0:
                times.append(-a / (b - a))
            for t in times:
                energy = before.energy_mwh + float(
                    t * linear_storage_energy(a, a + t * (b - a), model)
                )
                margin = min(
                    energy - model.energy_mwh.low, model.energy_mwh.high - energy
                )
                values.append((margin, step.minute + float(t), region.region))
    worst = min(values)
    return ConstraintMarginSummary(
        constraint="energy_linear_extrema",
        unit="MWh",
        tolerance=1e-9,
        minimum=worst[0],
        worst_minute=worst[1],
        worst_entity=worst[2],
        maximum_violation=max(0.0, -worst[0]),
        sampled_violation_seconds=None,
        unknown_seconds=0,
        observed_samples=len(values),
        unknown_samples=0,
        scope="declared_linear_energy_extrema; duration_not_computed",
    )

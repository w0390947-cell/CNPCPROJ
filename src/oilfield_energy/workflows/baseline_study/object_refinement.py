# pyright: strict
"""Freeze executed commands and compare independent integrations at 1/0.5/0.1 s."""

from hashlib import sha256
import json
from math import isfinite
from oilfield_energy.modules.resources.contracts import ValidationObjectSettings
from .contracts import StudyInput, StudyResult, Frame, StepResult
from .contracts_refinement import ObjectRefinementResult, RefinementComparison
from .independent_object import IndependentObject


def verify_object_refinement(
    study: StudyInput,
    result: StudyResult,
    settings: ValidationObjectSettings,
    *,
    integration_seconds: tuple[float, ...] = (1, 0.5, 0.1),
    power_tolerance_mw: float = 1e-6,
    energy_tolerance_mwh: float = 1e-8,
    voltage_tolerance_pu: float = 1e-7,
    reactive_tolerance_mvar: float = 1e-6,
    apparent_tolerance_mva: float = 1e-6,
) -> ObjectRefinementResult:
    identity = sha256(study.model_dump_json().encode()).hexdigest()
    if result.input_sha256 != identity or len(result.steps) != len(study.observations):
        raise ValueError(
            "refinement requires a complete trace with matching input identity"
        )
    if any(
        s.decision.command is None or s.minute != i for i, s in enumerate(result.steps)
    ):
        raise ValueError(
            "refinement requires the actually executed command at each minute"
        )
    if (
        len(integration_seconds) < 2
        or tuple(sorted(set(integration_seconds), reverse=True)) != integration_seconds
        or any(not isfinite(x) or not 0 < x <= 1 for x in integration_seconds)
    ):
        raise ValueError(
            "strictly decreasing positive integration steps at most 1 s required"
        )
    if any(
        not isfinite(x) or x <= 0
        for x in (
            power_tolerance_mw,
            energy_tolerance_mwh,
            voltage_tolerance_pu,
            reactive_tolerance_mvar,
            apparent_tolerance_mva,
        )
    ):
        raise ValueError("finite positive physical tolerances required")
    traces: list[tuple[StepResult, ...]] = []
    observed_study = study.model_copy(
        update={"settings": study.settings.model_copy(update={"sampling_seconds": 1})}
    )
    for resolution in integration_seconds:
        object_model = IndependentObject(
            settings.model_copy(update={"integration_seconds": resolution})
        )
        states = tuple(r.initial for r in study.domain.regions)
        rows: list[StepResult] = []
        for minute, old in enumerate(result.steps):
            row = object_model(
                observed_study,
                Frame(
                    minute=minute,
                    states=states,
                    tasks=(),
                    observed=study.observations[minute],
                ),
                old.decision,
            )
            rows.append(row)
            states = row.after
        traces.append(tuple(rows))
    comparisons: list[RefinementComparison] = []
    for coarse, fine, step_a, step_b in zip(
        traces[:-1],
        traces[1:],
        integration_seconds[:-1],
        integration_seconds[1:],
        strict=True,
    ):
        p_error = q_error = e_error = v_error = s_error = 0.0
        missing = 0
        for a, b in zip(coarse, fine, strict=True):
            for x, y in zip(a.samples, b.samples, strict=True):
                if x.second != y.second:
                    raise ValueError("independent observation clocks differ")
                for sx, sy in zip(x.states, y.states, strict=True):
                    p_error = max(
                        p_error,
                        max(abs(u - v) for u, v in zip(sx.p_mw, sy.p_mw, strict=True)),
                    )
                    q_error = max(
                        q_error,
                        max(
                            abs(u - v)
                            for u, v in zip(sx.q_mvar, sy.q_mvar, strict=True)
                        ),
                    )
                    e_error = max(e_error, abs(sx.energy_mwh - sy.energy_mwh))
                for nx, ny in zip(x.networks, y.networks, strict=True):
                    if nx is None or ny is None:
                        missing += 1
                    else:
                        v_error = max(
                            v_error,
                            max(
                                abs(u - v)
                                for u, v in zip(
                                    nx.voltage_pu, ny.voltage_pu, strict=True
                                )
                            ),
                        )
                        p_error = max(p_error, abs(nx.pcc_p_mw - ny.pcc_p_mw))
                        q_error = max(q_error, abs(nx.pcc_q_mvar - ny.pcc_q_mvar))
                        s_error = max(
                            s_error,
                            max(
                                (
                                    abs(u - v)
                                    for u, v in zip(
                                        (*nx.sending_mva, *nx.receiving_mva),
                                        (*ny.sending_mva, *ny.receiving_mva),
                                        strict=True,
                                    )
                                ),
                                default=0.0,
                            ),
                        )
        comparisons.append(
            RefinementComparison(
                coarse_seconds=step_a,
                fine_seconds=step_b,
                maximum_p_error_mw=p_error,
                maximum_q_error_mvar=q_error,
                maximum_energy_error_mwh=e_error,
                maximum_voltage_error_pu=v_error,
                maximum_branch_error_mva=s_error,
                missing_network_observations=missing,
                within_tolerances=missing == 0
                and p_error <= power_tolerance_mw
                and q_error <= reactive_tolerance_mvar
                and s_error <= apparent_tolerance_mva
                and e_error <= energy_tolerance_mwh
                and v_error <= voltage_tolerance_pu,
            )
        )
    commands = [
        [u.model_dump(mode="json") for u in s.decision.command or ()]
        for s in result.steps
    ]
    return ObjectRefinementResult(
        input_sha256=identity,
        commands_sha256=sha256(
            json.dumps(commands, sort_keys=True, allow_nan=False).encode()
        ).hexdigest(),
        object_settings=settings,
        integration_seconds=integration_seconds,
        power_tolerance_mw=power_tolerance_mw,
        energy_tolerance_mwh=energy_tolerance_mwh,
        voltage_tolerance_pu=voltage_tolerance_pu,
        comparisons=tuple(comparisons),
        converged=all(c.within_tolerances for c in comparisons),
        sampled_violating_minutes=tuple(
            sum(bool(s.violations) for s in rows) for rows in traces
        ),
        reactive_tolerance_mvar=reactive_tolerance_mvar,
        apparent_tolerance_mva=apparent_tolerance_mva,
    )

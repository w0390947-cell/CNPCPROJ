# pyright: strict
"""Frozen recipe matrices. Enumeration never prepares or runs an experiment."""

from typing import get_args

from oilfield_energy.modules.resources.contracts import ValidationObjectSettings

from .catalog import experiment_catalog, service_scenario
from .contracts_catalog import ScenarioSpec, ServiceFamily
from .contracts_preparation import PaperPreparation
from .scenarios import recovery_scan


def paper_recovery_matrix() -> tuple[PaperPreparation, ...]:
    """E2's 5 deadlines × 5 amplitudes × 30 seeds × 2 networks, including failures."""
    return tuple(
        PaperPreparation(
            scenario=ScenarioSpec(
                case_id=f"E2-grid-{network}-d{deadline}-r{scale:g}",
                experiment="E2",
                execution_minutes=60,
                source_minutes=300,
                deadline_minute=deadline,
                branch_limit_mva=2.5 if network == "restricted" else None,
                cluster_limit_mw=20 if network == "restricted" else None,
            ),
            seed=seed,
            reserve_scale=scale,
            random_family=2,
            source_model="packaged-day-v1",
        )
        for network in ("original", "restricted")
        for deadline, scale, seed in recovery_scan()
    )


def paper_normal_reference(seed: int = 10001) -> PaperPreparation:
    """Optional normal-case recipe, also reused explicitly by E8/R1.

    Its historical case ID is retained for input compatibility; this is not a
    required E1 comparison or a reproduction of the old production controller.
    """
    return PaperPreparation(
        scenario=next(c for c in experiment_catalog() if c.case_id == "E1-normal-60"),
        seed=seed,
        random_family=1,
        source_model="packaged-day-v1",
    )


def paper_main_cases(seed: int = 10001) -> tuple[PaperPreparation, ...]:
    """Required E1–E4 settings; optional historical normal case is excluded."""
    rows = [
        PaperPreparation(
            scenario=c,
            seed=seed,
            random_family=int(c.experiment[1:]),
            source_model="packaged-day-v1",
        )
        for c in experiment_catalog()
        if c.experiment != "E5" and c.case_id != "E1-normal-60"
    ]
    rows.append(
        PaperPreparation(
            scenario=ScenarioSpec(
                case_id="E1-daily-24h",
                experiment="E1",
                execution_minutes=1440,
                source_minutes=1680,
                low_energy=False,
            ),
            seed=seed,
            random_family=1,
        )
    )
    base = next(r for r in rows if r.scenario.case_id == "E2-low-original")
    rows.extend(
        base.model_copy(
            update={
                "initial_energy_fraction": fraction,
                "scenario": base.scenario.model_copy(
                    update={"case_id": f"E2-energy-{fraction:g}"}
                ),
            }
        )
        for fraction in (0.0, 0.05, 0.15, 0.5)
    )
    return tuple(rows)


def paper_service_matrix(seed: int = 10001) -> tuple[PaperPreparation, ...]:
    """Five causal waveforms × two regional signs × fixed second-call clocks."""
    return tuple(
        PaperPreparation(
            scenario=service_scenario(family, second).model_copy(
                update={
                    "case_id": f"E5-{family}-{'opposite' if opposite else 'same'}-second{second}"
                }
            ),
            seed=seed,
            random_family=5,
            source_model="packaged-day-v1",
            request_family=family,
            opposite_requests=opposite,
            second_request_minute=second,
        )
        for family in get_args(ServiceFamily)
        for opposite in (False, True)
        for second in (None, 20, 60, 100)
    )


def paper_ablation_matrix(seed: int = 10001) -> tuple[PaperPreparation, ...]:
    """Common E2/E3 inputs, including controls and each independently removed part."""
    base = tuple(
        r
        for r in paper_main_cases(seed)
        if r.scenario.case_id
        in ("E2-low-original", "E2-low-restricted", "E3-d17", "E3-d15-added")
    )
    return tuple(
        PaperPreparation.model_validate(
            r.model_dump()
            | {
                "profile": profile,
                "coordination_ablation": ablation,
                "random_family": 6,
            }
        )
        for r in base
        for profile, ablation in (
            ("full", "full"),
            ("A1", "full"),
            ("A2-E", "full"),
            ("A2-N", "full"),
            ("A2-EN", "full"),
            ("full", "A3"),
            ("full", "A4"),
        )
    )


def paper_independent_objects() -> tuple[ValidationObjectSettings, ...]:
    """One reproduction and the predeclared 4 × 4 × 2 sensitivity factorial.

    Continuous objects are outside the certified discrete dynamics, including
    the nominal time constant. Refinement to 0.5/0.1 s is a separate paired check.
    """
    return (ValidationObjectSettings(),) + tuple(
        ValidationObjectSettings(
            model="continuous-zoh-rk4-v1",
            time_constant_multiplier=multiplier,
            command_delay_seconds=delay,
            eta_charge=eta,
            eta_discharge=eta,
        )
        for multiplier in (0.8, 1.0, 1.2, 1.5)
        for delay in (0, 1, 5, 10)
        for eta in (0.95, 0.93)
    )


def paper_budget_matrix(seed: int = 10001) -> tuple[PaperPreparation, ...]:
    """E8 quality/discard configurations, explicitly not asynchronous execution."""
    base = (paper_normal_reference(seed),) + tuple(
        r for r in paper_main_cases(seed) if r.scenario.case_id == "E2-low-original"
    )
    return tuple(
        PaperPreparation.model_validate(
            r.model_dump()
            | {
                "random_family": 8,
                "region_copies": copies,
                "heterogeneity_seed": 70001,
                "storage_prefix_strategy": "axis-star",
                "decision_budget_seconds": budget,
                "execution_mode": "quality" if budget == 3600 else "deadline_discard",
                "scenario": r.scenario.model_copy(
                    update={
                        "case_id": f"E8-{r.scenario.case_id}-M{copies * 3}-budget{budget}"
                    }
                ).model_dump(),
            }
        )
        for r in base
        for copies in (1, 2, 4, 8)
        for budget in (3600, 1, 5, 15, 30, 45)
    )

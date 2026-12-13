# pyright: strict
"""Executable computation configurations; legacy discard matrix remains historical."""

from oilfield_energy.workflows.baseline_study.api import (
    paper_main_cases,
    paper_normal_reference,
)
from oilfield_energy.workflows.baseline_study.contracts import Method, PaperPreparation

from .contracts import (
    AsyncSettings,
    BudgetWindow,
    ComputationCase,
    LaunchMode,
    ReferenceComputationCase,
)

LAUNCHES: tuple[LaunchMode, ...] = ("cold_process", "resident_cold", "resident_warm")
METHODS: tuple[Method, ...] = ("P-common", "B1-common", "B2-common", "B3-common")


def reference_computation_matrix(
    seed: int = 10001,
) -> tuple[ReferenceComputationCase, ...]:
    base = paper_normal_reference(seed)
    return tuple(
        ReferenceComputationCase(
            label=f"E8-R1-ADMM-M{copies * 3}-{launch}",
            preparation=base.model_copy(
                update={
                    "region_copies": copies,
                    "heterogeneity_seed": 70001,
                    "storage_prefix_strategy": "axis-star",
                    "random_family": 8,
                }
            ),
            launch_mode=launch,
        )
        for copies in (1, 2, 4, 8)
        for launch in LAUNCHES
    )


def computation_matrix(family: str, seed: int = 10001) -> tuple[ComputationCase, ...]:
    if family not in ("E4", "E8"):
        raise ValueError("computation family must be E4 or E8")
    base = paper_main_cases(seed)
    rows: list[ComputationCase] = []

    def append(
        preparation: PaperPreparation, settings: AsyncSettings, suffix: str
    ) -> None:
        for mode in LAUNCHES:
            for method in METHODS:
                rows.append(
                    ComputationCase(
                        label=f"{family}-{suffix}-{mode}-{method}",
                        preparation=preparation,
                        settings=settings.model_copy(update={"launch_mode": mode}),
                        method=method,
                        purpose="E4" if family == "E4" else "E8",
                    )
                )

    if family == "E8":
        # Independent computation study: preserve both reference workloads even
        # though the historical normal case is no longer a required E1 run.
        for case in (paper_normal_reference(seed), *base):
            if case.scenario.case_id not in ("E1-normal-60", "E2-low-original"):
                continue
            for copies in (1, 2, 4, 8):
                for seconds in (3600, 1, 5, 15, 30, 45):
                    preparation = case.model_copy(
                        update={
                            "region_copies": copies,
                            "heterogeneity_seed": 70001,
                            "storage_prefix_strategy": "axis-star",
                            "random_family": 8,
                            "decision_budget_seconds": seconds,
                        }
                    )
                    append(
                        preparation,
                        AsyncSettings(
                            execution_mode="quality"
                            if seconds == 3600
                            else "asynchronous"
                        ),
                        f"{case.scenario.case_id}-M{3 * copies}-s{seconds}",
                    )
    else:
        for case in base:
            if case.scenario.experiment != "E4":
                continue
            if any(f.kind == "decision_timeout" for f in case.scenario.faults):
                # Preserve the common outage clock, replace injected exceptions by a real deadline.
                fault = case.scenario.faults[0]
                preparation = case.model_copy(
                    update={
                        "decision_budget_seconds": 45,
                        "scenario": case.scenario.model_copy(
                            update={
                                "case_id": f"E4-real-budget-{fault.end_minute - fault.start_minute}",
                                "faults": (),
                            }
                        ),
                    }
                )
                for seconds in (1, 5, 15, 30, 45):
                    append(
                        preparation,
                        AsyncSettings(
                            budget_windows=(
                                BudgetWindow(
                                    start_minute=fault.start_minute,
                                    end_minute=fault.end_minute,
                                    seconds=seconds,
                                ),
                            )
                        ),
                        f"real-L{fault.end_minute - fault.start_minute}-s{seconds}",
                    )
            else:
                append(
                    case.model_copy(update={"decision_budget_seconds": 45}),
                    AsyncSettings(),
                    case.scenario.case_id,
                )
    return tuple(rows)

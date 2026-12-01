# pyright: strict
"""Executable scenario catalog, independent of implementation milestones."""

from .contracts_catalog import PreparationRequest, ScenarioSpec, ServiceFamily
from .contracts_experiment import ExperimentFault, ForecastRelease


def service_scenario(
    family: ServiceFamily | None = None, second_minute: int | None = None
) -> ScenarioSpec:
    if second_minute is not None and second_minute < 0:
        raise ValueError("second request minute must be nonnegative")
    duration = max(106, second_minute + 106 if second_minute is not None else 106)
    return ScenarioSpec(
        case_id="E5-" + family if family is not None else "E5",
        experiment="E5",
        execution_minutes=duration,
        source_minutes=((duration + 14) // 15) * 15,
        low_energy=False,
    )


def experiment_catalog() -> tuple[ScenarioSpec, ...]:
    """Preparation entries, including optional E1-normal-60; not required scope."""
    cases = [
        ScenarioSpec(
            case_id="E1-normal-60",
            experiment="E1",
            execution_minutes=60,
            source_minutes=60,
            low_energy=False,
        ),
        ScenarioSpec(
            case_id="E2-low-original",
            experiment="E2",
            execution_minutes=30,
            source_minutes=60,
        ),
        ScenarioSpec(
            case_id="E2-low-restricted",
            experiment="E2",
            execution_minutes=30,
            source_minutes=60,
            branch_limit_mva=2.5,
            cluster_limit_mw=20,
        ),
    ]
    # Retained fixed-order fallback scan; always published, never selected by wins.
    for branch in (4.0, 8.0, 12.0):
        for cluster in (22.0, 26.0):
            cases.append(
                ScenarioSpec(
                    case_id=f"E2-scan-{branch:g}-{cluster:g}",
                    experiment="E2",
                    execution_minutes=30,
                    source_minutes=60,
                    branch_limit_mva=branch,
                    cluster_limit_mw=cluster,
                )
            )
    for deadline, extra, enhanced in (
        (15, False, False),
        (17, False, False),
        (15, True, False),
        (15, False, True),
    ):
        cases.append(
            ScenarioSpec(
                case_id=f"E3-d{deadline}"
                + ("-added" if extra else "-enhanced" if enhanced else ""),
                experiment="E3",
                execution_minutes=30,
                source_minutes=60,
                deadline_minute=deadline,
                update_minutes=5,
                releases=(
                    ForecastRelease(
                        release_id="forecast-4", minute=4, load_fraction=0.01
                    ),
                    ForecastRelease(
                        release_id="forecast-9", minute=9, load_fraction=-0.01
                    ),
                ),
                added_task=extra,
                enhanced_task=enhanced,
            )
        )
    for kind in ("candidate_unavailable", "decision_timeout"):
        for length in (1, 5, 10, 20):
            fault = ExperimentFault(kind=kind, start_minute=5, end_minute=5 + length)
            cases.append(
                ScenarioSpec(
                    case_id=f"E4-{kind}-{length}",
                    experiment="E4",
                    execution_minutes=100,
                    source_minutes=105,
                    update_minutes=5,
                    faults=(fault,),
                )
            )
    cases.append(
        ScenarioSpec(
            case_id="E4-adverse-physical",
            experiment="E4",
            execution_minutes=100,
            source_minutes=105,
            update_minutes=5,
            faults=(
                ExperimentFault(
                    kind="adverse_candidate", start_minute=5, end_minute=15
                ),
            ),
        )
    )
    return tuple(cases) + (service_scenario(),)


def resolve_preparation(request: PreparationRequest) -> ScenarioSpec:
    """Reject unsupported requests before any input construction or file writes."""
    if request.case_id == "E5":
        return service_scenario(request.request_family, request.second_minute)
    if (
        request.request_family != "positive"
        or request.opposite
        or request.second_minute is not None
        or request.state_claims
    ):
        raise ValueError("service options require E5")
    for spec in experiment_catalog():
        if spec.case_id == request.case_id:
            return spec
    raise ValueError(
        f"case {request.case_id!r} is not an implemented scenario; "
        "use catalog for executable cases and coverage for final requirements"
    )

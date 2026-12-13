"""Build and independently check minute-zero fleet states on the observed network."""

from collections.abc import Callable
from dataclasses import dataclass

from oilfield_energy.modules.dispatch.adapters.startup_search import (
    search_startup_point,
)
from oilfield_energy.modules.resources.contracts import (
    InitialSources,
    MultiDeviceState,
    StartupAssessment,
)
from oilfield_energy.workflows.cluster_execution.api import certify_joint_pcc
from oilfield_energy.workflows.research_case.contracts import SingleFleetProfile
from oilfield_energy.workflows.single_execution.api import (
    StartupInputs,
    initialize_fleets,
)
from oilfield_energy.workflows.single_execution.contracts import (
    SingleForecastEnvelope,
    SingleInitialization,
    UnifiedDomain,
)


@dataclass(frozen=True)
class StartupRegion:
    study: SingleFleetProfile
    domain: UnifiedDomain
    observed: SingleForecastEnvelope
    seed: MultiDeviceState
    # Optional historical/user-declared fraction, evaluated against minute-zero firm availability.
    generation_fraction: float | None = None


def _coordinates(region: StartupRegion) -> StartupInputs:
    rows = {
        d.id: d
        for d in (
            *region.study.wind,
            *region.study.pv,
            *region.study.storage,
            *region.study.svg,
        )
    }
    actual = {g.resource_id: g.minimum_available_mw for g in region.observed.generation}
    firm = {g.resource_id: g.minimum_available_mw for g in region.domain.forecasts[0].generation}
    bounds: list[tuple[float, float]] = []
    seed: list[float] = []
    sources: dict[str, InitialSources] = {}
    for i, r in enumerate(region.domain.devices.resources):
        key = r.resource_id
        d = rows[key]
        channels = {}
        for axis, limit, reading, preferred in (
            ("p_mw", r.p, d.initial_p, region.seed.p_mw[i]),
            ("q_mvar", r.q, d.initial_q, region.seed.q_mvar[i]),
        ):
            lo, hi = limit.low, limit.high
            origin = "equipment" if lo == hi else "computed"
            if reading is not None:
                lo = hi = reading.value
                origin = reading.source
            elif axis == "p_mw" and key in actual:
                if region.generation_fraction is not None:
                    lo = hi = region.generation_fraction * firm[key]
                    origin = "specified"
                else:
                    hi = min(hi, actual[key])
            elif axis == "q_mvar" and (legacy_q := getattr(d, "startup_mvar", None)) is not None:
                lo = hi = legacy_q
                origin = "specified"
            channels[axis] = origin
            bounds.append((lo, hi))
            seed.append(min(hi, max(lo, preferred)))
        sources[key] = InitialSources.model_validate(channels)
    return StartupInputs(
        region.domain, region.observed, region.seed, tuple(bounds), tuple(seed), sources
    )


def startup_kind(evidence: StartupAssessment) -> SingleInitialization:
    sources = {s for row in evidence.sources.values() for s in (row.p_mw, row.q_mvar)}
    if not sources.intersection(("measured", "specified")):
        return "computed_state"
    return "mixed_state" if "computed" in sources else "declared_actual_state"


def resolve_startup(
    regions: tuple[StartupRegion, ...],
    seconds: float,
    joint_limits: tuple[float, float] | None = None,
    *,
    check_candidate: Callable[[tuple[MultiDeviceState, ...], tuple[StartupAssessment, ...]], None]
    | None = None,
):
    return initialize_fleets(
        tuple(_coordinates(r) for r in regions),
        seconds,
        joint_limits,
        certify_joint_pcc,
        search_startup_point,
        check_candidate=check_candidate,
    )

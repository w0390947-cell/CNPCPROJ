"""Freeze shared L1 observations and explicit network changes before either method runs."""

from math import isfinite

from oilfield_energy.modules.resources.contracts import TubeCommand
from oilfield_energy.workflows.baseline_study.contracts import StudyInput
from oilfield_energy.workflows.cluster_execution.api import bind_cluster_domain

from .contracts_comparison import L1NetworkCase, L1Request


def prepare_l1_input(study: StudyInput, network: L1NetworkCase) -> StudyInput:
    regions = list(study.domain.regions)
    if network.condition == "branch_limited":
        matches = [
            i for i, r in enumerate(regions) if r.region == network.branch_region
        ]
        if len(matches) != 1:
            raise ValueError("L1 constrained region must exist exactly once")
        i = matches[0]
        region = regions[i]
        branches = tuple(
            b.model_copy(update={"rating_mva": network.branch_rating_mva})
            if region.network.buses[b.child] == network.branch_child_bus
            else b
            for b in region.network.branches
        )
        if (
            sum(
                region.network.buses[b.child] == network.branch_child_bus
                for b in region.network.branches
            )
            != 1
        ):
            raise ValueError("L1 constrained branch child bus must exist exactly once")
        regions[i] = region.model_copy(
            update={"network": region.network.model_copy(update={"branches": branches})}
        )
    domain = bind_cluster_domain(
        study.domain.model_copy(
            update={
                "regions": tuple(regions),
                "pf_target": network.cluster_pf_target
                if network.cluster_pf_target is not None
                else study.domain.pf_target,
            }
        )
    )
    baseline = tuple(
        TubeCommand(p_mw=r.initial.p_mw, q_mvar=r.initial.q_mvar)
        for r in domain.regions
    )
    return StudyInput.model_validate(
        study.model_copy(
            update={
                "domain": domain,
                "terminal": baseline,
                "prefixes": ((),),
                "tasks": (),
                "service_requests": (),
                "faults": (),
                "forecast_releases": (),
                "candidate_source": "L1 dedicated same-target input; storage P and SVG Q only",
            }
        ).model_dump()
    )


def l1_grid_requests(
    template: L1Request,
    networks: tuple[L1NetworkCase, ...],
    amplitudes: tuple[float, ...],
) -> tuple[tuple[L1Request, L1NetworkCase], ...]:
    if (
        not networks
        or len({n.condition for n in networks}) != len(networks)
        or not amplitudes
        or len(set(amplitudes)) != len(amplitudes)
        or any(not isfinite(a) or a <= 0 for a in amplitudes)
    ):
        raise ValueError(
            "distinct nonempty network cases and positive finite amplitudes required"
        )
    peak = max(template.search.discharge_requests_mw)
    if peak <= 0:
        raise ValueError("a nonzero template request is required for amplitude scaling")
    rows: list[tuple[L1Request, L1NetworkCase]] = []
    for network in networks:
        for direction in ("discharge", "charge"):
            for amplitude in amplitudes:
                scaled = template.model_dump()
                scaled.update(direction=direction, network_condition=network.condition)
                scaled["search"].update(
                    discharge_requests_mw=tuple(
                        p * amplitude / peak
                        for p in template.search.discharge_requests_mw
                    ),
                    reserved_mwh=template.search.reserved_mwh * amplitude / peak,
                )
                rows.append((L1Request.model_validate(scaled), network))
    return tuple(rows)

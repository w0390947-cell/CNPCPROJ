"""Exercise the ordinary six-area planning adapter under conditional station obligations."""

import argparse
import json
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from oilfield_energy.bootstrap.adapters.cluster_fleet import coordinate_fleet_window
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.dispatch.contracts import (
    IntervalNoSolution,
    UncertifiedIntervalPlan,
)
from oilfield_energy.modules.dispatch.scip import (
    solve_distributed_cluster_intervals,
    solve_cluster_intervals,
)
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import bind_cluster_domain
from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyDomain
from tools.measure_yanan_cluster_objectives import (
    prepare_yanan_objective_case,
    yanan_line_meter_points,
)

from .screen_cluster_station_scope import station_scope
from .screen_meter_directions import screen


def run(seconds, preflight=False):
    frozen, profiles, prepared = prepare_yanan_objective_case(
        Path("artifacts/research-versions"), SecondInputPolicy()
    )
    regions = []
    proof = []
    ledger = {}
    for r, identity, (name, profile) in zip(
        prepared.domain.regions, prepared.identities, profiles.profiles, strict=True
    ):
        if name != r.region:
            raise ValueError("identity mismatch")
        meters = yanan_line_meter_points(name, profile.study.daily_power_factor_lines)
        tagged, rows = station_scope(r, identity, meters)
        ledger[name] = rows
        regions.append(tagged)
        proof.extend(screen(r, identity.branch_ids, meters))
    domain = bind_cluster_domain(
        ClusterSafetyDomain.model_validate(
            {**prepared.domain.model_dump(), "regions": regions}
        )
    )
    cases = []
    for solve in (solve_cluster_intervals, solve_distributed_cluster_intervals):
        captures = []

        def verify(request, **kwargs):
            scope = {}
            for region, (name, area) in zip(regions, request.regions, strict=True):
                if name != region.region:
                    raise ValueError("wrong regional offer")
                grid = region.network
                branches = {(line.parent, line.child): line for line in area.branches}
                if len(branches) != len(area.branches):
                    raise ValueError("ambiguous planning branch")
                scope[name] = {}
                for i in region.receiving_scope:
                    branch = grid.branches[i]
                    line = branches[grid.buses[branch.parent], grid.buses[branch.child]]
                    parent = i in region.required_parent_receiving_branches
                    minimum = (
                        line.minimum_parent_import_mw
                        if parent
                        else line.minimum_receiving_mw
                    )
                    if minimum is None or minimum < 0:
                        raise ValueError("missing planner limit")
                    scope[name][i] = dict(
                        side="parent" if parent else "child", minimum=minimum
                    )
            captures.append(scope)
            return solve(request, **kwargs)

        clock = perf_counter()
        try:
            plans = coordinate_fleet_window(
                domain,
                prepared.ports,
                tuple(r.initial for r in regions),
                0,
                seconds,
                stop_period=1,
                terminal_targets=tuple(
                    {
                        key: r.initial.storage_energy_mwh[key]
                        for key in port.terminal_targets
                    }
                    for port, r in zip(prepared.ports, regions, strict=True)
                ),
                solver=verify,
            )
        except (IntervalNoSolution, UncertifiedIntervalPlan) as error:
            result = dict(
                rejection=type(error).__name__,
                message=str(error),
                ac_assessed=getattr(error, "ac_assessed", None),
                exhausted=getattr(error, "budget_exhausted", None),
            )
        else:
            result = dict(returned=[p.region for p in plans])
        if preflight:
            if (
                captures
                or result.get("ac_assessed") is not False
                or result.get("exhausted") is not False
                or "受电不可行" not in result["message"]
                or not any(row.get("first_forced_minute") == 0 for row in proof)
            ):
                raise ValueError(
                    "expected an independent structural rejection before planning"
                )
        elif not captures:
            raise ValueError("no solver call")
        cases.append(
            dict(
                solver=solve.__name__,
                requests=captures,
                seconds=perf_counter() - clock,
                **result,
            )
        )
        print(solve.__name__, result, flush=True)
    return dict(
        source=source_digest(),
        case=frozen.revision,
        domain=domain.context_id,
        scope="conditional_all_station_import_first_period_preserve_initial_energy",
        solver_limit=seconds,
        preflight=preflight,
        ledger=ledger,
        necessary=proof,
        cases=cases,
        scripts={
            s: sha256(Path(__file__).with_name(s + ".py").read_bytes()).hexdigest()
            for s in (
                "screen_cluster_station_scope",
                "screen_meter_directions",
                Path(__file__).stem,
            )
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--seconds", type=float, default=25.0)
    parser.add_argument("--preflight", action="store_true")
    args = parser.parse_args()
    result = run(args.seconds, args.preflight)
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)

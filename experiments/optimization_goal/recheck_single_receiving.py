"""Recheck native feeder directions independently of the saved AC certificates."""

import argparse
import gzip
import json
from hashlib import sha256
from pathlib import Path

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.workflows.single_execution.contracts import UnifiedDomain

from .continuous_supply import SupplyBounds, exact_net
from .replay_single_linear import downstream_buses, minimum_net_demand
from .single_native_replay import SingleNativeMinute


def recheck(plan, archive, audit):
    raw = plan.read_bytes()
    info = json.loads(audit.read_bytes())
    if (
        sha256(raw).hexdigest() != info["plan_sha256"]
        or source_digest() != info["code_sha256"]
    ):
        raise ValueError("different plan or device model")
    domain = UnifiedDomain.model_validate(json.loads(raw)["domain"])
    grid = domain.network
    trees = downstream_buses(grid)
    roots = set(SupplyBounds(grid).roots)
    if not roots or roots != set(info["required_receiving_branches"]):
        raise ValueError("need complete root scope")
    devices = {
        i: tuple(
            j
            for j, r in enumerate(domain.devices.resources)
            if grid.buses.index(r.bus) in trees[i]
        )
        for i in roots
    }
    floor = {}
    simple = {}
    losses_needed = []
    h = sha256()
    closing_points = 0
    with gzip.open(archive, "rb") as src:
        for k in range(info["minutes"]):
            line = src.readline()
            h.update(line)
            step = SingleNativeMinute.model_validate_json(line).step
            trace = step.simulation
            if step.step != k or trace is None or trace.external is None:
                raise ValueError("incomplete native clock")
            bounds = {i: minimum_net_demand(trace, trees[i], devices[i]) for i in roots}
            for i, d in bounds.items():
                simple[i] = min(simple.get(i, d), d)
            closing_points += int(trace.external.closing_load is not None)
            if min(bounds.values()) < 0:
                paths = [
                    exact_net(domain, v, s.state)
                    for v, s in zip(
                        trace.external.samples, trace.device.samples, strict=True
                    )
                ]
                checks = SupplyBounds(grid)
                checks.add(paths)
                continuous = checks.report()
                # A closing jump is an isolated endpoint, with no elapsed duration.
                closing = None
                if trace.external.closing_load is not None:
                    point = exact_net(
                        domain,
                        trace.external.closing_load,
                        trace.device.samples[-1].state,
                    )
                    constant = SupplyBounds(grid)
                    constant.add([point] * 61)
                    closing = constant.report()["receiving_floor_mw"]
                audited = {
                    i: min(checks.floor[i], closing[i]) if closing else checks.floor[i]
                    for i in roots
                }
                if min(audited.values()) < 0:
                    raise ValueError(f"unresolved AC direction at minute {k}")
                losses_needed.append(
                    dict(
                        minute=k,
                        net_without_losses_mw={i: float(d) for i, d in bounds.items()},
                        continuous=continuous,
                        closing_floor_mw=closing,
                    )
                )
                print(k, audited, flush=True)
                bounds = audited
            for i, b in bounds.items():
                floor[i] = min(floor.get(i, b), b)
    if h.hexdigest() != info["archive_decoded_sha256"] or any(
        str(s) != info["root_receiving"][str(i)]["minimum_lower_mw"]
        for i, s in simple.items()
    ):
        raise ValueError("not the audited native path")
    return dict(
        scope="continuous_root_direction_only_net_then_ac_losses",
        plan=info["plan_sha256"],
        decoded=h.hexdigest(),
        minutes=info["minutes"],
        source=source_digest(),
        audit=sha256(audit.read_bytes()).hexdigest(),
        scripts={
            name: sha256(
                Path(__file__).with_name(name + ".py").read_bytes()
            ).hexdigest()
            for name in (
                "recheck_single_receiving",
                "continuous_supply",
                "replay_single_linear",
                "single_native_replay",
            )
        },
        closing_points=closing_points,
        receiving_floor_mw={i: str(b) for i, b in floor.items()},
        losses_needed=losses_needed,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("plan", "archive", "audit", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    data = recheck(args.plan, args.archive, args.audit)
    with args.output.open("x", encoding="utf8") as dst:
        json.dump(data, dst, indent=2, allow_nan=False)

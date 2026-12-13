"""Identify structurally forced station exports before judging controller performance."""

import argparse
import json
from fractions import Fraction
from hashlib import sha256
from math import inf, nextafter
from pathlib import Path

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.power_flow.api import downstream_buses
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from tools.measure_yanan_cluster_objectives import (
    prepare_yanan_objective_case,
    yanan_line_meter_points,
)


def lower(value: Fraction) -> float:
    result = float(value)
    return nextafter(result, -inf) if result > value else result


def screen(region, ids, lines):
    grid = region.network
    if len(ids) != len(set(ids)) or len(ids) != len(grid.branches) or not region.forecasts:
        raise ValueError("unresolved branch IDs or time axis")
    if any(b.r_pu < 0 for b in grid.branches):
        raise ValueError("passive series loss required")
    trees = downstream_buses(grid)
    output = []
    for line in lines:
        key = line.flow_branch_id
        row = dict(region=region.region, line=line.branch_id, branch=key, station=line.station_bus)
        output.append(row)
        if key not in ids:
            row["connection"] = "absent_from_active_tree"
            continue
        index = ids.index(key)
        edge = grid.branches[index]
        if grid.buses[edge.child] == line.station_bus:
            row["connection"] = "root_receiving" if edge.parent == grid.slack else "internal_receiving"
            continue
        if grid.buses[edge.parent] != line.station_bus:
            raise ValueError("invalid station terminal")
        subtree = trees[index]
        devices = [d for d in region.devices.resources if grid.buses.index(d.bus) in subtree]
        # Upper-bound every injection even when SOC or weather makes it unavailable.
        # Ignoring nonnegative losses is conservative for export from a parent.
        generation = sum((Fraction(d.p.high) for d in devices), Fraction())
        share = Fraction(line.parallel_meter.power_fraction if line.parallel_meter else 1)
        if not 0 < share <= 1:
            raise ValueError("invalid physical share")
        bounds = [
            share * (sum(Fraction(t.load_p_mw[i].low) for i in subtree) - generation)
            for t in region.forecasts
        ]
        forced = [i for i, bound in enumerate(bounds) if bound > 0]
        row.update(
            connection="station_sending_end", subtree_buses=[grid.buses[i] for i in subtree],
            devices=[d.resource_id for d in devices], minutes=len(bounds),
            forced_export_minutes=len(forced), first_forced_minute=forced[0] if forced else None,
            minimum_signed_station_to_line_mw=lower(min(bounds)),
            forced_export_energy_lower_mwh=lower(sum((bounds[i] for i in forced), Fraction()) / 60),
        )
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    frozen, inputs, prepared = prepare_yanan_objective_case(Path("artifacts/research-versions"), SecondInputPolicy())
    rows = []
    for region, identity, (name, profile) in zip(
        prepared.domain.regions, prepared.identities, inputs.profiles, strict=True
    ):
        if name != region.region or len(region.forecasts) != profile.study.periods * profile.study.step_minutes:
            raise ValueError("inconsistent time or regional axes")
        rows.extend(screen(region, identity.branch_ids, yanan_line_meter_points(name, profile.study.daily_power_factor_lines)))
    result = dict(
        scope="conditional_on_forecast_envelopes_and_frozen_topology_no_field_classification",
        case_sha256=frozen.revision, source_sha256=source_digest(),
        script_sha256=sha256(Path(__file__).read_bytes()).hexdigest(), terminals=rows,
    )
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(result, stream, indent=2, ensure_ascii=False, allow_nan=False)


if __name__ == "__main__":
    main()

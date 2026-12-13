"""Run the ordinary startup adapter with an explicit active station ledger and rejection controls."""

import argparse
import json
from hashlib import sha256
from pathlib import Path

from oilfield_energy.bootstrap.adapters.cluster_fleet_inputs import (
    prepare_cluster_start,
)
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from tools.measure_yanan_cluster_objectives import (
    STARTUP_SOLVER_SECONDS,
    prepare_yanan_objective_case,
    yanan_line_meter_points,
)

from .screen_cluster_station_scope import station_scope


def run():
    policy = SecondInputPolicy()
    frozen, inputs, prepared = prepare_yanan_objective_case(
        Path("artifacts/research-versions"), policy
    )
    expected = []
    ledger = {}
    enabled = {}
    for r, identity, (name, profile) in zip(
        prepared.domain.regions, prepared.identities, inputs.profiles, strict=True
    ):
        if r.region != name:
            raise ValueError("regional mapping mismatch")
        meters = yanan_line_meter_points(name, profile.study.daily_power_factor_lines)
        tagged, rows = station_scope(r, identity, meters)
        expected.append(tagged)
        ledger[name] = meters
        enabled[name] = tuple(
            m for m in meters if m.flow_branch_id in identity.branch_ids
        )

    def assemble(requirements, execute=False):
        return prepare_cluster_start(
            inputs.profiles,
            import_limit_mw=inputs.import_limit_mw,
            min_power_factor=inputs.min_power_factor,
            storage_enabled=True,
            solver_seconds=STARTUP_SOLVER_SECONDS,
            external_policy=policy,
            startup_generation_fraction=inputs.startup_generation_fraction,
            backup_mode=inputs.backup_mode,
            network_objective=inputs.network_objective,
            station_imports=requirements,
            prepare_execution=execute,
        )

    current = assemble(enabled)
    if (
        current.domain.regions != tuple(expected)
        or current.identities != prepared.identities
    ):
        raise ValueError("adapter disagrees with independent station mapping")
    events = {}
    for name, meters in ledger.items():
        for m in meters:
            if m in enabled[name]:
                continue
            try:
                assemble({name: (m,)})
            except ValueError as error:
                if "outside active network" not in str(error):
                    raise
                events[name + "/" + m.branch_id] = str(error)
            else:
                raise ValueError("silently lost an offline terminal")
    try:
        started = assemble(enabled, True)
    except ValueError as exc:
        reason = str(exc)
    else:
        if started.controller is not None:
            raise ValueError("unexpected successful startup")
        reason = started.continuation_failure
    if "受电不可行" not in reason:
        raise ValueError("no structural rejection: " + reason)
    return dict(
        scope="conditional_explicit_station_import_ordinary_startup",
        source=source_digest(),
        case=frozen.revision,
        context=current.domain.context_id,
        initial_context=prepared.domain.context_id,
        scripts={
            key: sha256(Path(__file__).with_name(key + ".py").read_bytes()).hexdigest()
            for key in (Path(__file__).stem, "screen_cluster_station_scope")
        },
        requested={n: [m.branch_id for m in meters] for n, meters in enabled.items()},
        bound={
            r.region: dict(
                child=r.required_receiving_branches,
                parent=r.required_parent_receiving_branches,
            )
            for r in current.domain.regions
        },
        offline=events,
        rejection=reason,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = run()
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)

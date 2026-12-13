"""Certify one joined cluster day and integrate the declared line-terminal bounds."""

import argparse
import json
from dataclasses import dataclass, field
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from oilfield_energy.kernel.enclosures import lower, sqrt_bounds, upper
from oilfield_energy.modules.power_flow.api import (
    branch_reactive_power_bounds,
    parent_terminal_import_lower_bounds,
    receiving_active_lower_bounds,
)
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.api import point_box, tube_hull
from oilfield_energy.modules.resources.contracts import DeviceBox, TubeCommand
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import (
    bind_cluster_domain,
    certify_cluster_finite_step,
    cluster_continuation_box_at,
    cluster_nodal_demands,
)
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterContinuation,
    ClusterRegionDomain,
    ClusterSafetyDomain,
    JointPathCertificate,
)
from tools.measure_yanan_cluster_objectives import (
    STARTUP_SOLVER_SECONDS,
    prepare_yanan_objective_case,
    yanan_line_meter_points,
)

from .audit_cluster_incomers import append_minute
from .cluster_bridge_source import read_bridge_window
from .replay_cluster_bridge import scoped_domain


@dataclass
class TerminalBound:
    branch: int | None
    is_receiving: bool
    share: Fraction
    imported_mwh: Fraction = Fraction(0)
    absolute_q_mvarh: Fraction = Fraction(0)
    minimum_mw: Fraction | None = None
    unproven_ranges: list[tuple[int, int]] = field(default_factory=list[tuple[int, int]])

    def append(self, minute: int, active: float, reactive: PowerInterval) -> None:
        active_mw = Fraction(active) * self.share
        if active_mw < 0:
            append_minute(self.unproven_ranges, minute + 1)
        self.minimum_mw = active_mw if self.minimum_mw is None else min(self.minimum_mw, active_mw)
        self.imported_mwh += max(Fraction(0), active_mw) / 60
        self.absolute_q_mvarh += (
            self.share * max(abs(Fraction(reactive.low)), abs(Fraction(reactive.high))) / 60
        )

    def report(self) -> dict[str, object]:
        p, q = self.imported_mwh, self.absolute_q_mvarh
        apparent_upper = sqrt_bounds(p**2 + q**2)[1]
        return {
            "energized": self.branch is not None,
            "minimum_station_import_mw": None
            if self.minimum_mw is None
            else lower(self.minimum_mw),
            "receiving_unproven_minute_ranges_1_based": self.unproven_ranges,
            "import_mwh_lower": lower(p),
            "absolute_q_mvarh_upper": upper(q),
            "power_factor_lower": lower(p / apparent_upper) if apparent_upper else None,
        }


def audit_step(
    region: ClusterRegionDomain,
    axis: int,
    proof: JointPathCertificate,
    opening: DeviceBox,
    terminals: tuple[TerminalBound, ...],
) -> None:
    certificate = proof.networks[axis]
    forecast = region.forecasts[proof.minute]
    p0, q0 = cluster_nodal_demands(region, opening, forecast)
    p1, q1 = cluster_nodal_demands(region, proof.endpoints[axis], forecast)
    network = region.network
    receiving = receiving_active_lower_bounds(network, p0, p1, certificate.branch_current_pu_bounds)
    sending = parent_terminal_import_lower_bounds(
        network, p0, p1, certificate.branch_current_pu_bounds
    )
    reactive = branch_reactive_power_bounds(network, q0, q1, certificate)
    for terminal in terminals:
        branch = terminal.branch
        if branch is None:
            continue
        active, q = (
            (receiving[branch], reactive.receiving_q_mvar[branch])
            if terminal.is_receiving
            else (sending[branch], reactive.sending_q_mvar[branch])
        )
        terminal.append(proof.minute, active, q)


@dataclass(frozen=True)
class JoinedDay:
    commands: tuple[tuple[TubeCommand, ...], ...]
    original_proof_sha256: str
    daylight_report_sha256: str
    daylight_plan_sha256: str
    daylight_window: tuple[int, int]
    daylight: ClusterContinuation


def load_joined_day(
    archive: Path, daylight_report: Path, domain: ClusterSafetyDomain, revision: str
) -> JoinedDay:
    """Bind all three command segments to the same frozen case and absolute clock."""
    historical = bind_cluster_domain(
        domain.model_copy(
            update={"policy": domain.policy.model_copy(update={"finite_affine_ac": False})}
        )
    )
    day_end = len(domain.regions[0].forecasts)
    original = read_bridge_window(archive, 0, day_end, streamed=True)
    raw_report = daylight_report.read_bytes()
    report = json.loads(raw_report)
    start, stop = map(int, report["window"])
    selected = report["cases"]["adaptive"]
    raw_bridge = daylight_report.with_name(selected["scoped_plan_file"]).read_bytes()
    bridge_hash = sha256(raw_bridge).hexdigest()
    if (
        bridge_hash != selected["scoped_plan_sha256"]
        or report["original_case_sha256"] != revision
        or report["original_proof_sha256"] != original.proof_sha256
        or original.proof_context_id != historical.context_id
        or original.proof_stop != day_end
        or not 0 < start < stop < day_end
    ):
        raise ValueError("archived day and daylight bridge do not bind the same frozen inputs")
    data = json.loads(raw_bridge)
    bridge = ClusterContinuation.model_validate(data["continuation"])
    local = ClusterSafetyDomain.model_validate(data["domain"])
    if (
        local.context_id != scoped_domain(domain, start, stop, bridge.initial).context_id
        or bridge.context_id != local.context_id
        or bridge.start_minute != 0
        or bridge.valid_until_minute != selected["verified_forecast_minutes"]
        or len(bridge.commands) < stop - start
    ):
        raise ValueError("daylight plan context or its forecast clock differs")
    commands = (
        *original.commands[:start],
        *bridge.commands[: stop - start],
        *original.commands[stop:],
    )

    return JoinedDay(
        commands,
        original.proof_sha256,
        sha256(raw_report).hexdigest(),
        bridge_hash,
        (start, stop),
        bridge,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("daylight_report", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--catalog", type=Path, default=Path("artifacts/research-versions"))
    parser.add_argument("--limit-minutes", type=int)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)

    started = perf_counter()
    sampling = SecondInputPolicy(step_seconds=1)
    frozen, inputs, prepared = prepare_yanan_objective_case(args.catalog, sampling)
    domain = bind_cluster_domain(prepared.domain)
    day_end = len(domain.regions[0].forecasts)
    limit: int = args.limit_minutes if args.limit_minutes is not None else day_end
    if not 0 < limit <= day_end:
        parser.error("requested certification is outside the day")
    joined = load_joined_day(args.archive, args.daylight_report, domain, frozen.revision)
    start, stop = joined.daylight_window
    bridge = joined.daylight

    studies = {name: profile.study for name, profile in inputs.profiles}
    terminals: dict[str, dict[str, TerminalBound]] = {}
    for region, identity in zip(domain.regions, prepared.identities, strict=True):
        indices = {key: i for i, key in enumerate(identity.branch_ids)}
        selected_lines: dict[str, TerminalBound] = {}
        for line in yanan_line_meter_points(
            region.region, studies[region.region].daily_power_factor_lines
        ):
            branch = indices.get(line.flow_branch_id)
            receiving = False
            if branch is not None:
                edge = region.network.branches[branch]
                if line.station_bus not in (
                    region.network.buses[edge.parent],
                    region.network.buses[edge.child],
                ):
                    raise ValueError("line meter station is not a terminal of the modeled branch")
                receiving = line.station_bus == region.network.buses[edge.child]
            share = (
                Fraction(line.parallel_meter.power_fraction) if line.parallel_meter else Fraction(1)
            )
            selected_lines[line.branch_id] = TerminalBound(branch, receiving, share)
        terminals[region.region] = selected_lines

    current = tuple(point_box(r.initial) for r in domain.regions)
    proof_digest = sha256()
    opening_in_bridge: bool | None = None
    terminal_in_bridge: bool | None = None
    failed: str | None = None
    certified = 0
    for minute in range(limit):
        if minute == start:
            opening_in_bridge = all(
                tube_hull(a, b) == a for a, b in zip(bridge.initial, current, strict=True)
            )
        if minute == stop:
            saved = cluster_continuation_box_at(bridge, stop - start)
            terminal_in_bridge = all(
                tube_hull(a, b) == a for a, b in zip(saved, current, strict=True)
            )
        try:
            proof = certify_cluster_finite_step(domain, current, joined.commands[minute], minute)
        except ValueError as error:
            failed = str(error)
            break
        for axis, region in enumerate(domain.regions):
            audit_step(region, axis, proof, current[axis], tuple(terminals[region.region].values()))
        current = proof.endpoints
        proof_digest.update(proof.model_dump_json().encode("utf-8"))
        certified += 1
        if certified % 60 == 0:
            print(f"Certified {certified}/{limit} minutes", flush=True)

    payload = {
        "scope": "joined_frozen_forecast_continuous_terminal_bounds",
        "original_case_sha256": frozen.revision,
        "original_proof_sha256": joined.original_proof_sha256,
        "daylight_report_sha256": joined.daylight_report_sha256,
        "daylight_plan_sha256": joined.daylight_plan_sha256,
        "daylight_window": [start, stop],
        "context_id": domain.context_id,
        "code_sha256": frozen.code_sha256,
        "experiment_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "runtime_versions": frozen.runtime_versions,
        "input_policy": {**sampling.model_dump(mode="json"), "step_seconds": sampling.step_seconds},
        "startup_solver_budget_seconds": STARTUP_SOLVER_SECONDS,
        "elapsed_seconds": perf_counter() - started,
        "day_minutes": day_end,
        "requested_minutes": limit,
        "certified_minutes": certified,
        "first_unproven_minute": certified if failed is not None else None,
        "failure": failed,
        "path_certificates_sha256": proof_digest.hexdigest(),
        "opening_in_daylight_box": opening_in_bridge,
        "terminal_in_daylight_box": terminal_in_bridge,
        "terminals": {
            name: {key: row.report() for key, row in groups.items()}
            for name, groups in terminals.items()
        },
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2, allow_nan=False)
    print(f"Recorded {certified} minutes in {args.output}", flush=True)


if __name__ == "__main__":
    main()

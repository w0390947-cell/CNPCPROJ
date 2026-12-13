"""Replay synchronized native points for a joined cluster day with fixed commands."""

import argparse
import json
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from oilfield_energy.modules.power_flow.api import DailyLineMeter
from oilfield_energy.modules.power_flow.contracts import ACPointObservation, RadialEnvelope
from oilfield_energy.modules.resources.api import execute_available_path
from oilfield_energy.modules.resources.contracts import DeviceState
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import (
    bind_cluster_domain,
    cluster_model_at,
    observe_objectives,
)
from tools.measure_yanan_cluster_objectives import (
    STARTUP_SOLVER_SECONDS,
    prepare_yanan_objective_case,
    yanan_line_meter_points,
)

from .certify_cluster_day_terminals import load_joined_day

POINT_VOLTAGE_TOLERANCE_PU = 1e-8
POINT_BRANCH_UTILIZATION_TOLERANCE = 1e-8


@dataclass
class RegionalMeter:
    state: DeviceState
    meter: DailyLineMeter
    minimum_voltage_pu: float | None = None
    maximum_voltage_pu: float | None = None
    maximum_branch_utilization: float = 0.0
    voltage_violation_points: int = 0
    thermal_violation_points: int = 0
    sampled_points: int = 0
    closing_points: int = 0
    interventions: int = 0
    first_violation: tuple[int, int] | None = None
    boundaries: dict[int, DeviceState] = field(default_factory=dict[int, DeviceState])

    def inspect(
        self, network: RadialEnvelope, point: ACPointObservation, minute: int, second: int
    ) -> None:
        lo, hi = min(point.voltage_pu), max(point.voltage_pu)
        self.minimum_voltage_pu = (
            lo if self.minimum_voltage_pu is None else min(self.minimum_voltage_pu, lo)
        )
        self.maximum_voltage_pu = (
            hi if self.maximum_voltage_pu is None else max(self.maximum_voltage_pu, hi)
        )
        utilization = max(
            max(sending, receiving) / edge.rating_mva
            for sending, receiving, edge in zip(
                point.sending_mva, point.receiving_mva, network.branches, strict=True
            )
        )
        self.maximum_branch_utilization = max(self.maximum_branch_utilization, utilization)
        voltage_violation = (
            lo < network.voltage_min_pu - POINT_VOLTAGE_TOLERANCE_PU
            or hi > network.voltage_max_pu + POINT_VOLTAGE_TOLERANCE_PU
        )
        thermal_violation = utilization > 1 + POINT_BRANCH_UTILIZATION_TOLERANCE
        self.voltage_violation_points += int(voltage_violation)
        self.thermal_violation_points += int(thermal_violation)
        if self.first_violation is None and (voltage_violation or thermal_violation):
            self.first_violation = minute, second

    def report(self) -> dict[str, object]:
        return {
            "line_metering": self.meter.result().model_dump(mode="json"),
            "sampled_points": self.sampled_points,
            "closing_points": self.closing_points,
            "interventions": self.interventions,
            "minimum_voltage_pu": self.minimum_voltage_pu,
            "maximum_voltage_pu": self.maximum_voltage_pu,
            "maximum_branch_utilization": self.maximum_branch_utilization,
            "voltage_violation_points": self.voltage_violation_points,
            "thermal_violation_points": self.thermal_violation_points,
            "first_network_violation": self.first_violation,
            "states_at_boundaries": {
                minute: state.model_dump(mode="json") for minute, state in self.boundaries.items()
            },
            "last_state": self.state.model_dump(mode="json"),
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("daylight_report", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--catalog", type=Path, default=Path("artifacts/research-versions"))
    parser.add_argument("--region", action="append", default=[])
    parser.add_argument("--limit-minutes", type=int)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)

    started = perf_counter()
    sampling = SecondInputPolicy(step_seconds=1)
    frozen, inputs, prepared = prepare_yanan_objective_case(args.catalog, sampling)
    domain = bind_cluster_domain(prepared.domain)
    joined = load_joined_day(args.archive, args.daylight_report, domain, frozen.revision)
    requested = set(args.region)
    studies = {name: profile.study for name, profile in inputs.profiles}
    day_end = len(joined.commands)
    limit: int = args.limit_minutes if args.limit_minutes is not None else day_end
    if not 0 < limit <= day_end or not requested.issubset(studies):
        parser.error("requested regions or minutes are outside the joined day")
    region_meters: dict[int, RegionalMeter] = {}
    for axis, (region, identity) in enumerate(
        zip(domain.regions, prepared.identities, strict=True)
    ):
        if requested and region.region not in requested:
            continue
        study = studies[region.region]
        lines = yanan_line_meter_points(region.region, study.daily_power_factor_lines)
        meter = DailyLineMeter(lines, region.network, identity.branch_ids, study.start, day_end)
        region_meters[axis] = RegionalMeter(region.initial, meter, boundaries={0: region.initial})
    hours = 1 / 3600
    failure: dict[str, object] | None = None
    metered = 0
    for minute in range(limit):
        external = prepared.external(minute)
        for axis, row in region_meters.items():
            region = domain.regions[axis]
            cycle = external[axis]
            model = cluster_model_at(region, minute)
            points: list[ACPointObservation] = []
            try:
                if (
                    cycle.start_second != minute * 60
                    or cycle.policy.step_seconds != 1
                    or cycle.event_ids
                ):
                    raise ValueError("unexpected absolute clock or scenario event")
                path = execute_available_path(
                    model,
                    row.state,
                    joined.commands[minute][axis],
                    tuple(sample.available_mw for sample in cycle.samples),
                    step_seconds=1,
                )
                for k, (device, load) in enumerate(
                    zip(path.samples[:-1], cycle.samples[:-1], strict=True)
                ):
                    observe_objectives(
                        region.network,
                        model,
                        load.load_p_mw,
                        load.load_q_mvar,
                        device.state.p_mw,
                        device.state.q_mvar,
                        record_flow=points.append,
                    )
                    row.inspect(region.network, points[-1], minute, k)
                row.meter.record(minute, [(point, hours) for point in points])
                row.sampled_points += len(points)
                end = path.samples[-1].state
                closing = cycle.closing_load
                if closing is not None:
                    observe_objectives(
                        region.network,
                        model,
                        closing.load_p_mw,
                        closing.load_q_mvar,
                        end.p_mw,
                        end.q_mvar,
                        record_flow=points.append,
                    )
                    row.inspect(region.network, points[-1], minute, 60)
                    row.closing_points += 1
                row.state = end
                row.interventions += len(path.interventions)
                if minute + 1 in (*joined.daylight_window, day_end):
                    row.boundaries[minute + 1] = end
            except (ValueError, ArithmeticError) as error:
                failure = {"region": region.region, "minute": minute, "reason": str(error)}
                break
        if failure is not None:
            break
        metered += 1
        if metered % 120 == 0:
            print(f"Metered {metered}/{limit} minutes", flush=True)

    payload = {
        "scope": "joined_frozen_day_fixed_commands_native_point_metering",
        "original_case_sha256": frozen.revision,
        "original_proof_sha256": joined.original_proof_sha256,
        "daylight_plan_sha256": joined.daylight_plan_sha256,
        "daylight_report_sha256": joined.daylight_report_sha256,
        "daylight_window": joined.daylight_window,
        "context_id": domain.context_id,
        "code_sha256": frozen.code_sha256,
        "experiment_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "runtime_versions": frozen.runtime_versions,
        "input_policy": {**sampling.model_dump(mode="json"), "step_seconds": sampling.step_seconds},
        "startup_solver_budget_seconds": STARTUP_SOLVER_SECONDS,
        "point_voltage_tolerance_pu": POINT_VOLTAGE_TOLERANCE_PU,
        "point_branch_utilization_tolerance": POINT_BRANCH_UTILIZATION_TOLERANCE,
        "elapsed_seconds": perf_counter() - started,
        "requested_minutes": limit,
        "metered_minutes": metered,
        "failure": failure,
        "regions": {domain.regions[i].region: row.report() for i, row in region_meters.items()},
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2, allow_nan=False)
    print(f"Recorded {metered} minutes in {args.output}", flush=True)


if __name__ == "__main__":
    main()

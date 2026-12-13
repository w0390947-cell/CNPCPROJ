"""Check receiving directions in an archived cluster forecast, one minute at a time."""

import argparse
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from fractions import Fraction
from hashlib import sha256
from importlib import import_module, metadata
from math import hypot, inf, isfinite
from pathlib import Path
from typing import BinaryIO, Protocol, cast

from pydantic import TypeAdapter

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.kernel.enclosures import lower, sqrt_bounds
from oilfield_energy.modules.power_flow.api import (
    parent_terminal_import_lower_bounds,
    radial_point_observation,
    receiving_active_lower_bounds,
)
from oilfield_energy.modules.resources.api import midpoint_state
from oilfield_energy.modules.resources.contracts import DeviceBox, DeviceState
from oilfield_energy.workflows.cluster_execution.api import cluster_nodal_demands
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterForecast,
    ClusterRegionDomain,
    ClusterSafetyDomain,
    JointPathCertificate,
)

from .replay_single_linear import downstream_buses


class ArchiveStream(Protocol):
    def items(self, source: BinaryIO, prefix: str, *, use_float: bool) -> Iterator[object]: ...


def append_minute(ranges: list[tuple[int, int]], minute: int) -> None:
    """Add a one-based minute to an ordered list of inclusive ranges."""
    if ranges and ranges[-1][1] == minute - 1:
        ranges[-1] = (ranges[-1][0], minute)
    else:
        ranges.append((minute, minute))


@dataclass
class IncomerForecast:
    receiving_lower_mw: float = inf
    unproven_minutes: int = 0
    first_unproven_minute: int | None = None
    nominal_export_minutes: int = 0
    first_nominal_export_minute: int | None = None
    nominal_import_mwh: float = 0
    nominal_export_mwh: float = 0
    nominal_absolute_q_mvarh: float = 0
    forecast_unproven_ranges: list[tuple[int, int]] = field(default_factory=list[tuple[int, int]])
    nominal_export_ranges: list[tuple[int, int]] = field(default_factory=list[tuple[int, int]])

    def record(self, minute: int, lower_mw: float, active_mw: float, reactive_mvar: float) -> None:
        self.receiving_lower_mw = min(self.receiving_lower_mw, lower_mw)
        if lower_mw < 0:
            self.unproven_minutes += 1
            append_minute(self.forecast_unproven_ranges, minute)
            if self.first_unproven_minute is None:
                self.first_unproven_minute = minute
        if active_mw < 0:
            self.nominal_export_minutes += 1
            append_minute(self.nominal_export_ranges, minute)
            if self.first_nominal_export_minute is None:
                self.first_nominal_export_minute = minute
        self.nominal_import_mwh += max(0.0, active_mw) / 60
        self.nominal_export_mwh += max(0.0, -active_mw) / 60
        self.nominal_absolute_q_mvarh += abs(reactive_mvar) / 60

    def report(self) -> dict[str, object]:
        apparent = hypot(self.nominal_import_mwh, self.nominal_absolute_q_mvarh)
        return {
            "minimum_receiving_mw_lower": self.receiving_lower_mw,
            "forecast_unproven_minutes": self.unproven_minutes,
            "first_forecast_unproven_minute": self.first_unproven_minute,
            "forecast_unproven_minute_ranges": self.forecast_unproven_ranges,
            "nominal_export_minutes": self.nominal_export_minutes,
            "first_nominal_export_minute": self.first_nominal_export_minute,
            "nominal_export_minute_ranges": self.nominal_export_ranges,
            "nominal_import_mwh": self.nominal_import_mwh,
            "nominal_export_mwh": self.nominal_export_mwh,
            "nominal_absolute_q_mvarh": self.nominal_absolute_q_mvarh,
            "nominal_power_factor": self.nominal_import_mwh / apparent if apparent else None,
        }


def redistribution_capacity(
    region: ClusterRegionDomain,
    forecast: ClusterForecast,
    state: DeviceState,
    downstream: tuple[tuple[int, ...], ...],
    resource_axes: tuple[tuple[int, ...], ...],
    margin_mw: float,
) -> tuple[str, float]:
    """Screen static active redistribution under fixed Q and PCS power."""
    total_low = total_high = original = Fraction(0)
    for buses, axes in zip(downstream, resource_axes, strict=True):
        fixed = sum((Fraction(forecast.load_p_mw[bus].low) for bus in buses), Fraction(0))
        minimum = maximum = Fraction(0)
        for i in axes:
            device = region.devices.resources[i]
            if device.kind not in ("wind", "pv"):
                fixed -= Fraction(state.p_mw[i])
                continue
            q = abs(Fraction(state.q_mvar[i]))
            q_limited = sqrt_bounds(max(Fraction(0), Fraction(device.s_mva) ** 2 - q**2))[0]
            limit = min(Fraction(device.p.high), Fraction(forecast.available_mw[i]), q_limited)
            floor = Fraction(device.p.low)
            if device.q_over_p is not None and q:
                if not device.q_over_p:
                    return "fixed_reactive_output_unproven", 0.0
                floor = max(floor, q / Fraction(device.q_over_p))
            if floor > limit:
                return "fixed_reactive_output_unproven", 0.0
            maximum += limit
            minimum += floor
            original += Fraction(state.p_mw[i])
        maximum = min(maximum, fixed - Fraction(margin_mw))
        if minimum > maximum:
            return "feeder_needs_other_adjustment", 0.0
        total_low += minimum
        total_high += maximum
    if original < total_low:
        return "fixed_reactive_output_unproven", 0.0
    return (
        ("preserve_total_generation", 0.0)
        if original <= total_high
        else ("reduce_total_generation", lower(original - total_high))
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--region", required=True)
    parser.add_argument("--receiving-branch", type=int, nargs="+", default=[])
    parser.add_argument("--parent-branch", type=int, nargs="+", default=[])
    parser.add_argument("--redistribution-margin-mw", type=float)
    parser.add_argument("--bridge-report", type=Path)
    parser.add_argument("--bridge-case", default="adaptive")
    parser.add_argument("--absolute-window", type=int, nargs=2, metavar=("START", "STOP"))
    args = parser.parse_args()
    code_hash = source_digest()
    stream = cast(ArchiveStream, import_module("ijson"))

    def load(prefix: str) -> object:
        with args.archive.open("rb") as source:
            return next(stream.items(source, prefix, use_float=True))

    archive_hash = sha256()
    with args.archive.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            archive_hash.update(chunk)
    digest = archive_hash.hexdigest()
    continuation = "initial_continuation"
    offset = 0
    bridge_end: int | None = None
    if args.bridge_report is not None:
        report = json.loads(args.bridge_report.read_bytes())
        bridge = report["cases"][args.bridge_case]
        if digest != bridge["scoped_plan_sha256"]:
            raise ValueError("archived source does not match the scoped bridge report")
        start, end = map(int, report["window"])
        continuation = "continuation"
        offset = start
        bridge_end = end - start
    domain = ClusterSafetyDomain.model_validate(load("domain"))
    context = load(f"{continuation}.context_id")
    start_minute = int(cast(int, load(f"{continuation}.start_minute")))
    final_minute = int(cast(int, load(f"{continuation}.valid_until_minute")))
    if (
        context != domain.context_id
        or not 0 <= start_minute < final_minute
        or (bridge_end is not None and final_minute not in (bridge_end, bridge_end + 1))
    ):
        raise ValueError("archived continuation context or clock differs")
    source_start, source_stop = offset + start_minute, offset + final_minute
    start, stop = args.absolute_window or (source_start, source_stop)
    if not source_start <= start < stop <= source_stop:
        parser.error("the requested absolute window lies outside the archived continuation")
    region_index, region = next(
        (i, member) for i, member in enumerate(domain.regions) if member.region == args.region
    )
    network = region.network
    requested: set[int] = set(args.receiving_branch)
    parent_requested: set[int] = set(args.parent_branch)
    selected = requested | parent_requested
    if not selected or any(not 0 <= i < len(network.branches) for i in selected):
        raise ValueError("metered branch is outside the regional network")
    reviews = {i: IncomerForecast() for i in sorted(requested)}
    parent_reviews = {i: IncomerForecast() for i in sorted(parent_requested)}
    margin = args.redistribution_margin_mw
    redistribution_ranges: dict[str, list[tuple[int, int]]] = {}
    redistribution_max_reduction = 0.0
    if margin is not None:
        roots = {i for i, branch in enumerate(network.branches) if branch.parent == network.slack}
        if not isfinite(margin) or margin < 0 or requested != roots:
            raise ValueError(
                "redistribution screen needs all root feeders and a nonnegative MW margin"
            )
    subtrees = downstream_buses(network)
    downstream = tuple(subtrees[i] for i in reviews)
    coordinates = tuple(network.buses.index(device.bus) for device in region.devices.resources)
    if margin is not None and network.slack in coordinates:
        raise ValueError("redistribution screen does not cover resources at the root bus")
    resource_axes = tuple(
        tuple(i for i, bus in enumerate(coordinates) if bus in buses) for buses in downstream
    )
    boxes = TypeAdapter(tuple[DeviceBox, ...]).validate_python(load(f"{continuation}.initial"))
    before = boxes[region_index]
    expected = start_minute
    with args.archive.open("rb") as source:
        for raw in stream.items(source, f"{continuation}.steps.item", use_float=True):
            step = JointPathCertificate.model_validate(raw)
            if step.minute != expected:
                raise ValueError("archived continuation has a missing or unordered minute")
            forecast = region.forecasts[step.minute]
            after = step.endpoints[region_index]
            if not start <= offset + step.minute < stop:
                before = after
                expected += 1
                continue
            p0, q0 = cluster_nodal_demands(region, before, forecast)
            p1, _ = cluster_nodal_demands(region, after, forecast)
            bounds = receiving_active_lower_bounds(
                network, p0, p1, step.networks[region_index].branch_current_pu_bounds
            )
            point = radial_point_observation(
                network,
                tuple((value.low + value.high) / 2 for value in p0),
                tuple((value.low + value.high) / 2 for value in q0),
                branch_powers=True,
            )
            for index, review in reviews.items():
                review.record(
                    offset + step.minute + 1,
                    bounds[index],
                    point.receiving_p_mw[index],
                    point.receiving_q_mvar[index],
                )
            if parent_reviews:
                parent_bounds = parent_terminal_import_lower_bounds(
                    network, p0, p1, step.networks[region_index].branch_current_pu_bounds
                )
                for index, review in parent_reviews.items():
                    review.record(
                        offset + step.minute + 1,
                        parent_bounds[index],
                        -point.sending_p_mw[index],
                        -point.sending_q_mvar[index],
                    )
            if margin is not None and any(bounds[i] < 0 for i in reviews):
                how, reduction = redistribution_capacity(
                    region,
                    forecast,
                    midpoint_state(before),
                    downstream,
                    resource_axes,
                    margin,
                )
                append_minute(redistribution_ranges.setdefault(how, []), offset + expected + 1)
                redistribution_max_reduction = max(redistribution_max_reduction, reduction)
            before = after
            expected += 1
    if expected != final_minute:
        raise ValueError("archived continuation does not cover its declared horizon")
    result = {
        "scope": "archived_forecast_and_minute_opening_ac_points",
        "archive_sha256": digest,
        "code_sha256": code_hash,
        "parser": f"ijson {metadata.version('ijson')}",
        "physical_context_id": domain.context_id,
        "region": region.region,
        "absolute_window": [start, stop],
        "forecast_minutes": stop - start,
        **(
            {
                "redistribution_screen": {
                    "margin_mw": margin,
                    "selection": "minutes_without_proven_receiving_at_one_or_more_roots",
                    "scope": "fixed_q_and_storage_static_lossless_net_demand_limits",
                    "min_generation_reduction_max_mw": redistribution_max_reduction,
                    "minute_ranges_by_outcome": redistribution_ranges,
                }
            }
            if margin is not None
            else {}
        ),
        "receiving": {
            network.buses[network.branches[i].child]: {
                "branch_index": i,
                **review.report(),
            }
            for i, review in reviews.items()
        },
        **(
            {
                "parent_terminal": {
                    str(i): {
                        "branch_index": i,
                        "station_bus": network.buses[network.branches[i].parent],
                        "remote_bus": network.buses[network.branches[i].child],
                        **review.report(),
                    }
                    for i, review in parent_reviews.items()
                }
            }
            if parent_reviews
            else {}
        ),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(result, output, ensure_ascii=False, indent=2, allow_nan=False)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False), flush=True)


if __name__ == "__main__":
    main()

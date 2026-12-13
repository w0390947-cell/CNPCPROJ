"""Integrate certified native PCC intervals in a matched cluster archive."""

import argparse
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from fractions import Fraction
from gzip import open as gzip_open
from hashlib import sha256
from pathlib import Path
from typing import TypedDict

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.kernel.enclosures import lower, sqrt_bounds, upper
from oilfield_energy.modules.power_flow.contracts import RadialEnvelope
from oilfield_energy.modules.resources.contracts import DeviceState
from oilfield_energy.modules.studies.contracts import SampledNetworkMetrics, SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import bind_cluster_domain
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterSafetyDomain,
    ClusterSafetyStep,
)
from tools.measure_yanan_cluster_objectives import prepare_yanan_objective_case


class ExchangeEvidence(TypedDict):
    minimum_p_mw: float | None
    import_lower_mwh: float
    absolute_q_upper_mvarh: float
    integrated_power_factor_lower: float | None
    receiving_unproven_intervals: int


@dataclass
class ExchangeBounds:
    """Integrate one-second receiving P and absolute Q enclosures."""

    minimum_p_mw: Fraction | None = None
    import_lower_mwh: Fraction = Fraction(0)
    absolute_q_upper_mvarh: Fraction = Fraction(0)
    receiving_unproven_intervals: int = 0

    def add(self, active_lower: Fraction, reactive_low: Fraction, reactive_high: Fraction) -> None:
        if self.minimum_p_mw is None or active_lower < self.minimum_p_mw:
            self.minimum_p_mw = active_lower
        self.import_lower_mwh += max(Fraction(0), active_lower) / 3600
        self.absolute_q_upper_mvarh += max(abs(reactive_low), abs(reactive_high)) / 3600
        self.receiving_unproven_intervals += int(active_lower < 0)

    def report(self) -> ExchangeEvidence:
        p, q = self.import_lower_mwh, self.absolute_q_upper_mvarh
        apparent = sqrt_bounds(p * p + q * q)[1]
        return {
            "minimum_p_mw": None if self.minimum_p_mw is None else lower(self.minimum_p_mw),
            "import_lower_mwh": lower(p),
            "absolute_q_upper_mvarh": upper(q),
            "integrated_power_factor_lower": lower(p / apparent) if apparent else None,
            "receiving_unproven_intervals": self.receiving_unproven_intervals,
        }


@dataclass
class NetworkBounds:
    minimum_voltage_pu: float = float("inf")
    maximum_voltage_pu: float = -float("inf")
    maximum_branch_loading: float = 0.0
    voltage_unproven_intervals: int = 0
    capacity_unproven_intervals: int = 0

    def add(self, interval: SampledNetworkMetrics, network: RadialEnvelope) -> None:
        if len(interval.voltage_bounds_pu) != len(network.buses) or len(
            interval.branch_mva_upper
        ) != len(network.branches):
            raise ValueError("native interval lacks the declared voltage and branch axes")
        lo = min(value.low for value in interval.voltage_bounds_pu)
        hi = max(value.high for value in interval.voltage_bounds_pu)
        branch_loading = max(
            (
                Fraction(value) / Fraction(edge.rating_mva)
                for value, edge in zip(interval.branch_mva_upper, network.branches, strict=True)
            ),
            default=Fraction(0),
        )
        self.minimum_voltage_pu = min(self.minimum_voltage_pu, lo)
        self.maximum_voltage_pu = max(self.maximum_voltage_pu, hi)
        self.maximum_branch_loading = max(self.maximum_branch_loading, upper(branch_loading))
        self.voltage_unproven_intervals += int(
            lo < network.voltage_min_pu or hi > network.voltage_max_pu
        )
        self.capacity_unproven_intervals += int(branch_loading > 1)


def audit_native_pcc(
    archive: Path, domain: ClusterSafetyDomain, expected_records: int,
    *,
    on_step: Callable[[ClusterSafetyStep], None] | None = None,
) -> dict[str, object]:
    """Check stored AC coverage and integrate the regional and joint PCC bounds."""
    regional = {row.region: ExchangeBounds() for row in domain.regions}
    limits = {row.region: NetworkBounds() for row in domain.regions}
    joint = ExchangeBounds()
    previous: tuple[DeviceState, ...] | None = None
    count = 0
    with gzip_open(archive, "rb") as stream:
        for count, raw in enumerate(stream, 1):
            row = ClusterSafetyStep.model_validate_json(raw)
            if (
                row.minute != count - 1
                or (previous is not None and row.before != previous)
                or row.external_continuation != "certified"
                or row.external_failure
                or len(row.simulation) != len(regional)
            ):
                raise ValueError(f"cluster minute {count} lacks a contiguous native record")
            associated = tuple(
                zip(domain.regions, row.simulation, row.before, row.after, strict=True)
            )
            for region, trace, before, after in associated:
                external = trace.external
                if (
                    trace.context_id != domain.context_id
                    or trace.failure
                    or trace.start_seconds != row.minute * 60
                    or external is None
                    or external.policy.step_seconds != 1
                    or external.bus_ids != region.network.buses
                    or external.resource_ids
                    != tuple(r.resource_id for r in region.devices.resources)
                    or len(trace.interval_certified) != 60
                    or len(trace.interval_network) != 60
                    or not all(trace.interval_certified)
                    or trace.device.samples[0].state != before
                    or trace.device.samples[-1].state != after
                ):
                    raise ValueError(
                        f"cluster minute {count} lacks native AC coverage for {region.region}"
                    )
            for metrics in zip(
                *(trace.interval_network for _, trace, _, _ in associated), strict=True
            ):
                p = q_low = q_high = Fraction(0)
                for region, interval in zip(domain.regions, metrics, strict=True):
                    active, reactive = interval.pcc_p_mw, interval.pcc_q_mvar
                    if interval.status != "certified" or active is None or reactive is None:
                        raise ValueError(f"cluster minute {count} is missing PCC interval bounds")
                    regional[region.region].add(
                        Fraction(active.low), Fraction(reactive.low), Fraction(reactive.high)
                    )
                    limits[region.region].add(interval, region.network)
                    p += Fraction(active.low)
                    q_low += Fraction(reactive.low)
                    q_high += Fraction(reactive.high)
                joint.add(p, q_low, q_high)
            previous = row.after
            if on_step is not None:
                on_step(row)
    if count != expected_records or not count:
        raise ValueError("cluster archive does not cover the requested window")
    return {
        "recorded_certified_intervals_per_region": count * 60,
        "regional_pcc": {key: value.report() for key, value in regional.items()},
        "aggregate_pcc": joint.report(),
        "regional_network": {key: asdict(value) for key, value in limits.items()},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bridge_report", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--case", default="adaptive")
    parser.add_argument("--joined-day", action="store_true", help="audit the complete joined-controller report")
    parser.add_argument("--catalog", type=Path, default=Path("artifacts/research-versions"))
    args = parser.parse_args()
    report_raw = args.bridge_report.read_bytes()
    report = json.loads(report_raw)
    if args.joined_day:
        meta = report["native_step_archive"]
        frozen, _, prepared = prepare_yanan_objective_case(
            args.catalog, SecondInputPolicy.model_validate(report["input_policy"]),
        )
        domain = bind_cluster_domain(prepared.domain)
        start, stop = 0, report["day_minutes"]
        expected_context = report["context_id"]
        if (
            report["failure"] is not None
            or frozen.revision != report["original_case_sha256"]
            or report["verified_and_metered_minutes"] != stop
            or len(domain.regions[0].forecasts) != stop
        ):
            raise ValueError("joined-controller report lacks the calibrated complete day")
    else:
        bridge = report["cases"][args.case]
        meta = bridge["native_step_archive"]
        plan_path = args.bridge_report.with_name(bridge["scoped_plan_file"])
        plan_raw = plan_path.read_bytes()
        if sha256(plan_raw).hexdigest() != bridge["scoped_plan_sha256"]:
            raise ValueError("scoped plan checksum differs from the bridge report")
        domain = ClusterSafetyDomain.model_validate(json.loads(plan_raw)["domain"])
        start, stop = report["window"]
        expected_context = report["scope_context_id"]
    archive = args.bridge_report.with_name(meta["file"])
    with archive.open("rb") as stream:
        archive_hash = sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            archive_hash.update(block)
    if (
        archive_hash.hexdigest() != meta["sha256"]
        or meta["format"] != "cluster-safety-step-jsonl-gzip"
        or stop - start != meta["records"]
        or domain.context_id != expected_context
    ):
        raise ValueError("native archive, forecast scope and report differ")
    result = audit_native_pcc(archive, domain, stop - start)
    result.update(
        {
            "scope": "continuous_native_window_pcc_enclosures",
            "absolute_window": [start, stop],
            "report_sha256": sha256(report_raw).hexdigest(),
            "archive_sha256": archive_hash.hexdigest(),
            "code_sha256": source_digest(),
            "experiment_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        }
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()

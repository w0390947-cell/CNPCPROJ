"""Check continuous AC on the native fixed-command trajectory of the joined day."""

import argparse
import json
from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from oilfield_energy.modules.power_flow.api import require_ac_certificate
from oilfield_energy.modules.power_flow.contracts import (
    ACBoxCertificate,
    NetworkEnvelopeFailure,
    PowerFactorEnvelopeFailure,
    PowerInterval,
)
from oilfield_energy.modules.resources.api import execute_available_path
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import (
    bind_cluster_domain,
    certify_joint_pcc,
    cluster_model_at,
)
from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyDomain
from tools.measure_yanan_cluster_objectives import prepare_yanan_objective_case

from .certify_cluster_day_terminals import load_joined_day
from .cluster_native_ac import (
    NativeDemandPath,
    NodalPoint,
    enclose_native_demands,
    native_demand_path,
)


@dataclass(frozen=True)
class JointAcBounds:
    regions: tuple[ACBoxCertificate, ...]
    p_mw: PowerInterval


@dataclass
class NativeAcSummary:
    regional_checks: int = 0
    opening_checks: int = 0
    minimum_import_mw: float | None = None
    maximum_import_mw: float | None = None
    minimum_voltage_pu: float | None = None
    maximum_voltage_pu: float | None = None
    group_widths: Counter[int] = field(default_factory=Counter[int])

    def record(self, bounds: JointAcBounds) -> None:
        lo = min(value.low for cert in bounds.regions for value in cert.voltage_bounds)
        hi = max(value.high for cert in bounds.regions for value in cert.voltage_bounds)
        self.minimum_voltage_pu = (
            lo if self.minimum_voltage_pu is None else min(self.minimum_voltage_pu, lo)
        )
        self.maximum_voltage_pu = (
            hi if self.maximum_voltage_pu is None else max(self.maximum_voltage_pu, hi)
        )
        p = bounds.p_mw
        self.minimum_import_mw = (
            p.low if self.minimum_import_mw is None else min(self.minimum_import_mw, p.low)
        )
        self.maximum_import_mw = (
            p.high if self.maximum_import_mw is None else max(self.maximum_import_mw, p.high)
        )

    def certify_minute(
        self,
        domain: ClusterSafetyDomain,
        paths: tuple[NativeDemandPath, ...],
        minute: int,
        width: int,
    ) -> None:
        def enclose(trajectories: tuple[tuple[NodalPoint, ...], ...]) -> JointAcBounds:
            certificates: list[ACBoxCertificate] = []
            active: list[PowerInterval] = []
            reactive: list[PowerInterval] = []
            for region, trajectory in zip(domain.regions, trajectories, strict=True):
                self.regional_checks += 1
                cert = enclose_native_demands(region.network, trajectory)
                p, q = require_ac_certificate(
                    cert, region.region, minute, region.network.pf_min, "native AC unproven"
                )
                certificates.append(cert)
                active.append(p)
                reactive.append(q)
            aggregate, _ = certify_joint_pcc(
                tuple(active), tuple(reactive), domain.import_limit_mw, domain.pf_target, minute
            )
            return JointAcBounds(tuple(certificates), aggregate)

        def cover(lo: int, hi: int) -> None:
            try:
                certificate = enclose(tuple(path.continuous[lo : hi + 1] for path in paths))
            except (NetworkEnvelopeFailure, PowerFactorEnvelopeFailure) as error:
                if hi - lo == 1:
                    raise ValueError(
                        f"unproven native interval [{lo}, {hi}] seconds: {error}"
                    ) from error
                midpoint = (lo + hi) // 2
                cover(lo, midpoint)
                cover(midpoint, hi)
            else:
                self.record(certificate)
                self.group_widths[hi - lo] += 1

        for start in range(0, 60, width):
            cover(start, min(start + width, 60))
        if any(path.next_opening != path.continuous[-1] for path in paths):
            try:
                opening = enclose(tuple((path.next_opening, path.next_opening) for path in paths))
            except (NetworkEnvelopeFailure, PowerFactorEnvelopeFailure) as error:
                raise ValueError(f"unproven right boundary at second 60: {error}") from error
            self.record(opening)
            self.opening_checks += 1


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("daylight_report", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--catalog", type=Path, default=Path("artifacts/research-versions"))
    parser.add_argument("--window", nargs=2, type=int)
    parser.add_argument("--group-seconds", type=int, default=30)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    width: int = args.group_seconds
    if not 1 <= width <= 60:
        parser.error("choose a group width between 1 and 60 seconds")

    started = perf_counter()
    policy = SecondInputPolicy(step_seconds=1)
    frozen, _, prepared = prepare_yanan_objective_case(args.catalog, policy)
    domain = bind_cluster_domain(prepared.domain)
    joined = load_joined_day(args.archive, args.daylight_report, domain, frozen.revision)
    start, stop = args.window if args.window else (0, len(joined.commands))
    if not 0 <= start < stop <= len(joined.commands):
        parser.error("choose a nonempty window within the joined day")
    states = tuple(region.initial for region in domain.regions)
    summary = NativeAcSummary()
    interventions = dict.fromkeys((region.region for region in domain.regions), 0)
    checked = 0
    failure: dict[str, object] | None = None
    for minute in range(stop):
        try:
            cycles = prepared.external(minute)
            if any(cycle.start_second != minute * 60 or cycle.event_ids for cycle in cycles):
                raise ValueError("unexpected absolute clock or scenario event")
            traces = tuple(
                execute_available_path(
                    cluster_model_at(region, minute),
                    state,
                    command,
                    tuple(sample.available_mw for sample in cycle.samples),
                    step_seconds=1,
                )
                for region, state, command, cycle in zip(
                    domain.regions, states, joined.commands[minute], cycles, strict=True
                )
            )
            states = tuple(trace.samples[-1].state for trace in traces)
            if minute < start:
                continue
            paths = tuple(
                native_demand_path(region, trace, cycle)
                for region, trace, cycle in zip(domain.regions, traces, cycles, strict=True)
            )
            summary.certify_minute(domain, paths, minute, width)
            for region, trace in zip(domain.regions, traces, strict=True):
                interventions[region.region] += len(trace.interventions)
        except (ValueError, ArithmeticError) as error:
            failure = {"minute": minute, "reason": str(error)}
            break
        checked += 1
        if checked % 120 == 0:
            print(f"Checked {checked}/{stop - start} minutes", flush=True)

    source = Path(__file__)
    payload = {
        "scope": "joined_frozen_day_fixed_command_native_continuous_ac",
        "context_id": domain.context_id,
        "original_case_sha256": frozen.revision,
        "original_proof_sha256": joined.original_proof_sha256,
        "daylight_report_sha256": joined.daylight_report_sha256,
        "daylight_plan_sha256": joined.daylight_plan_sha256,
        "code_sha256": frozen.code_sha256,
        "script_sha256": sha256(source.read_bytes()).hexdigest(),
        "trajectory_sha256": sha256(
            source.with_name("cluster_native_ac.py").read_bytes()
        ).hexdigest(),
        "runtime_versions": frozen.runtime_versions,
        "window": (start, stop),
        "checked_minutes": checked,
        "fully_checked_joint_intervals": checked * 60,
        "maximum_group_seconds": width,
        "accepted_group_width_counts": summary.group_widths,
        "regional_ac_checks": summary.regional_checks,
        "separate_right_boundary_checks": summary.opening_checks,
        "import_mw_bounds": (summary.minimum_import_mw, summary.maximum_import_mw),
        "voltage_pu_bounds": (summary.minimum_voltage_pu, summary.maximum_voltage_pu),
        "device_interventions_by_region": interventions,
        "failure": failure,
        "elapsed_seconds": perf_counter() - started,
    }
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(payload, stream, indent=2, ensure_ascii=False, allow_nan=False)
    print(f"Recorded {checked} checked minutes in {args.output}", flush=True)
    if failure is not None:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

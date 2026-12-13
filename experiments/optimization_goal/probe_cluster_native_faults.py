"""Exercise observation loss, stale samples and a PV drop on a scoped cluster archive."""

import argparse
import json
from collections.abc import Callable
from gzip import open as gzip_open
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from oilfield_energy.bootstrap.adapters.runtime_versions import research_runtime
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.resources.contracts import DeviceState
from oilfield_energy.modules.studies.contracts import ExternalCycle
from oilfield_energy.workflows.cluster_execution.api import ClusterSafetyController
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterContinuation,
    ClusterSafetyDomain,
    ClusterSafetyStep,
)


def observed_cycles(step: ClusterSafetyStep) -> tuple[ExternalCycle, ...]:
    cycles = tuple(
        trace.external for trace in step.simulation if trace.external is not None
    )
    if len(cycles) != len(step.observed) or any(
        cycle.policy.step_seconds != 1 for cycle in cycles
    ):
        raise ValueError("the probe needs one-second input from every region")
    return cycles


def inject_pv_shortfall(
    domain: ClusterSafetyDomain,
    states: tuple[DeviceState, ...],
    external: tuple[ExternalCycle, ...],
    region_name: str,
) -> tuple[int, int, float, tuple[ExternalCycle, ...]]:
    """Remove the available power of the selected online PV at samples 20–29."""
    axis = next(
        i for i, region in enumerate(domain.regions) if region.region == region_name
    )
    resources = domain.regions[axis].devices.resources
    device = max(
        (i for i, resource in enumerate(resources) if resource.kind == "pv"),
        key=lambda i: states[axis].p_mw[i],
    )
    cycle = external[axis]
    if cycle.policy.step_seconds != 1:
        raise ValueError("the shortfall is defined on the native one-second samples")
    samples = list(cycle.samples)
    original_peak = max(sample.available_mw[device] for sample in samples[20:30])
    if states[axis].p_mw[device] <= 0 or original_peak <= 0:
        raise ValueError("the archived region lacks online PV for the shortfall")
    for second_index in range(20, 30):
        availability = list(samples[second_index].available_mw)
        availability[device] = 0.0
        samples[second_index] = samples[second_index].model_copy(
            update={"available_mw": tuple(availability)}
        )
    altered = cycle.model_copy(update={"samples": tuple(samples)})
    return (
        axis,
        device,
        original_peak,
        (*external[:axis], altered, *external[axis + 1 :]),
    )


def expect_rejection(
    controller: ClusterSafetyController, operation: Callable[[], ClusterSafetyStep]
) -> str:
    before = (
        controller.minute,
        controller.states,
        controller.plan,
        tuple(controller.steps),
    )
    try:
        operation()
    except ValueError as error:
        after = (
            controller.minute,
            controller.states,
            controller.plan,
            tuple(controller.steps),
        )
        if after != before or controller.failure:
            raise ValueError(
                "observation rejection changed the active state or plan"
            ) from error
        return str(error)
    raise ValueError("invalid observation unexpectedly advanced the controller")


def require_nominal_result(
    actual: ClusterSafetyStep, expected: ClusterSafetyStep
) -> None:
    if (
        actual.commands != expected.commands
        or actual.before != expected.before
        or actual.after != expected.after
        or actual.simulation != expected.simulation
        or actual.external_continuation != "certified"
    ):
        raise ValueError(
            f"minute {actual.minute} differs from the archived nominal execution"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive_report", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--case", default="adaptive")
    parser.add_argument("--region", default="SHAJI")
    args = parser.parse_args()
    started = perf_counter()
    report_path: Path = args.archive_report
    report_raw = report_path.read_bytes()
    report = json.loads(report_raw)
    selected = report["cases"][args.case]
    plan_raw = report_path.with_name(selected["scoped_plan_file"]).read_bytes()
    plan_hash = sha256(plan_raw).hexdigest()
    if plan_hash != selected["scoped_plan_sha256"]:
        raise ValueError("scoped plan digest differs from the report")
    plan_data = json.loads(plan_raw)
    domain = ClusterSafetyDomain.model_validate(plan_data["domain"])
    plan = ClusterContinuation.model_validate(plan_data["continuation"])
    if domain.context_id != report["scope_context_id"]:
        raise ValueError("scoped input differs from the recorded context")
    archive = selected["native_step_archive"]
    archive_path = report_path.with_name(archive["file"])
    archive_hash = sha256(archive_path.read_bytes()).hexdigest()
    if archive_hash != archive["sha256"]:
        raise ValueError("native step digest differs from the report")
    with gzip_open(archive_path, "rb") as stream:
        first, second = (
            ClusterSafetyStep.model_validate_json(stream.readline()) for _ in range(2)
        )
    if (first.minute, second.minute) != (0, 1):
        raise ValueError("the archive does not start at the local controller clock")

    controller = ClusterSafetyController(domain, build_finite_backup=lambda _: plan)
    backup = controller.advance(
        first.observed,
        None,
        "injected loss of economic proposal",
        external=observed_cycles(first),
    )
    if backup.source != "backup":
        raise ValueError(
            "controller did not apply its certified backup without a proposal"
        )
    require_nominal_result(backup, first)
    second_cycles = observed_cycles(second)
    missing = expect_rejection(
        controller,
        lambda: controller.advance(second.observed[:-1], None, external=second_cycles),
    )
    stale_cycles = tuple(
        cycle.model_copy(update={"start_second": 0}) for cycle in second_cycles
    )
    stale = expect_rejection(
        controller,
        lambda: controller.advance(second.observed, None, external=stale_cycles),
    )
    recovered = controller.advance(second.observed, None, external=second_cycles)
    require_nominal_result(recovered, second)

    # Use a separate controller so the injected drop cannot affect the nominal recovery.
    disturbed = ClusterSafetyController(domain, build_finite_backup=lambda _: plan)
    axis, device, original_peak, cycles = inject_pv_shortfall(
        domain, first.before, observed_cycles(first), args.region
    )
    resource = domain.regions[axis].devices.resources[device]
    fault = disturbed.advance(first.observed, None, external=cycles)
    interventions = len(fault.simulation[axis].device.interventions)
    if interventions == 0:
        raise ValueError(
            "the injected PV shortfall did not exercise the device intervention"
        )
    retry_reason = None
    if fault.external_continuation == "unproven":
        try:
            disturbed.advance(second.observed, None, external=second_cycles)
        except ValueError as error:
            retry_reason = str(error)
        if retry_reason != fault.external_failure or disturbed.minute != 1:
            raise ValueError(
                "an unproven continuation did not latch at the completed minute"
            )
    elif fault.external_continuation != "certified" or disturbed.failure:
        raise ValueError("the PV shortfall produced no explicit continuation outcome")

    result = {
        "scope": "fault_injection_on_archived_six_region_engineering_simulation",
        "context_id": domain.context_id,
        "original_window_start_minute": report["window"][0],
        "archive_report_sha256": sha256(report_raw).hexdigest(),
        "scoped_plan_sha256": plan_hash,
        "native_step_archive_sha256": archive_hash,
        "source_sha256": source_digest(),
        "experiment_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "runtime_versions": research_runtime(),
        "elapsed_seconds": perf_counter() - started,
        "sampling_step_seconds": 1,
        "proposal_loss": {
            "command_source": backup.source,
            "same_as_archived_trajectory": True,
        },
        "missing_observation": {"rejection": missing, "state_unchanged": True},
        "stale_observation_clock": {"rejection": stale, "state_unchanged": True},
        "observation_recovery": {
            "same_as_archived_trajectory": True,
            "minute": recovered.minute,
        },
        "nominal_certified_intervals_by_region": {
            region.region: sum(a.interval_certified) + sum(b.interval_certified)
            for region, a, b in zip(
                domain.regions, backup.simulation, recovered.simulation, strict=True
            )
        },
        "pv_shortfall": {
            "region": args.region,
            "resource_id": resource.resource_id,
            "changed_samples_second": [20, 29],
            "original_peak_availability_mw": original_peak,
            "injected_availability_mw": 0.0,
            "device_interventions": interventions,
            "certified_intervals_by_region": {
                region.region: sum(trace.interval_certified)
                for region, trace in zip(domain.regions, fault.simulation, strict=True)
            },
            "continuation": fault.external_continuation,
            "reason": fault.external_failure,
            "rejected_next_minute_reason": retry_reason,
        },
    }
    with args.output.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()

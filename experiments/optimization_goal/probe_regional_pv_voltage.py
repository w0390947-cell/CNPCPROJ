"""Check recorded and counterfactual PV dispatch at archived AC operating points."""

import argparse
import json
from hashlib import file_digest, sha256
from importlib import import_module
from pathlib import Path
from typing import cast

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.power_flow.api import certify_ac_box, receiving_active_lower_bounds
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.api import (
    active_power_limits_at_q,
    point_box,
    validate_device_box,
)
from oilfield_energy.modules.resources.contracts import MultiDeviceModel, MultiDeviceState
from oilfield_energy.modules.studies.contracts import ExternalSample
from oilfield_energy.workflows.single_execution.contracts import UnifiedDomain, UnifiedStep

from .audit_cluster_incomers import ArchiveStream


def _point(
    domain: UnifiedDomain, external: ExternalSample, state: MultiDeviceState, branches: tuple[int, ...],
) -> dict[str, object]:
    validate_device_box(domain.devices, point_box(state))
    p, q = list(external.load_p_mw), list(external.load_q_mvar)
    for resource, active, reactive in zip(domain.devices.resources, state.p_mw, state.q_mvar, strict=True):
        bus = domain.network.buses.index(resource.bus)
        p[bus] -= active
        q[bus] -= reactive
    active_box = tuple(PowerInterval(low=x, high=x) for x in p)
    reactive_box = tuple(PowerInterval(low=x, high=x) for x in q)
    certificate = certify_ac_box(domain.network, active_box, reactive_box)
    receiving = receiving_active_lower_bounds(
        domain.network, active_box, active_box, certificate.branch_current_pu_bounds,
    )
    return {
        "certified": certificate.certified and all(receiving[i] >= 0 for i in branches),
        "reason": certificate.reason or (
            "required line receiving unproven" if any(receiving[i] < 0 for i in branches) else ""
        ),
        "voltage_max_pu": max((row.high for row in certificate.voltage_bounds), default=None),
        "pcc_p_mw": certificate.pcc_p_mw,
        "pcc_q_mvar": certificate.pcc_q_mvar,
        "receiving_lower_mw": {i: receiving[i] for i in branches},
    }


def _screen(
    domain: UnifiedDomain, step: UnifiedStep, model: MultiDeviceModel, branches: tuple[int, ...],
) -> dict[str, object]:
    trace = step.simulation
    if (
        trace is None or trace.external is None or not isinstance(step.before, MultiDeviceState)
        or trace.external.bus_ids != domain.network.buses
        or trace.external.resource_ids != tuple(resource.resource_id for resource in model.resources)
        or not trace.interval_certified or not all(trace.interval_certified)
    ):
        raise ValueError(f"invalid native minute {step.step}")
    external, state = trace.external.samples[0], step.before
    pv = tuple(i for i, resource in enumerate(model.resources) if resource.kind == "pv")
    svg = tuple(i for i, resource in enumerate(model.resources) if resource.kind == "svg")
    active = list(state.p_mw)
    for i in pv:
        _, upper = active_power_limits_at_q(model.resources[i], state.q_mvar[i])
        active[i] = min(external.available_mw[i], upper)
    full_pv = state.model_copy(update={"p_mw": tuple(active)})
    original = _point(domain, external, state, branches)
    fixed = _point(domain, external, full_pv, branches)
    witness = None
    if not fixed["certified"]:
        # Scan the installed range one SVG at a time. This screen can find a witness.
        # A failed scan gives no upper bound on the feasible output.
        for i in svg:
            resource = model.resources[i]
            candidates = tuple(resource.q.low + n * (resource.q.high - resource.q.low) / 20 for n in range(21))
            for q in sorted(candidates, key=lambda value: abs(value - state.q_mvar[i])):
                reactive = list(state.q_mvar)
                reactive[i] = q
                q_alternative = full_pv.model_copy(update={"q_mvar": tuple(reactive)})
                p_low, p_high = active_power_limits_at_q(resource, q)
                if not p_low <= active[i] <= p_high:
                    continue
                point = _point(domain, external, q_alternative, branches)
                if point["certified"]:
                    witness = {"svg": resource.resource_id, "q_mvar": q, "point": point}
                    break
            if witness is not None:
                break
    return {
        "minute": step.step, "recorded_pv_mw": sum(state.p_mw[i] for i in pv),
        "installed_pv_available_mw": sum(active[i] for i in pv),
        "recorded_svg_q_mvar": {model.resources[i].resource_id: state.q_mvar[i] for i in svg},
        "recorded_point": original, "full_pv_fixed_svg": fixed, "full_pv_svg_witness": witness,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("result", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--minute", type=int, action="append", required=True)
    args = parser.parse_args()
    stream_parser = cast(ArchiveStream, import_module("ijson"))
    root = "single_execution.unified"
    with args.result.open("rb") as stream:
        domain = UnifiedDomain.model_validate(next(stream_parser.items(stream, f"{root}.domain", use_float=True)))
    model, backup = domain.devices, domain.finite_backup
    if not isinstance(model, MultiDeviceModel) or backup is None or not backup.required_receiving_branches:
        parser.error("a finite multi-device result with a declared receiving scope is required")
    indices = set(args.minute)
    if min(indices) < 0 or max(indices) >= len(backup.commands):
        parser.error("minute must be inside the finite schedule")
    rows = []
    with args.result.open("rb") as stream:
        for i, raw in enumerate(stream_parser.items(stream, f"{root}.steps.item", use_float=True)):
            if i in indices:
                step = UnifiedStep.model_validate(raw)
                if step.step != i:
                    raise ValueError(f"out-of-sequence native minute {i}")
                rows.append(_screen(domain, step, model, backup.required_receiving_branches))
            if i == max(indices):
                break
    if len(rows) != len(indices):
        raise ValueError("requested minute is missing from the native result")
    with args.result.open("rb") as stream:
        origin = file_digest(stream, "sha256").hexdigest()
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump({
            "scope": "quasi_static_opening_sample_device_and_ac_limits_without_transition_or_daily_metering",
            "input_result_sha256": origin, "source_sha256": source_digest(),
            "experiment_sha256": sha256(Path(__file__).read_bytes()).hexdigest(), "rows": rows,
        }, stream, default=lambda interval: interval.model_dump(mode="json"), indent=2, allow_nan=False)


if __name__ == "__main__":
    main()

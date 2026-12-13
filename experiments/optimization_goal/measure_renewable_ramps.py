"""Measure actual P ramp and availability margins in a native execution result."""

import argparse
import json
from fractions import Fraction as F
from hashlib import sha256
from pathlib import Path

from oilfield_energy.kernel.enclosures import lower, upper
from oilfield_energy.modules.resources.contracts import MultiDevicePathTrace
from oilfield_energy.workflows.single_execution.contracts import UnifiedExecution


def measure(execution):
    devices = execution.domain.devices.resources
    if not execution.steps or execution.domain.devices.step_minutes != 1:
        raise ValueError("requires completed minute steps")
    keys = tuple(d.resource_id for d in devices)
    axes = [i for i, d in enumerate(devices) if d.kind in ("wind", "pv")]
    rates = {i: [] for i in axes}
    gaps = {i: [] for i in axes}
    current = execution.initial
    for minute, step in enumerate(execution.steps):
        trace = step.simulation
        if (minute != step.step or current != step.before or trace is None or trace.external is None
                or step.external_continuation != "certified"
                or (not isinstance(trace.device, MultiDevicePathTrace) and trace.device.resource_ids != keys)
                or trace.external.resource_ids != keys or trace.device.step_seconds != 1
                or len(trace.device.samples) != 61 or trace.device.samples[0].state != current):
            raise ValueError(f"invalid native trace at {minute}")
        for second, (point, obs) in enumerate(zip(trace.device.samples, trace.external.samples, strict=True)):
            if (point.elapsed_seconds != second or len(point.state.p_mw) != len(keys)
                    or len(point.state.q_mvar) != len(keys) or len(obs.available_mw) != len(keys)):
                raise ValueError("sample clock or device dimension mismatch")
            for i in axes:
                p = F(point.state.p_mw[i])
                gaps[i].append(F(obs.available_mw[i]) - p)
                if second:
                    rates[i].append(60 * (p - F(current.p_mw[i])))
            current = point.state
        if current != step.after:
            raise ValueError("unmatched endpoint")
    report = {}
    for i in axes:
        limit = F(devices[i].ramp_p_mw)
        peak = max(map(abs, rates[i]))
        report[keys[i]] = dict(
            peak_mw_per_minute=upper(peak), limit_mw_per_minute=float(limit),
            peak_end_second=1 + next(t for t, x in enumerate(rates[i]) if abs(x) == peak),
            excess_mw_per_minute=upper(max(F(0), peak-limit)),
            minimum_availability_margin_mw=lower(min(gaps[i])),
            end_p_mw=[s.after.p_mw[i] for s in execution.steps],
        )
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    raw = args.report.with_suffix(".result.json").read_bytes()
    summary = json.loads(args.report.read_bytes())
    digest = sha256(raw).hexdigest()
    if digest != summary["result_sha256"] or summary["completed_minutes"] != summary["required_minutes"]:
        raise ValueError("incomplete execution or mismatched archive")
    execution = UnifiedExecution.model_validate(json.loads(raw)["single_execution"]["unified"])
    if len(execution.steps) != summary["completed_minutes"]:
        raise ValueError("incomplete device clock")
    resources = measure(execution)
    interventions = {
        step.step: [item.model_dump(mode="json") for item in step.simulation.device.interventions]
        for step in execution.steps if isinstance(step.simulation.device, MultiDevicePathTrace)
        and step.simulation.device.interventions
    }
    result = dict(result_sha256=digest, script_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
                  resources=resources, interventions_by_minute=interventions)
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)

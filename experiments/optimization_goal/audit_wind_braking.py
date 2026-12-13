"""Necessary ramp and lag conditions at held renewable availability drops."""

import argparse
import json
from fractions import Fraction as F
from hashlib import sha256
from pathlib import Path

from oilfield_energy.kernel.enclosures import lower, upper
from oilfield_energy.workflows.research_case.contracts import SingleFleetProfile
from oilfield_energy.workflows.single_execution.contracts import UnifiedExecution


def output_floor(opening, ramp, alpha, minimum, resolution, minutes):
    """Optimistic lower bound even allowing a full settling deadband each minute."""
    if not (minutes >= 0 and 0 < alpha <= 1 and ramp >= 0 and resolution >= 0):
        raise ValueError("invalid movement parameters")
    p = F(opening)
    for _ in range(minutes):
        lag = (1 - F(alpha)) * p + F(alpha) * F(minimum)
        p = F(lower(max(F(minimum), p - F(ramp), lag - F(resolution))))
    return p


def audit(report):
    snapshot = json.loads(report.read_bytes())
    raw = report.with_suffix(".result.json").read_bytes()
    case = report.with_suffix(".case.json").read_bytes()
    if (snapshot["result_sha256"] != sha256(raw).hexdigest()
            or snapshot["case_sha256"] != sha256(case).hexdigest()):
        raise ValueError("archive binding mismatch")
    profile = json.loads(case)["fleet_profile"]
    plan = UnifiedExecution.model_validate(json.loads(raw)["single_execution"]["unified"])
    model = plan.domain.devices
    boundary = profile["step_minutes"]
    if model.step_minutes != 1 or snapshot["first_period"] or snapshot["periods"] != 2:
        raise ValueError("requires two held periods with native minute control")
    if SingleFleetProfile.model_validate(profile).curve_interpolation != "hold":
        raise ValueError("requires a held profile")
    floors = {v.resource_id: v.minimum_available_mw for v in plan.domain.forecasts[boundary].generation}
    winds = {w["id"]: w for w in profile["wind"]}
    rows = {}
    for i, resource in enumerate(model.resources):
        if resource.kind != "wind":
            continue
        key = resource.resource_id
        opening = plan.initial.p_mw[i]
        nominal = winds[key]["available_mw"][1]
        ramp = resource.ramp_p_mw
        floor = output_floor(opening, ramp, resource.alpha_p, resource.p.low,
                             model.settling_resolution, boundary)
        rows[key] = dict(
            opening_mw=opening, movement_mw_per_minute=ramp,
            output_floor_mw=lower(floor), published_available_mw=nominal,
            robust_available_mw=floors[key],
            nominal_shortfall_mw=lower(floor - F(nominal)),
            robust_shortfall_mw=lower(floor - F(floors[key])),
            optimistic_reduction_mw=upper(F(opening) - floor),
        )
    if rows.keys() != winds.keys():
        raise ValueError("mismatched wind resource identities")
    return dict(scope="necessary_bound_no_external_clipping", minute=boundary, rows=rows,
                case_sha256=snapshot["case_sha256"], result_sha256=snapshot["result_sha256"],
                script_sha256=sha256(Path(__file__).read_bytes()).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    evidence = audit(args.report)
    with args.output.open("x", encoding="utf8") as out:
        json.dump(evidence, out, indent=2, allow_nan=False)

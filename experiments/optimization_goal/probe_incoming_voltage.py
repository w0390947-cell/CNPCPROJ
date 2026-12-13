"""Test additional linear voltage rows at a published held-load switch."""

import argparse
import json
from dataclasses import replace
from hashlib import sha256
from math import isfinite
from pathlib import Path

from oilfield_energy.bootstrap.adapters.single_fleet_execution import display_forecast
from oilfield_energy.bootstrap.adapters.single_fleet_input import prepare_interval_profile
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.dispatch.contracts import LinearDispatchInput
from oilfield_energy.modules.dispatch.highs import solve_linear_dispatch
from oilfield_energy.modules.power_flow.api import metered_receiving_branches
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.resources.contracts import MultiDeviceState, TubeCommand
from oilfield_energy.modules.studies.api import generate_external_cycle
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.research_case.contracts import SingleFleetProfile
from oilfield_energy.workflows.research_case.contracts_inventory import NetworkResearchCase
from oilfield_energy.workflows.simulation.prepared_fleet import FleetProfile
from oilfield_energy.workflows.single_execution.api import (
    audit_finite_forecast,
    build_linear_finite_backup,
    certify_unified_plan,
)
from oilfield_energy.workflows.single_execution.contracts import UnifiedDomain
from oilfield_energy.workflows.single_execution.linear_finite_dispatch import _linear_response

from .verify_regional_voltage_candidate import _replay


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", type=Path)
    parser.add_argument("result", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--interior-margin", type=float, default=0)
    parser.add_argument("--omit-incoming-rows", action="store_true")
    args = parser.parse_args()
    if not isfinite(args.interior_margin) or args.interior_margin < 0:
        parser.error("the linear voltage margin must be finite and nonnegative")
    case_bytes, result_bytes = args.case.read_bytes(), args.result.read_bytes()
    case = NetworkResearchCase.model_validate_json(case_bytes)
    execution = json.loads(result_bytes)["single_execution"]
    evidence = execution["unified"]
    snapshot = json.loads(execution["input_record"]["input_snapshot_json"])
    study = SingleFleetProfile.model_validate(snapshot["study"])
    full = case.fleet_profile
    if full is None or len(case.network.regions) != 1 or study.storage or case.execution_events:
        parser.error("the result must match one held study without storage or execution events")
    elapsed = (study.start - full.start).total_seconds()
    first, remainder = divmod(elapsed, full.step_minutes * 60)
    start, stop = int(first), int(first) + study.periods
    if remainder or not 0 <= start < stop <= full.periods:
        raise ValueError("captured study is outside the frozen profile's time grid")
    window = full.model_dump(mode="python")
    window["start"] = study.start
    for field in ("p_load_mw", "q_load_mvar", "purchase_price"):
        window[field] = window[field][start:stop]
    for field in ("wind", "pv"):
        for device in window[field]:
            device["available_mw"] = device["available_mw"][start:stop]
    if SingleFleetProfile.model_validate(window) != study:
        raise ValueError("captured study differs from the corresponding frozen window")
    region, = case.network.regions
    profile = FleetProfile(study, region, snapshot["revision"])
    policy = SecondInputPolicy.model_validate(execution["policy"]["second_inputs"])
    domain = UnifiedDomain.model_validate(evidence["domain"])
    state = MultiDeviceState.model_validate(evidence["initial"])
    _, ports, identity = prepare_interval_profile(study, region)
    if ports.domain.network != domain.network or domain.research.forecast_interpolation != "hold":
        raise ValueError("captured topology or forecast differs from the replay input")
    scope = metered_receiving_branches(domain.network, identity.branch_ids, study.daily_power_factor_lines)
    if not scope or policy.step_seconds != 1:
        raise ValueError("requires a declared receiving scope and native second inputs")
    domain = domain.model_copy(update={"research": domain.research.model_copy(update={"check_finite_load_switch": True})})
    switches = {
        i: new for i, (old, new) in enumerate(zip(domain.forecasts[:-1], domain.forecasts[1:], strict=True))
        if old.loads != new.loads
    }
    source = source_digest()

    def solve(inputs: LinearDispatchInput) -> TubeCommand:
        following = switches.get(inputs.forecast_step)
        response = inputs.network
        if following is not None and not args.omit_incoming_rows:
            incoming = _linear_response(domain, inputs.model, inputs.state, inputs.storage_command, following)
            voltages = tuple(2 + i for i in range(response.bus_count) if i != response.slack_index)
            boundary = 2 + response.bus_count
            response = replace(
                response,
                intercept=(*response.intercept[:boundary], *(incoming.intercept[i] for i in voltages), *response.intercept[boundary:]),
                rows=(*response.rows[:boundary], *(incoming.rows[i] for i in voltages), *response.rows[boundary:]),
                bus_count=response.bus_count + len(voltages),
            )
        margin = max(args.interior_margin, inputs.candidate_voltage_margin_pu)
        return solve_linear_dispatch(replace(inputs, network=response, candidate_voltage_margin_pu=margin))

    floors = tuple((index, 0.004) for index in scope)
    try:
        candidate = build_linear_finite_backup(
            domain, state, (), solve, try_voltage_limit=True,
            certified_receiving_floors=(floors,) * len(domain.forecasts),
        )
        backup = candidate.finite_backup
        assert backup is not None
        candidate = candidate.model_copy(update={"finite_backup": backup.model_copy(update={
            "required_receiving_branches": scope, "receiving_planning_margin_mw": 0.004,
        })})
        opening = point_box(state)
        proof = certify_unified_plan(candidate, opening, 0)
        assert proof.commands == backup.commands
        forecast = audit_finite_forecast(candidate, opening, scope)
        published = display_forecast(profile, domain.network.buses)
        availability = {device.id: device.available_mw for device in ports.inputs.renewables}
        cycles = tuple(generate_external_cycle(
            published, domain.devices, domain.network.buses, minute, policy=policy,
            availability_by_id=availability, hold_baseline=True, record_closing_load=True,
        ) for minute in range(len(domain.forecasts)))
        replay = _replay(candidate, state, cycles)
    except ValueError as error:
        outcome: dict[str, object] = {"status": "rejected", "reason": str(error)}
    else:
        outcome = {
            "status": "certified", "proof_sha256": proof.network_proof_digest,
            "forecast_purchase_mwh": forecast.purchase_mwh.model_dump(), "replay": replay,
        }
    if source != source_digest():
        raise ValueError("source changed during the trial")
    report = {
        "scope": "forecast_following_load_voltage_rows_on_synthetic_held_switch", "source_sha256": source,
        "case_sha256": sha256(case_bytes).hexdigest(), "frozen_result_sha256": sha256(result_bytes).hexdigest(),
        "forecast_switches_before_minute": tuple(switches), "required_receiving_branches": scope, **outcome,
        "minimum_linear_voltage_margin_pu": args.interior_margin, "incoming_voltage_rows": not args.omit_incoming_rows,
    }
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
    print(json.dumps(report, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()

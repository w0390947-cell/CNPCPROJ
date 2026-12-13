"""Diagnose conflicting linear candidate rows without returning relaxed commands."""

import argparse
import json
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from oilfield_energy.bootstrap.adapters.single_fleet_input import prepare_interval_profile
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.dispatch.adapters.highs_model import HighsLinearModel
from oilfield_energy.modules.dispatch.highs import solve_linear_dispatch
from oilfield_energy.modules.power_flow.api import metered_receiving_branches
from oilfield_energy.workflows.research_case.contracts import NetworkResearchCase
from oilfield_energy.workflows.single_execution.api import prefer_economic_finite_backup
from oilfield_energy.workflows.single_execution.contracts import UnifiedExecution


def conflicts(model, original):
    result = {}
    for name in sorted(set(model.row_names)):
        diagnostic = deepcopy(model)
        diagnostic.c[:] = [0.] * len(diagnostic.c)
        slack = diagnostic.var("diagnostic_gap", lb=0, objective=1)
        for i, kind in enumerate(model.row_names):
            if kind != name:
                continue
            diagnostic.rows[i][slack] = -1
            diagnostic.row_lb[i] = -float("inf")
            if model.row_lb[i] > -float("inf"):
                diagnostic.constraint({**model.rows[i], slack: 1}, lb=model.row_lb[i], name=name)
        check = original(diagnostic, time_limit_seconds=2)
        result[name] = float(check.x[slack]) if check.success else check.message
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    summary = json.loads(args.report.read_bytes())
    source = args.report.with_suffix(".case.json").read_bytes()
    result = args.report.with_suffix(".result.json").read_bytes()
    if (sha256(source).hexdigest() != summary["case_sha256"]
            or sha256(result).hexdigest() != summary["result_sha256"]):
        raise ValueError("mismatched planning inputs")
    case = NetworkResearchCase.model_validate_json(source)
    region, = case.network.regions
    x = UnifiedExecution.model_validate(json.loads(result)["single_execution"]["unified"])
    study = case.fleet_profile
    _, ports, network = prepare_interval_profile(study, region)
    if ports.domain.network != x.domain.network or len(x.domain.forecasts) != study.periods * study.step_minutes:
        raise ValueError("wrong network or clock")
    scope = metered_receiving_branches(x.domain.network, network.branch_ids, study.daily_power_factor_lines)
    original = HighsLinearModel.solve
    rows = {}

    def solve(inputs):
        def inspect(model, **kwargs):
            outcome = original(model, **kwargs)
            if outcome.status == 2 and "pcc_power_factor_shortfall_mvar" in model.names:
                key = (inputs.forecast_step, inputs.candidate_voltage_margin_pu,
                       inputs.following_voltage_response is not None)
                if str(key) not in rows:
                    rows[str(key)] = conflicts(model, original)
                    print(key, {k: x for k, x in rows[str(key)].items() if isinstance(x, float)}, flush=True)
            return outcome

        with patch.object(HighsLinearModel, "solve", inspect):
            return solve_linear_dispatch(inputs)

    try:
        prefer_economic_finite_backup(x.domain, x.initial, solve, receiving_branches=scope,
                                     checkpoints_without_reference=ports.inputs.storage_checkpoints)
        failure = ""
    except ValueError as error:
        failure = str(error)
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(dict(scope="diagnostic_only", rows=rows, failure=failure,
                       archive_sha256=summary["result_sha256"], source_sha256=source_digest(),
                       experiment_sha256=sha256(Path(__file__).read_bytes()).hexdigest()),
                  stream, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()

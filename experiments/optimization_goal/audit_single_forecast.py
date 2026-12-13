"""Recompute forecast purchase and receiving power from a saved finite plan."""

import argparse
import json
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.resources.contracts import MultiDeviceState
from oilfield_energy.workflows.single_execution.api import audit_finite_forecast
from oilfield_energy.workflows.single_execution.contracts import UnifiedDomain


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--receiving-branch", type=int, nargs="+", default=())
    args = parser.parse_args()
    code_hash = source_digest()
    raw = args.plan.read_bytes()
    evidence = json.loads(raw)
    domain = UnifiedDomain.model_validate(evidence["domain"])
    state = MultiDeviceState.model_validate(evidence["initial"])
    review = audit_finite_forecast(domain, point_box(state), tuple(args.receiving_branch))
    result = {
        "plan_sha256": sha256(raw).hexdigest(),
        "code_sha256": code_hash,
        "forecast_minutes": review.minutes,
        "purchase_mwh": review.purchase_mwh.model_dump(mode="json"),
        "receiving": [asdict(row) for row in review.receiving],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False), flush=True)


if __name__ == "__main__":
    main()

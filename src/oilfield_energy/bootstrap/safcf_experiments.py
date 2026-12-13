"""Serialize scalar SAFCF training, held-out weight validation and recovery."""

import argparse
import json
from collections.abc import Sequence
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from pydantic import BaseModel

from oilfield_energy.modules.dispatch.adapters.safcf_recourse import (
    ConvexStorageRecourse,
)
from oilfield_energy.modules.dispatch.api import (
    run_safcf_recovery,
    train_safcf_recovery,
    validate_safcf_weight,
)
from oilfield_energy.modules.dispatch.contracts import (
    SAFCFRunRequest,
    SAFCFTrainingRequest,
    SAFCFValidationRequest,
)

from .adapters.safcf_prices import AutoregressivePrices
from .adapters.source_snapshot import source_digest


def main(argv: Sequence[str]) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=("safcf-train", "safcf-validate", "safcf-run")
    )
    parser.add_argument("request", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output.exists():
        raise FileExistsError(args.output)
    if args.request.stat().st_size > 128 * 1024 * 1024:
        raise ValueError("SAFCF request exceeds 128 MiB")
    document = args.request.read_text(encoding="utf-8")
    start = perf_counter()
    request: BaseModel
    result: BaseModel
    if args.action == "safcf-train":
        training = SAFCFTrainingRequest.model_validate_json(document)
        request = training
        result = train_safcf_recovery(
            training.physical,
            training.samples,
            ConvexStorageRecourse(),
            grid_points=training.grid_points,
        )
    elif args.action == "safcf-validate":
        validation = SAFCFValidationRequest.model_validate_json(document)
        request = validation
        result = validate_safcf_weight(
            validation.training,
            validation.samples,
            validation.initial_energy_mwh,
            validation.history_prices,
            validation.settings,
            validation.weights,
            ConvexStorageRecourse(),
            AutoregressivePrices(validation.forecast),
            forecast_sha256=sha256(
                validation.forecast.model_dump_json().encode()
            ).hexdigest(),
        )
    else:
        execution = SAFCFRunRequest.model_validate_json(document)
        request = execution
        result = run_safcf_recovery(
            execution.training,
            execution.actual,
            execution.initial_energy_mwh,
            execution.history_prices,
            execution.settings,
            ConvexStorageRecourse(),
            AutoregressivePrices(execution.forecast),
            clock=perf_counter,
        )
    elapsed = perf_counter() - start
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(
            {
                "version": "scalar-safcf-artifact-v1",
                "request": request.model_dump(mode="json"),
                "result": result.model_dump(mode="json"),
                "total_elapsed_seconds": elapsed,
                "source_sha256": source_digest(),
                "scope": "scalar ideal-storage adaptation; original-point changes decision bounds only; online/offline future costs use the reachable-band adaptation; no original trajectory-training or network reproduction",
            },
            stream,
            indent=2,
            allow_nan=False,
        )
    print(
        f"Saved {args.action}; scalar adaptation only; no original network or AC safety claim."
    )

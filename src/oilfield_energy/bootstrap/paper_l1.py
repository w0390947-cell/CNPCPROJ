"""Prepare, compare and physically replay the explicitly scoped L1 specialization."""

import argparse
import json
import platform
from collections.abc import Sequence
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path

from pydantic import BaseModel

from oilfield_energy.modules.dispatch.api import run_directional_cycle
from oilfield_energy.modules.dispatch.contracts import DirectionalCycleRequest
from oilfield_energy.workflows.baseline_study.contracts import StudyInput
from oilfield_energy.workflows.literature_service.api import (
    assess_l1,
    compare_l1,
    l1_grid_requests,
    replay_l1,
)
from oilfield_energy.workflows.literature_service.contracts import (
    L1Comparison,
    L1NetworkCase,
    L1Request,
)
from oilfield_energy.workflows.paper_reporting.api import l1_trace_plot

from .adapters.l1_inputs import original_l1_input
from .adapters.paper_plot_files import render_pages
from .adapters.source_snapshot import source_digest


def write_model(path: Path, value: BaseModel) -> None:
    path.write_text(value.model_dump_json(indent=2), encoding="utf-8")


def main(argv: Sequence[str]) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    prepare = actions.add_parser("l1-prepare")
    prepare.add_argument("request", type=Path)
    prepare.add_argument("network", type=Path)
    prepare.add_argument("--seed", type=int, default=1)
    compare = actions.add_parser("l1-compare")
    compare.add_argument("input", type=Path)
    compare.add_argument("request", type=Path)
    compare.add_argument("--figures", action="store_true")
    replay = actions.add_parser("l1-replay")
    replay.add_argument("bundle", type=Path)
    cycle = actions.add_parser("dlr-directional-cycle")
    cycle.add_argument("request", type=Path)
    grid = actions.add_parser("l1-grid")
    grid.add_argument("request", type=Path)
    grid.add_argument(
        "networks", type=Path, help="JSON array of explicit L1NetworkCase records"
    )
    grid.add_argument("--amplitudes", type=float, nargs="+", required=True)
    grid.add_argument("--seeds", type=int, nargs="+", required=True)
    for action in (prepare, compare, cycle, grid):
        action.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.action == "l1-replay":
        manifest = json.loads(
            (args.bundle / "manifest.json").read_text(encoding="utf-8")
        )
        if (
            manifest["source_sha256"] != source_digest()
            or not manifest["source_unchanged"]
        ):
            raise ValueError("L1 replay requires the frozen source version")
        for relative, digest in manifest["files_sha256"].items():
            target = (args.bundle / relative).resolve()
            if (
                not target.is_relative_to(args.bundle.resolve())
                or sha256(target.read_bytes()).hexdigest() != digest
            ):
                raise ValueError("L1 frozen artifact differs: " + relative)
        study = StudyInput.model_validate_json(
            (args.bundle / "input.json").read_bytes()
        )
        result = L1Comparison.model_validate_json(
            (args.bundle / "comparison.json").read_bytes()
        )
        count = replay_l1(study, result)
        if json.loads(
            (args.bundle / "assessment.json").read_text(encoding="utf-8")
        ) != assess_l1(study, result).model_dump(mode="json"):
            raise ValueError("L1 assessment differs")
        print(f"Replayed {count} physical steps and all saved P return proofs.")
        return
    if args.output.exists():
        raise FileExistsError(args.output)
    started = source_digest()
    args.output.mkdir(parents=True)
    replayed = 0
    if args.action == "l1-grid":
        request = L1Request.model_validate_json(args.request.read_bytes())
        networks = tuple(
            L1NetworkCase.model_validate(n)
            for n in json.loads(args.networks.read_text(encoding="utf-8"))
        )
        if len(set(args.seeds)) != len(args.seeds):
            raise ValueError("grid seeds must be distinct")
        entries: list[dict[str, object]] = []
        for index, (row, network) in enumerate(
            l1_grid_requests(request, networks, tuple(args.amplitudes))
        ):
            for seed in args.seeds:
                folder = args.output / f"case-{index:03d}-seed-{seed}"
                folder.mkdir()
                write_model(
                    folder / "input.json", original_l1_input(row, network, seed)
                )
                write_model(folder / "request.json", row)
                write_model(folder / "network.json", network)
                entries.append(
                    {
                        "folder": folder.name,
                        "seed": seed,
                        "direction": row.direction,
                        "condition": row.network_condition,
                        "peak_mw": max(row.search.discharge_requests_mw),
                    }
                )
        (args.output / "grid.json").write_text(
            json.dumps(
                {
                    "version": "l1-grid-v1",
                    "entries": entries,
                    "scope": "prepared finite amplitude grid; no execution or continuous maximum claim",
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    elif args.action == "l1-prepare":
        request = L1Request.model_validate_json(args.request.read_bytes())
        network = L1NetworkCase.model_validate_json(args.network.read_bytes())
        study = original_l1_input(request, network, args.seed)
        write_model(args.output / "input.json", study)
        write_model(args.output / "request.json", request)
        write_model(args.output / "network.json", network)
    elif args.action == "dlr-directional-cycle":
        cycle_request = DirectionalCycleRequest.model_validate_json(
            args.request.read_bytes()
        )
        write_model(args.output / "request.json", cycle_request)
        write_model(args.output / "result.json", run_directional_cycle(cycle_request))
    else:
        study = StudyInput.model_validate_json(args.input.read_bytes())
        request = L1Request.model_validate_json(args.request.read_bytes())
        result = compare_l1(study, request)
        replayed = replay_l1(study, result)
        write_model(args.output / "input.json", study)
        write_model(args.output / "request.json", request)
        write_model(args.output / "comparison.json", result)
        write_model(args.output / "assessment.json", assess_l1(study, result))
        if args.figures:
            plot = l1_trace_plot(study, result)
            write_model(args.output / "figure-specification.json", plot)
            render_pages(plot, args.output)
    unchanged = started == source_digest()
    (args.output / "manifest.json").write_text(
        json.dumps(
            {
                "version": "l1-bundle-v1",
                "action": args.action,
                "source_sha256": started,
                "source_unchanged": unchanged,
                "python": platform.python_version(),
                "platform": platform.platform(),
                "packages": {
                    name: version(name)
                    for name in ("pydantic", "numpy", "scipy", "matplotlib")
                },
                "replayed_steps": replayed,
                "files_sha256": {
                    p.relative_to(args.output).as_posix(): sha256(
                        p.read_bytes()
                    ).hexdigest()
                    for p in sorted(args.output.rglob("*"))
                    if p.is_file()
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    if not unchanged:
        raise ValueError(
            "source changed during L1 preparation/execution; archive is not accepted"
        )
    print(
        f"Saved {args.action} evidence; replayed steps={replayed}; no publication-readiness claim."
    )

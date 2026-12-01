"""Run bounded L1 release acceptance with an already installed wheel, outside the source cwd.

Use the isolated wheel environment's python -I, not the development interpreter.
This is software/numerical acceptance, not the formal paper experiment batch.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

import oilfield_energy
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.workflows.baseline_study.contracts import StudyInput
from oilfield_energy.workflows.literature_service.contracts import L1Comparison
from oilfield_energy.workflows.literature_service.api import assess_l1


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--wheel", type=Path, required=True)
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="validate existing successful CLI records and immutable run files; do not execute again",
    )
    args = parser.parse_args()
    root = args.output.resolve()
    if root.exists() and not args.verify_only:
        raise FileExistsError(root)
    root.mkdir(parents=True, exist_ok=args.verify_only)
    package = Path(oilfield_energy.__file__).resolve()
    if "site-packages" not in package.parts or "wheel-env" not in package.parts:
        raise ValueError("acceptance must import the isolated installed wheel")
    frozen_source = source_digest()
    commands: list[dict[str, object]] = (
        json.loads((root / "commands.json").read_text(encoding="utf-8"))
        if args.verify_only
        else []
    )
    unknown_physical_minutes = 0

    def write_template(path: Path, content: str, *, encoding: str) -> None:
        if args.verify_only:
            assert path.read_text(encoding=encoding) == content
        else:
            path.write_text(content, encoding=encoding)

    def run(*argv: str) -> None:
        if args.verify_only:
            matches = [record for record in commands if record["argv"] == list(argv)]
            assert len(matches) == 1 and matches[0]["returncode"] == 0
            return
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-m",
                "oilfield_energy.entrypoints.experiments",
                *argv,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        record = {
            "argv": list(argv),
            "returncode": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
        }
        commands.append(record)
        (root / "commands.json").write_text(
            json.dumps(commands, indent=2), encoding="utf-8"
        )
        if result.returncode:
            raise RuntimeError(result.stdout + result.stderr)

    devices = [
        dict(
            device_id=str(i),
            initial_mwh=e,
            minimum_mwh=0,
            maximum_mwh=6,
            discharge_mw=p,
            charge_mw=c,
            eta_charge=ec,
            eta_discharge=ed,
        )
        for i, (e, p, c, ec, ed) in enumerate(
            ((1.2, 1, 0.6, 0.8, 0.9), (2, 2, 0.8, 0.9, 0.95), (3, 1.5, 1.2, 0.95, 0.85))
        )
    ]
    for direction in ("discharge", "charge"):
        request = root / ("ideal-" + direction + ".json")
        write_template(
            request,
            json.dumps(
                dict(
                    direction=direction,
                    devices=devices,
                    reserved_mwh=0.5,
                    request_magnitudes_mw=[1, 2, 1, 2],
                    step_hours=1 / 12,
                )
            ),
            encoding="utf-8",
        )
        run(
            "dlr-directional-cycle",
            str(request),
            "--output",
            str(root / ("ideal-" + direction)),
        )
        ideal = json.loads(
            (root / ("ideal-" + direction) / "result.json").read_text(encoding="utf-8")
        )
        assert ideal["complete_tracking"] and ideal["returned"]
    template = root / "request.json"
    write_template(
        template,
        json.dumps(
            dict(
                direction="discharge",
                network_condition="unconstrained",
                search=dict(
                    discharge_requests_mw=[0.3, 0.3],
                    reserved_mwh=0.03,
                    recovery_minutes=10,
                    scales=[1, 0.5, 0.25, 0],
                    transfers=[-1, 1],
                    svg_shifts_mvar=[0, 0.1],
                    projection_budget_seconds=60,
                ),
            )
        ),
        encoding="utf-8",
    )
    networks = root / "networks.json"
    write_template(
        networks,
        json.dumps(
            [
                dict(condition="unconstrained"),
                dict(
                    condition="branch_limited",
                    branch_region="SC",
                    branch_child_bus="SC_FLEX",
                    branch_rating_mva=1.21,
                ),
                dict(condition="cluster_pf_limited", cluster_pf_target=0.9928),
            ]
        ),
        encoding="utf-8",
    )
    run(
        "l1-grid",
        str(template),
        str(networks),
        "--amplitudes",
        "0.3",
        "0.6",
        "--seeds",
        "1",
        "--output",
        str(root / "grid"),
    )
    grid = json.loads((root / "grid/grid.json").read_text(encoding="utf-8"))
    outcomes: list[dict[str, object]] = []
    for i, entry in enumerate(grid["entries"]):
        case = root / "grid" / entry["folder"]
        output = root / ("run-" + entry["folder"])
        arguments = [
            "l1-compare",
            str(case / "input.json"),
            str(case / "request.json"),
            "--output",
            str(output),
        ]
        if i in (0, 4, 10):
            arguments.append("--figures")
        run(*arguments)
        if i in (0, 4, 10):
            run("l1-replay", str(output))
        manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
        assert (
            manifest["source_unchanged"] and manifest["source_sha256"] == frozen_source
        )
        assert manifest["replayed_steps"] == 24
        for relative, digest in manifest["files_sha256"].items():
            assert sha256((output / relative).read_bytes()).hexdigest() == digest
        assessment = json.loads(
            (output / "assessment.json").read_text(encoding="utf-8")
        )
        study = StudyInput.model_validate_json((output / "input.json").read_bytes())
        comparison = L1Comparison.model_validate_json(
            (output / "comparison.json").read_bytes()
        )
        assert assess_l1(study, comparison).model_dump(mode="json") == assessment
        for method in comparison.runs:
            assert method.physical_certified == all(
                row.physical.physical_verdict == "passed" for row in method.steps
            )
            for row in method.steps:
                admitted = (
                    (row.selected_index is not None)
                    if row.decision is None
                    else row.decision.source in ("economic", "backup")
                )
                if admitted:
                    # An adopted interval certificate must cover actual in-domain execution.
                    assert row.physical.physical_verdict == "passed"
                elif row.physical.physical_verdict != "passed":
                    # The bounded negative case has no adopted certificate. Preserve
                    # unknown continuous PF evidence despite safe observed samples.
                    assert row.physical.physical_verdict == "unknown"
                    assert row.physical.network_reason and not row.physical.violations
                    assert not method.endpoint_physical_return_success
                unknown_physical_minutes += row.physical.physical_verdict == "unknown"
        if entry["condition"] == "unconstrained":
            assert all(r["composite_success"] for r in assessment["runs"])
        else:
            required = (
                "branch envelope"
                if entry["condition"] == "branch_limited"
                else "joint continuous power factor"
            )
            assert any(
                any(required in reason for reason in r["all_candidate_rejections"])
                for r in assessment["runs"]
            )
        outcomes.append({"case": entry, "assessment": assessment})
        print(
            entry["condition"],
            entry["direction"],
            entry["peak_mw"],
            [
                (
                    r["endpoint_tracking"],
                    r["physical_certified"],
                    r["returned_at_deadline"],
                    r["sampled_tracking"],
                )
                for r in assessment["runs"]
            ],
            flush=True,
        )
        (root / "outcomes.json").write_text(
            json.dumps(outcomes, indent=2), encoding="utf-8"
        )
    assert source_digest() == frozen_source
    (root / "verification.json").write_text(
        json.dumps(
            dict(
                scope="bounded release acceptance; not formal paper batch or method ranking",
                source_sha256=frozen_source,
                wheel_sha256=sha256(args.wheel.read_bytes()).hexdigest(),
                imported_package=str(package),
                python=sys.executable,
                cwd=str(Path.cwd()),
                commands=len(commands),
                network_cases=len(outcomes),
                methods_per_case=2,
                minutes_per_method=12,
                source_unchanged=True,
                retained_unknown_physical_minutes=unknown_physical_minutes,
                verifier_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
                verification_mode="existing CLI evidence and artifact reevaluation"
                if args.verify_only
                else "executed CLI and artifact reevaluation",
            ),
            indent=2,
        ),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()

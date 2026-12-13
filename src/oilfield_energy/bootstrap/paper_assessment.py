"""Explicit full-observation assessment and reproducibility checks after replay."""

import argparse
from collections.abc import Sequence
from pathlib import Path

from oilfield_energy.modules.resources.contracts import ValidationObjectSettings
from oilfield_energy.workflows.baseline_study.api import (
    IndependentObject,
    assess_observations,
    replay_study,
)
from oilfield_energy.workflows.baseline_study.contracts import (
    PaperAssessment,
    StudyInput,
    StudyResult,
)

from .adapters.source_snapshot import source_digest


def main(argv: Sequence[str]) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("result", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--verify", type=Path)
    parser.add_argument("--independent-object", type=Path)
    parser.add_argument("--withdraw-on-domain-exit", action="store_true")
    args = parser.parse_args(argv)
    if args.output.exists():
        raise FileExistsError(args.output)
    study = StudyInput.model_validate_json(args.input.read_bytes())
    result = StudyResult.model_validate_json(args.result.read_bytes())
    settings = (
        ValidationObjectSettings.model_validate_json(
            args.independent_object.read_bytes()
        )
        if args.independent_object
        else None
    )
    source = source_digest()
    replay_study(
        study,
        result,
        object_executor=IndependentObject(settings) if settings else None,
        withdraw_on_domain_exit=args.withdraw_on_domain_exit,
    )
    report = assess_observations(
        study, result, independent_object=settings is not None
    ).model_copy(update={"evaluator_source_sha256": source})
    if source != source_digest():
        raise ValueError("assessment source changed during evaluation")
    if args.verify:
        original = PaperAssessment.model_validate_json(args.verify.read_bytes())

        def evidence(row: PaperAssessment) -> dict[str, object]:
            return row.model_dump(
                exclude={"nodes": {"__all__": {"evaluation_seconds"}}}
            )

        if evidence(report) != evidence(original):
            raise ValueError(
                "recomputed assessment evidence differs; preserve both evaluation versions"
            )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    print(
        f"Assessed {report.observation_minutes} minutes plus final endpoint; no control run executed."
    )

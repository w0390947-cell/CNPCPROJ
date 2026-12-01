"""Generate offline experiment schema snapshots from their Python authority."""

import argparse
import json
from pathlib import Path

from oilfield_energy.bootstrap.adapters.baseline_planner_contracts import (
    PackagedStudyRecipe,
)
from oilfield_energy.bootstrap.adapters.paper_batch_contracts import (
    PaperBatchRequest,
    FrozenBatch,
)
from oilfield_energy.workflows.baseline_study.contracts import (
    Evaluation,
    StudyInput,
    StudyResult,
    LibraryAudit,
    PrefixGridManifest,
    StrengthReport,
    PhaseOneScenario,
    ScenarioSpec,
    PreparationRequest,
    PaperCoverage,
    ServiceClaim,
    PaperPreparation,
    ConvexReferenceResult,
    PaperRunMetrics,
    PairedPaperMetrics,
    ObjectRefinementResult,
    NetworkBoundaryScan,
    NetworkBoundaryResult,
    StudyComparison,
    ServiceAssessment,
    PaperAssessment,
    PaperSummary,
)
from oilfield_energy.workflows.paper_reporting.contracts import HeatmapRequest
from oilfield_energy.bootstrap.adapters.paper_figure_inputs import FigureComparisonSet
from oilfield_energy.modules.resources.contracts import ValidationObjectSettings
from oilfield_energy.modules.power_flow.contracts import ACPowerEnclosure
from oilfield_energy.modules.reporting.contracts import PublicationPlot, RenderedPlot
from oilfield_energy.modules.dispatch.contracts import (
    DLRCycleRequest,
    DLRCycleResult,
    DirectionalCycleRequest,
    DirectionalCycleResult,
)
from oilfield_energy.modules.dispatch.contracts import (
    SAFCFTrainingRequest,
    SAFCFRunRequest,
    SAFCFValidationRequest,
    SAFCFRecoveryTraining,
    SAFCFRecoveryResult,
    SAFCFWeightValidation,
)
from oilfield_energy.workflows.paper_realtime.contracts import (
    AsyncSettings,
    AsyncRunResult,
    DecisionJob,
)
from oilfield_energy.workflows.literature_service.contracts import (
    L1Request,
    L1NetworkCase,
    L1Comparison,
    L1Assessment,
    DLRACRequest,
    DLRACResult,
)


from oilfield_energy.workflows.paper_realtime.contracts import (
    ComputationCase,
    ComputationMetrics,
    ComputationPair,
    ComputationResources,
    ReferenceComputationCase,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1] / "contracts/schemas/baseline-study/v3"
    drift: list[str] = []
    snapshots = tuple(
        (root, name, model)
        for name, model in (
            ("input", StudyInput),
            ("result", StudyResult),
            ("evaluation", Evaluation),
            ("library-audit", LibraryAudit),
            ("prefix-grid-manifest", PrefixGridManifest),
            ("strength", StrengthReport),
            ("phase-one-scenario", PhaseOneScenario),
            ("service-claim", ServiceClaim),
        )
    )
    paper_root = root.parent.parent / "paper-experiments/v1"
    snapshots += (
        (paper_root, "l1-request", L1Request),
        (paper_root, "l1-network-case", L1NetworkCase),
        (paper_root, "l1-comparison", L1Comparison),
        (paper_root, "l1-assessment", L1Assessment),
        (paper_root, "dlr-directional-cycle-request", DirectionalCycleRequest),
        (paper_root, "dlr-directional-cycle-result", DirectionalCycleResult),
        (paper_root, "dlr-ac-request", DLRACRequest),
        (paper_root, "dlr-ac-result", DLRACResult),
        (paper_root, "ac-power-enclosure", ACPowerEnclosure),
        (paper_root, "batch-request", PaperBatchRequest),
        (paper_root, "frozen-batch", FrozenBatch),
        (paper_root, "scenario", ScenarioSpec),
        (paper_root, "preparation-request", PreparationRequest),
        (paper_root, "coverage", PaperCoverage),
        (paper_root, "extended-preparation", PaperPreparation),
        (paper_root, "convex-reference", ConvexReferenceResult),
        (paper_root, "packaged-recipe-v2", PackagedStudyRecipe),
        (paper_root, "run-metrics", PaperRunMetrics),
        (paper_root, "paired-metrics", PairedPaperMetrics),
        (paper_root, "study-comparison", StudyComparison),
        (paper_root, "service-assessment", ServiceAssessment),
        (paper_root, "observation-assessment", PaperAssessment),
        (paper_root, "run-summary", PaperSummary),
        (paper_root, "heatmap-request", HeatmapRequest),
        (paper_root, "figure-comparison-set", FigureComparisonSet),
        (paper_root, "independent-object", ValidationObjectSettings),
        (paper_root, "dlr-cycle-request", DLRCycleRequest),
        (paper_root, "dlr-cycle-result", DLRCycleResult),
        (paper_root, "object-refinement", ObjectRefinementResult),
        (paper_root, "plot-specification", PublicationPlot),
        (paper_root, "rendered-plot", RenderedPlot),
        (paper_root, "network-boundary-scan", NetworkBoundaryScan),
        (paper_root, "network-boundary-result", NetworkBoundaryResult),
        (paper_root, "safcf-training-request", SAFCFTrainingRequest),
        (paper_root, "safcf-run-request", SAFCFRunRequest),
        (paper_root, "safcf-validation-request", SAFCFValidationRequest),
        (paper_root, "safcf-training", SAFCFRecoveryTraining),
        (paper_root, "safcf-result", SAFCFRecoveryResult),
        (paper_root, "safcf-validation", SAFCFWeightValidation),
        (paper_root, "computation-case", ComputationCase),
        (paper_root, "reference-computation-case", ReferenceComputationCase),
        (paper_root, "computation-metrics", ComputationMetrics),
        (paper_root, "computation-pair", ComputationPair),
        (paper_root, "computation-resources", ComputationResources),
        (paper_root, "async-settings", AsyncSettings),
        (paper_root, "async-result", AsyncRunResult),
        (paper_root, "async-decision-job", DecisionJob),
    )
    for directory, name, model in snapshots:
        schema = model.model_json_schema(mode="serialization")
        # The supported legacy alias remains the authority of its v3 snapshot.
        authority = (
            "oilfield_energy.workflows.baseline_study.phase_one.PhaseOneScenario"
            if model is PhaseOneScenario
            else f"{model.__module__}.{model.__name__}"
        )
        schema["$comment"] = (
            "Generated by tools/generate_baseline_study_schemas.py version 3; "
            f"authority: {authority}; do not edit."
        )
        document = json.dumps(schema, ensure_ascii=False, indent=2) + "\n"
        target = directory / f"{name}.schema.json"
        if args.check:
            if not target.exists() or target.read_text(encoding="utf-8") != document:
                drift.append(name)
        else:
            directory.mkdir(parents=True, exist_ok=True)
            target.write_text(document, encoding="utf-8", newline="\n")
    if drift:
        print("baseline study schema drift: " + ", ".join(drift))
        return 1
    print("baseline study schemas: current")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

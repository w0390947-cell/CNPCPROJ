"""Figure sources stay recoverable; unknown values never become false zero curves."""

from hashlib import sha256
import json
import pytest
from oilfield_energy.bootstrap.experiments import main
from oilfield_energy.bootstrap.adapters.baseline_optimizer import select_library
from oilfield_energy.workflows.baseline_study.api import run_study
from oilfield_energy.workflows.baseline_study.contracts import CandidateProposal
from oilfield_energy.workflows.paper_reporting.api import study_trace_plot
from tests.support.baseline_study import small_study


def test_trace_bundle_replays_and_binds_every_export(tmp_path):
    study = small_study()
    result = run_study(
        study,
        "P-common",
        select_library,
        lambda frame, seconds: CandidateProposal(
            commands=study.terminal, source="fixture"
        ),
    )
    input_path = tmp_path / "input.json"
    result_path = tmp_path / "result.json"
    input_path.write_text(study.model_dump_json(), encoding="utf-8")
    result_path.write_text(result.model_dump_json(), encoding="utf-8")
    output = tmp_path / "bundle"
    main(["trace-figures", str(input_path), str(result_path), "--output", str(output)])
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["replayed_steps"] == [2]
    assert manifest["source_unchanged"]
    for name, digest in manifest["files_sha256"].items():
        assert sha256((output / name).read_bytes()).hexdigest() == digest
    assert (output / "figure" / "figure.pdf").read_bytes().startswith(b"%PDF-")
    assert (output / "figure" / "figure.png").read_bytes().startswith(b"\x89PNG")
    assert "<svg" in (output / "figure" / "figure.svg").read_text(encoding="utf-8")


def test_plot_projection_keeps_missing_bill_and_rejects_different_input():
    study = small_study()
    result = run_study(
        study,
        "P-common",
        select_library,
        lambda frame, seconds: CandidateProposal(
            commands=study.terminal, source="fixture"
        ),
    )
    rows = (result.steps[0].model_copy(update={"purchase_cny": None}), result.steps[1])
    missing = result.model_copy(update={"steps": rows, "total_cost_cny": None})
    plot = study_trace_plot(study, (missing,))
    panel = next(p for p in plot.panels if p.title == "Cumulative recorded bill")
    assert panel.lines[0].y == (0, None, None)
    with pytest.raises(ValueError, match="identical input"):
        study_trace_plot(study.model_copy(update={"seed": 10002}), (result,))

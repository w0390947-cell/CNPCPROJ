"""Run and archive a four-period dispatch study against a saved network case."""

import argparse
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from oilfield_energy.bootstrap.adapters.research_catalog import ResearchCatalog
from oilfield_energy.bootstrap.adapters.research_hour import (
    run_hour_study,
    verify_hour_inventory,
)
from oilfield_energy.workflows.research_case.contracts_hour import HourStudyInput


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("study", type=Path)
    parser.add_argument(
        "--catalog", type=Path, default=Path("artifacts/research-versions")
    )
    args = parser.parse_args()
    raw = args.study.read_bytes()
    study = HourStudyInput.model_validate_json(raw)
    catalog = ResearchCatalog(args.catalog)
    source = catalog.network_case(study.source_case_id)
    if (
        source is None
        or catalog.digest(study.source_case_id) != study.source_input_sha256
    ):
        raise SystemExit("Saved case or source digest mismatch")
    verify_hour_inventory(study, source)
    result = run_hour_study(study, sha256(raw).hexdigest())
    directory = (
        args.catalog / "hourly" / study.source_case_id / result.study_input_sha256
    )
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "inputs.json").write_bytes(raw)
    result_json = result.model_dump_json(indent=2)
    (directory / "result.json").write_text(result_json + "\n", encoding="utf-8")
    if result.passed:
        # Update the case's current accepted result only after archiving the evidence.
        with NamedTemporaryFile(dir=directory.parent, delete=False) as file:
            temporary = Path(file.name)
            file.write(result_json.encode("utf-8"))
        try:
            temporary.replace(directory.parent / "current.json")
        finally:
            temporary.unlink(missing_ok=True)
    print(directory, result.solver_status, f"validated={result.passed}", flush=True)
    if not result.passed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

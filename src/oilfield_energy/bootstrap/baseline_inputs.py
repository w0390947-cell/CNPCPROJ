"""Serialize a packaged experiment and its explicit hierarchical recipe."""

import argparse
from pathlib import Path

from oilfield_energy.workflows.baseline_study.api import storage_prefix_grid

from .adapters.baseline_inputs import prepare_packaged_study
from .adapters.baseline_planner_contracts import PackagedStudyRecipe


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recipe", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.recipe.stat().st_size > 1_048_576:
        raise ValueError("recipe exceeds 1 MiB")
    recipe = PackagedStudyRecipe.model_validate_json(
        args.recipe.read_text(encoding="utf-8")
    )
    if args.output.exists():
        raise FileExistsError(args.output)
    study = prepare_packaged_study(recipe)
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / "input.json").write_text(
        study.model_dump_json(indent=2), encoding="utf-8"
    )
    (args.output / "planner.json").write_text(
        recipe.model_dump_json(indent=2), encoding="utf-8"
    )
    if recipe.library_grid is not None:
        _, manifest = storage_prefix_grid(
            study.domain, None, recipe.library_grid
        )
        (args.output / "library-grid.json").write_text(
            manifest.model_dump_json(indent=2), encoding="utf-8"
        )
    print(
        f"Prepared {len(study.observations)} minutes; no control experiment executed."
    )

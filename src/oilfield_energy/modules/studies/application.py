"""Construct separate forecast and plant inputs from one validated recipe."""

from oilfield_energy.modules.control.contracts import PlantInputs

from .contracts import RegionalStudySpec, StudySpec
from .domain import generate_profiles


def day_ahead_forecast(spec: RegionalStudySpec) -> PlantInputs:
    return generate_profiles(spec, resolution=15, forecast="day_ahead")


def generate_inputs(spec: StudySpec) -> tuple[PlantInputs, PlantInputs, PlantInputs]:
    return (
        day_ahead_forecast(spec),
        generate_profiles(spec, resolution=15, forecast="intraday"),
        generate_profiles(spec, resolution=1, forecast="plant").model_copy(
            update={"native_recipe_json": spec.model_dump_json()}
        ),
    )

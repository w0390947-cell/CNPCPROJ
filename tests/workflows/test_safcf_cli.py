"""Installed-style JSON composition for train/validate/frozen held-out recovery."""

from hashlib import sha256
import json
import pytest
from oilfield_energy.bootstrap.experiments import main
from oilfield_energy.modules.dispatch.contracts import (
    SAFCFRecoveryModel,
    SAFCFPriceScenario,
    SAFCFTrainingRequest,
    SAFCFRecoveryTraining,
    SAFCFRecoverySettings,
    SAFCFPriceForecastSettings,
    SAFCFValidationRequest,
    SAFCFWeightValidation,
    SAFCFRunRequest,
)


def test_full_scalar_cli_preserves_provenance_and_freezes_validated_weight(tmp_path):
    physical = SAFCFRecoveryModel(
        energy_min_mwh=0,
        energy_max_mwh=4,
        terminal_energy_mwh=2,
        charge_limit_mw=1,
        discharge_limit_mw=1,
        eta_charge=1,
        eta_discharge=1,
        step_hours=1,
        planned_increments_mwh=(0, 0, 0),
    )
    request = SAFCFTrainingRequest(
        physical=physical,
        samples=(SAFCFPriceScenario(seed=20001, prices_cny_per_mwh=(10, 50, 80)),),
        grid_points=3,
    )

    def execute(action, request, name):
        input_path = tmp_path / f"{name}-input.json"
        output = tmp_path / f"{name}.json"
        input_path.write_text(request.model_dump_json(), encoding="utf-8")
        main([action, str(input_path), "--output", str(output)])
        artifact = json.loads(output.read_text(encoding="utf-8"))
        assert artifact["request"] == request.model_dump(mode="json")
        assert len(artifact["source_sha256"]) == 64
        return artifact["result"]

    training = SAFCFRecoveryTraining.model_validate(
        execute("safcf-train", request, "training")
    )
    settings = SAFCFRecoverySettings(
        band="original-point", scenario_count=1, online_grid_points=2
    )
    forecast = SAFCFPriceForecastSettings()
    validation_request = SAFCFValidationRequest(
        training=training,
        samples=(SAFCFPriceScenario(seed=1001, prices_cny_per_mwh=(10, 50, 80)),),
        initial_energy_mwh=1.5,
        history_prices=(20, 30, 40),
        settings=settings,
        weights=(0, 1),
        forecast=forecast,
    )
    validation = SAFCFWeightValidation.model_validate(
        execute("safcf-validate", validation_request, "validation")
    )
    assert validation.selected_weight == 0
    assert (
        validation.forecast_sha256
        == sha256(forecast.model_dump_json().encode()).hexdigest()
    )
    values = dict(
        training=training,
        actual=SAFCFPriceScenario(seed=10001, prices_cny_per_mwh=(10, 50, 80)),
        initial_energy_mwh=1.5,
        history_prices=(20, 30, 40),
        settings=settings.model_copy(update={"offline_weight": 0}),
        forecast=forecast,
    )
    with pytest.raises(ValueError, match="requires validation"):
        SAFCFRunRequest(**values)
    run = SAFCFRunRequest(**values, validation=validation)
    result = execute("safcf-run", run, "execution")
    assert result["complete"] and result["total_cost_cny"] == pytest.approx(5)
    assert result["bounds"]["degenerate_nodes"] == [0, 1, 2, 3]
    with pytest.raises(ValueError, match="configuration"):
        SAFCFRunRequest(**(values | {"settings": settings}), validation=validation)

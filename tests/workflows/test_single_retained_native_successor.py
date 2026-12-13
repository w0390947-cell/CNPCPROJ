"""A safe native minute may retain its certified finite successor."""

import pytest

from oilfield_energy.kernel.intervals import Interval
from oilfield_energy.modules.resources.contracts import TubeCommand, TubeState
from oilfield_energy.modules.studies.contracts import (
    ExternalCycle,
    ExternalSample,
    SecondInputPolicy,
)
from oilfield_energy.workflows.single_execution.api import (
    UnifiedSingleController,
    verify_unified_execution,
)
from oilfield_energy.workflows.single_execution.contracts import (
    BoundedBusLoad,
    FiniteBackup,
    FirmGeneration,
    SingleForecastEnvelope,
    SingleResearchPolicy,
    UnifiedDomain,
    UnifiedExecution,
)
from tests.support.path_sampling import case, network, renewable_case


@pytest.mark.parametrize("retain,plans_after_first", [(False, 2), (True, 1)])
@pytest.mark.parametrize("release_history", [False, True])
def test_past_excursion_retains_only_a_certified_successor(
    retain: bool, plans_after_first: int, release_history: bool
) -> None:
    model, _, _ = case()
    command = TubeCommand(p_mw=(0,), q_mvar=(0,))
    initial = TubeState(p_mw=(0,), q_mvar=(0,), energy_mwh=5)
    forecast = SingleForecastEnvelope(
        loads=(
            BoundedBusLoad(
                bus="b", p_mw=Interval(low=1.9, high=2.1), q_mvar=Interval(low=1, high=1)
            ),
        ),
        generation=(),
    )
    observed = forecast.model_copy(
        update={"loads": (forecast.loads[0].model_copy(update={"p_mw": Interval(low=2, high=2)}),)}
    )
    domain = UnifiedDomain(
        research=SingleResearchPolicy(
            recertify_forecast_excursions=True,
            retain_certified_external_successor=retain,
        ),
        network=network(),
        devices=model,
        forecasts=(forecast,) * 2,
        finite_backup=FiniteBackup(commands=(command,) * 2, checkpoints=()),
        terminal_command=command,
        p_band_mw=0.1,
        q_band_mvar=0.1,
        response_steps=1,
        context_id="retained-native-successor",
    )
    controller = UnifiedSingleController(domain, initial)
    original = ExternalSample(load_p_mw=(2,), load_q_mvar=(1,), available_mw=(0,))
    pulse = original.model_copy(update={"load_p_mw": (2.06,)})
    external = ExternalCycle(
        start_second=0,
        bus_ids=("b",),
        resource_ids=("pcs",),
        policy=SecondInputPolicy(),
        source="captured_profile_with_native_variation",
        source_sha256="test",
        samples=(original,) * 20 + (pulse,) * 20 + (original,) * 21,
    )
    first = controller.advance(
        observed,
        context_id=domain.context_id,
        target=(2, 1),
        proposal=None,
        external=external,
    )
    assert first.first_forecast_excursion is not None
    assert first.first_forecast_excursion.second == 20
    assert first.simulation is not None and all(first.simulation.interval_certified)
    assert first.external_continuation == "certified"
    assert len(controller.plans) == plans_after_first
    saved_plans = tuple(controller.plans)
    if release_history:
        controller.release_persisted_history()
        assert not controller.steps and len(controller.plans) == 1

    outside = original.model_copy(update={"load_p_mw": (2.2,)})
    second = controller.advance(
        observed,
        context_id=domain.context_id,
        target=(2, 1),
        proposal=None,
        external=external.model_copy(
            update={"start_second": 60, "samples": (original,) * 60 + (outside,)}
        ),
    )
    assert second.external_continuation == "unproven"
    assert controller.assumption_violated
    assert second.step == 1 and second.plan_index == plans_after_first - 1
    assert len(controller.plans) == (1 if release_history else plans_after_first)
    verify_unified_execution(
        UnifiedExecution(
            version=domain.version,
            domain=domain,
            initial=initial,
            status="assumption_violated",
            reason=controller.failure,
            requested_steps=2,
            steps=(first, second),
            plans=saved_plans,
            terminal_proof_digest=controller.terminal_proof_digest,
            tracking_status="not_assessed",
        )
    )


@pytest.mark.parametrize("wind_q,admitted", [(0.0, True), (0.3, False)])
def test_different_actual_endpoint_still_recertifies_finite_successor(
    wind_q: float,
    admitted: bool,
) -> None:
    model, initial, command = renewable_case()
    initial = initial.model_copy(update={"q_mvar": (wind_q, 0)})
    command = command.model_copy(update={"q_mvar": (wind_q, 0)})
    forecast = SingleForecastEnvelope(
        loads=(
            BoundedBusLoad(bus="b", p_mw=Interval(low=4, high=4), q_mvar=Interval(low=1, high=1)),
        ),
        generation=(FirmGeneration(resource_id="wind", minimum_available_mw=2),),
    )
    domain = UnifiedDomain(
        research=SingleResearchPolicy(
            recertify_forecast_excursions=True,
            retain_certified_external_successor=True,
        ),
        network=network(),
        devices=model,
        forecasts=(forecast,) * 2,
        finite_backup=FiniteBackup(commands=(command,) * 2, checkpoints=()),
        terminal_command=command,
        p_band_mw=0.1,
        q_band_mvar=0.1,
        response_steps=1,
        context_id="new-endpoint-recertification",
    )
    normal = ExternalSample(load_p_mw=(4,), load_q_mvar=(1,), available_mw=(2, 0))
    curtailed = normal.model_copy(update={"available_mw": (0.2, 0)})
    external = ExternalCycle(
        start_second=0,
        bus_ids=("b",),
        resource_ids=("wind", "pcs"),
        policy=SecondInputPolicy(),
        source="captured_profile_with_native_variation",
        source_sha256="test",
        samples=(normal,) * 20 + (curtailed,) * 10 + (normal,) * 31,
    )
    controller = UnifiedSingleController(domain, initial)
    step = controller.advance(
        forecast,
        context_id=domain.context_id,
        target=(3, 1),
        proposal=None,
        external=external,
    )
    assert step.cycle_evidence is not None
    assert step.after != step.cycle_evidence.predicted_endpoint
    if admitted:
        assert step.external_continuation == "certified", controller.failure
        assert len(controller.plans) == 2 and controller.plans[-1].start_step == 1
    else:
        assert step.external_continuation == "unproven"
        assert "device path capability: wind" in controller.failure
        assert len(controller.plans) == 1

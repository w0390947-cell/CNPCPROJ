"""Compare held renewable and load bounds with independent sample inputs."""

from datetime import datetime, timezone
from fractions import Fraction
from math import isclose

import pytest

from oilfield_energy.modules.control.contracts import BusSeries, PlantInputs
from oilfield_energy.modules.studies.api import (
    captured_load_observation_bounds,
    captured_renewable_observation_bounds,
    captured_renewable_opening_end_mw,
    generate_external_cycle,
)
from oilfield_energy.modules.studies.contracts import SamplingStepSeconds, SecondInputPolicy
from tests.support.path_sampling import renewable_case


@pytest.mark.parametrize("stride", [1, 5, 10])
@pytest.mark.parametrize("baseline", [0.1, 1.0, 2.001])
def test_observation_bounds_enclose_held_captured_samples(
    stride: SamplingStepSeconds, baseline: float
) -> None:
    model, _, _ = renewable_case()
    plant = PlantInputs(
        start=datetime(2026, 1, 1, 8, 12, 17, tzinfo=timezone.utc),
        step_minutes=15,
        load_p=(BusSeries(bus_id="b", values=(4.0,)),),
        load_q=(BusSeries(bus_id="b", values=(1.0,)),),
        wind_available=(BusSeries(bus_id="b", values=(baseline,)),),
        pv_available=(),
    )
    for seed, common, correlation in ((4, 0.0, 30), (12, 0.4, 29), (98, 1.0, 108)):
        policy = SecondInputPolicy(
            seed=seed,
            common_fraction=common,
            correlation_seconds=correlation,
            step_seconds=stride,
            renewable_fraction=0.02,
            load_fraction=0.035,
        )
        cycle = generate_external_cycle(
            plant,
            model,
            ("b",),
            0,
            policy=policy,
            hold_baseline=True,
            availability_by_id={"wind": (baseline,)},
        )
        start = cycle.samples[0].available_mw[0]
        end = captured_renewable_opening_end_mw(start, baseline, model.resources[0].p.high, policy)
        for index, sample in enumerate(cycle.samples):
            time = Fraction(index * stride, 60)
            assert Fraction(sample.available_mw[0]) >= (1 - time) * Fraction(
                start
            ) + time * Fraction(end)
        clock = plant.start.hour * 3600 + plant.start.minute * 60 + plant.start.second
        for opened in (0, 10 // stride, 60 // stride):
            prior = cycle.samples[opened - 1] if opened else None
            prior_second = clock + (opened - 1) * stride
            bounds = captured_renewable_observation_bounds(
                cycle.samples[opened].available_mw[0],
                baseline,
                model.resources[0].p.high,
                clock + opened * stride,
                60 - opened * stride,
                policy,
                previous_observation=None
                if prior is None
                else (prior_second, prior.available_mw[0]),
            )
            assert all(
                band.contains(sample.available_mw[0])
                for band, sample in zip(bounds, cycle.samples[opened:], strict=True)
            )
            load_bounds = captured_load_observation_bounds(
                cycle.samples[opened].load_p_mw[0],
                4,
                clock + opened * stride,
                60 - opened * stride,
                policy,
                previous_observation=None if prior is None else (prior_second, prior.load_p_mw[0]),
            )
            assert all(
                band.contains(sample.load_p_mw[0])
                for band, sample in zip(load_bounds, cycle.samples[opened:], strict=True)
            )


def test_opening_measurement_tightens_only_the_dependent_availability_intervals() -> None:
    policy = SecondInputPolicy(renewable_fraction=0.02)
    bounds = captured_renewable_observation_bounds(1.02, 1, 2, 0, 60, policy)
    assert bounds[0].low == bounds[0].high == 1.02
    assert bounds[15].low == pytest.approx(1.0)
    assert bounds[30].low == pytest.approx(0.98)
    unobserved = captured_renewable_observation_bounds(None, 1, 2, 0, 60, policy)
    assert unobserved[0].low == pytest.approx(0.98)
    assert unobserved[0].high == pytest.approx(1.02)
    assert bounds[30:] == unobserved[30:]
    capped = captured_renewable_observation_bounds(1, 1, 1, 0, 60, policy)
    assert capped[15].low == pytest.approx(0.99)
    assert capped[15].high == 1
    with pytest.raises(ValueError, match="outside the declared captured disturbance"):
        captured_renewable_observation_bounds(1.03, 1, 2, 0, 60, policy)


def test_uncapped_load_uses_the_load_disturbance_range() -> None:
    policy = SecondInputPolicy(load_fraction=0.1, renewable_fraction=0.01)
    bounds = captured_load_observation_bounds(1.1, 1, 0, 60, policy)
    assert bounds[0].low == bounds[0].high == 1.1
    assert isclose(bounds[15].low, 1.0)
    assert isclose(bounds[15].high, 1.1)
    assert isclose(bounds[30].low, 0.9)
    assert isclose(bounds[30].high, 1.1)
    with pytest.raises(ValueError, match="outside the declared captured disturbance"):
        captured_load_observation_bounds(1.11, 1, 0, 60, policy)


def test_earlier_measurement_tightens_the_same_disturbance_segment() -> None:
    policy = SecondInputPolicy(load_fraction=0.1)
    single = captured_load_observation_bounds(1.01, 1, 10, 30, policy)
    pair = captured_load_observation_bounds(1.01, 1, 10, 30, policy, previous_observation=(0, 1.02))
    assert pair[20].contains(0.99)
    assert pair[20].high - pair[20].low < 1e-11
    assert single[20].low < pair[20].low < pair[20].high < single[20].high
    assert pair[-1].contains((2 * 0.99 + 0.9) / 3)
    assert pair[-1].contains((2 * 0.99 + 1.1) / 3)
    at_knot = captured_load_observation_bounds(0.99, 1, 30, 30, policy)
    assert at_knot == captured_load_observation_bounds(
        0.99, 1, 30, 30, policy, previous_observation=(10, 1.01)
    )
    with pytest.raises(ValueError, match="conflict within the same disturbance segment"):
        captured_load_observation_bounds(0.9, 1, 10, 30, policy, previous_observation=(0, 1.1))


def test_earlier_saturated_observation_does_not_assume_its_unclipped_value() -> None:
    policy = SecondInputPolicy(renewable_fraction=0.1)
    bounds = captured_renewable_observation_bounds(
        0.99, 1, 1, 15, 15, policy, previous_observation=(0, 1)
    )
    assert bounds[-1].contains(0.96)
    assert isclose(bounds[-1].low, 0.9)
    assert isclose(bounds[-1].high, 0.98)

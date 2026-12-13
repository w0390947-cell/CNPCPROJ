"""Verify that a streamed bridge retains the same minute evidence as the controller."""

from fractions import Fraction
from gzip import open as open_gzip
from hashlib import sha256
from math import isclose, sqrt
from pathlib import Path

import pytest

from experiments.optimization_goal.audit_cluster_native_pcc import ExchangeBounds
from experiments.optimization_goal.cluster_bridge_trace import ClusterBridgeTrace
from oilfield_energy.workflows.cluster_execution.api import (
    ClusterSafetyController,
    replay_cluster_safety,
)
from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyStep
from tests.support.cluster_safety import observed, safety_domain
from tests.support.external_inputs import cluster_external


def test_integrated_pcc_power_factor_counts_reactive_energy_in_both_directions() -> None:
    exchange = ExchangeBounds()
    exchange.add(Fraction(1), Fraction(-2), Fraction(-1))
    exchange.add(Fraction(1), Fraction(1), Fraction(2))
    result = exchange.report()
    assert isclose(result["import_lower_mwh"], 2 / 3600)
    assert isclose(result["absolute_q_upper_mvarh"], 4 / 3600)
    power_factor = result["integrated_power_factor_lower"]
    assert power_factor is not None
    assert isclose(power_factor, 1 / sqrt(5), abs_tol=1e-12)
    assert power_factor <= 1 / sqrt(5)


def test_native_bridge_stream_round_trips_without_previous_in_memory_steps(tmp_path: Path) -> None:
    domain = safety_domain(reserve=False)
    retained = ClusterSafetyController(domain)
    streamed = ClusterSafetyController(domain)
    path = tmp_path / "steps.jsonl.gz"
    archive = ClusterBridgeTrace(path)
    for minute in range(3):
        measurements = observed(domain, minute)
        external = cluster_external(domain, measurements, minute=minute)
        expected = retained.advance(measurements, None, external=external)
        step = streamed.advance(measurements, None, external=external)
        assert step == expected
        archive.append(step)
        del streamed.steps[:-1]
        assert len(streamed.steps) == 1

    with open_gzip(path, "rb") as evidence:
        reconstructed = tuple(ClusterSafetyStep.model_validate_json(line) for line in evidence)
    assert reconstructed == tuple(retained.steps)
    assert (
        replay_cluster_safety(retained.evidence().model_copy(update={"steps": reconstructed})) == 3
    )
    assert archive.manifest()["records"] == 3
    assert archive.manifest()["sha256"] == sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="local bridge clock"):
        archive.append(retained.steps[0])
    with pytest.raises(FileExistsError):
        ClusterBridgeTrace(path)

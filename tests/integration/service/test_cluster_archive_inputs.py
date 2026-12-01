"""Bounded file decoding rejects invalid batches before creating output."""

import json

import pytest

from oilfield_energy.bootstrap.adapters import cluster_case, cluster_study
from oilfield_energy.service import SimulationRequest


def test_old_case_builder_exports_refer_to_the_moved_objects():
    for name in (
        "ClusterStudySpec",
        "build_cluster_study",
        "mechanism_study_spec",
        "study_delivery_policy",
    ):
        assert getattr(cluster_study, name) is getattr(cluster_case, name)


@pytest.mark.parametrize(
    "payload",
    [[], {}, [1], [{"scenario_type": "single_microgrid"}], [{"unknown": True}]],
)
def test_invalid_batch_creates_no_archive(tmp_path, payload):
    source = tmp_path / "input.json"
    source.write_text(json.dumps(payload), encoding="utf-8")
    output = tmp_path / "output"
    with pytest.raises(ValueError):
        cluster_study.run_cluster_batch(source, output)
    assert not output.exists()


def test_input_bytes_are_bounded_before_decode(tmp_path):
    source = tmp_path / "input.json"
    source.write_bytes(b"[" + b" " * 50)
    output = tmp_path / "output"
    with pytest.raises(ValueError, match="max_input_bytes"):
        cluster_study.run_cluster_batch(
            source, output, limits=cluster_study.ClusterBatchLimits(max_input_bytes=20)
        )
    assert not output.exists()


def test_request_count_is_bounded_before_running_any_case(tmp_path):
    source = tmp_path / "input.json"
    request = SimulationRequest(scenario_type="cluster_coordination").model_dump(
        mode="json"
    )
    source.write_text(json.dumps([request, request]), encoding="utf-8")
    output = tmp_path / "output"
    with pytest.raises(ValueError, match="max_requests"):
        cluster_study.run_cluster_batch(
            source, output, limits=cluster_study.ClusterBatchLimits(max_requests=1)
        )
    assert not output.exists()


@pytest.mark.parametrize("limit", [0, -1, True, 1.5])
def test_batch_limits_require_positive_integers(limit):
    with pytest.raises(ValueError):
        cluster_study.ClusterBatchLimits(max_requests=limit)

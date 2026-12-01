"""Public HTTP regression for the retired demo record routes."""

import pytest

from oilfield_energy.web_api import create_app
from tests.support.http_client import running_client


@pytest.mark.parametrize(
    "path",
    [
        "/api/single-example/library",
        "/api/single-example/library/core",
        "/api/patent2/library",
        "/api/patent2/library/normal",
        "/api/research/archives/core",
        "/api/research/archives/low_energy/original",
        "/api/simulations/library:core",
    ],
)
def test_retired_demo_records_are_unavailable(path, tmp_path):
    with running_client(create_app(root=tmp_path / "jobs")) as client:
        assert client.get(path).status_code == 404

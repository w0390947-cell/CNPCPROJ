import asyncio
from hashlib import sha256
import json

import pytest

from oilfield_energy.entrypoints.public_http import PublicRecordMiddleware
from oilfield_energy.modules.reporting.api import public_json, public_record


def test_region_scope_and_consistent_feeder_references():
    row = public_record(
        {
            "region_id": "YA_B",
            "延安": "化镰线",
            "flows": {"YA_B_HUALIAN_NEAR": 1.25},
            "target": "YA_B_HUALIAN_NEAR",
        }
    )
    assert row["YA_B"] == "FDR_B02线"
    assert row["flows"][row["target"]] == 1.25
    assert public_record(["延安", "延安微网B和C", "延安微网 C"]) == [
        "REGION_TBD",
        "YA_B、YA_C",
        "YA_C",
    ]
    with pytest.raises(ValueError, match="重复字段"):
        public_record({"山城": 1, "SC": 2})


def test_escaped_snapshot_has_its_own_verifiable_bytes():
    snapshot = json.dumps({"bus": "化镰", "p": 10.75})
    source = {
        "input_snapshot_json": snapshot,
        "input_sha256": sha256(snapshot.encode()).hexdigest(),
    }
    wire = json.dumps(source).encode()
    coded = json.loads(public_json(wire))
    assert json.loads(coded["input_snapshot_json"]) == {"bus": "FDR_B02", "p": 10.75}
    assert (
        coded["input_sha256"]
        == sha256(coded["input_snapshot_json"].encode()).hexdigest()
    )
    assert source["input_snapshot_json"] == snapshot
    with pytest.raises(ValueError, match="摘要"):
        public_json(json.dumps({**source, "input_sha256": "0" * 64}).encode())


def test_websocket_status_and_close_reason_follow_http_convention():
    async def stream(scope, receive, send):
        await send(
            {"type": "websocket.send", "text": json.dumps({"message": "山城设备"})}
        )
        await send({"type": "websocket.close", "code": 1000, "reason": "榆树"})

    messages = []

    async def collect(message):
        messages.append(message)

    asyncio.run(PublicRecordMiddleware(stream)({"type": "websocket"}, None, collect))
    assert json.loads(messages[0]["text"]) == {"message": "SC设备"}
    assert messages[1]["reason"] == "YA_C"

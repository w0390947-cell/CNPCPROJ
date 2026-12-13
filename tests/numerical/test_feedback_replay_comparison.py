"""Paired replay checks must distinguish published, accepted and achieved trajectories."""

import gzip
import json
from hashlib import sha256

import pytest

from experiments.optimization_goal.compare_feedback_replays import pair_day


def archive(folder, key, power, *, load=2.0, count=1, missing=False):
    def command(p):
        return dict(p_mw=[p], q_mvar=[0.0])

    def state(p):
        return dict(**command(p), storage_energy_mwh={})

    records = []
    for minute in range(2):
        samples = [
            dict(elapsed_seconds=t, state=state(0.0 if t in (0, 60) else power))
            for t in range(61)
        ]
        step = dict(
            step=minute,
            command=command(power),
            simulation=dict(external=dict(load=load), device=dict(samples=samples)),
            before=state(0.0),
            after=state(0.0),
        )
        if minute == 1 and not missing:
            step["renewable_revisions"] = [
                dict(
                    slot=dict(release_second=3),
                    elapsed_seconds=0.1,
                    status="adopted",
                    schedule=command(power),
                )
            ]
        records.append(json.dumps(dict(step=step)).encode() + b"\n")
    raw = b"".join(records)
    data, proof, plan = (
        folder / (key + suffix) for suffix in (".gz", ".audit", ".plan")
    )
    data.write_bytes(gzip.compress(raw))
    plan.write_text(
        json.dumps(dict(domain=dict(finite_backup=dict(commands=[command(0.0)] * 2)))),
        encoding="utf8",
    )
    proof.write_text(
        json.dumps(
            dict(
                minutes=2,
                matched_external_minutes=2,
                recorded_certified_intervals=120,
                point_bill=dict(full_period_purchased_mwh=(load - power) / 30),
                archive_decoded_sha256=sha256(raw).hexdigest(),
                plan_sha256=sha256(plan.read_bytes()).hexdigest(),
                adopted_renewable_revisions=count,
                retained_renewable_revisions=0,
            )
        ),
        encoding="utf8",
    )
    return data, proof, plan


def run(folder, **kwargs):
    left = archive(folder, "a", 0.1)
    right = archive(folder, "b", 0.2, **kwargs)
    return pair_day(*zip(left, right, strict=True))


def test_keeps_omitted_empty_slots_and_command_changes_separate(tmp_path):
    result = run(tmp_path)
    assert not result["published_deltas"]
    assert len(result["command_deltas"]) == 2
    assert result["states"] == {"adopted/adopted": 1}
    assert result["changed_sample_count"] == 118
    assert result["gross_injection_delta_mwh"] == pytest.approx(0.1 * 118 / 3600)
    assert run(tmp_path, missing=True, count=0)["slot_count_changes"] == [1]


def test_rejects_dropped_slot_and_unmatched_weather(tmp_path):
    with pytest.raises(ValueError, match="slot count"):
        run(tmp_path, missing=True)
    with pytest.raises(ValueError, match="input"):
        run(tmp_path, load=2.1)

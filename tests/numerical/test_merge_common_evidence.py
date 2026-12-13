"""The same native interval may never be counted as both a parent and a child."""

import pytest

from experiments.optimization_goal.merge_common_evidence import combine


def fixture():
    row = dict(minimum=0.96, maximum=1.04, loading=0.6, receiving_lower={"in": 1.0})
    base = dict(
        exact_return=True,
        certified=1,
        windows=[dict(**row, start=0, width=1)],
        unproven={"1": "gap"},
        certified_exchange_only={
            "joint": dict(
                import_lower_mwh=1,
                absolute_q_upper_mvarh=0,
                receiving_unproven_intervals=0,
            )
        },
    )
    parts = [
        dict(**row, width=0.25, exchange={"joint": [3600, -7200, 0]}),
        dict(**row, width=0.75, exchange={"joint": [0, -1200, 2400]}),
    ]
    refinement = dict(
        exact_return=True, unproven=[], certified_seconds=2, partitions={"1": parts}
    )
    return base, refinement


def test_duration_weighting():
    base, refinement = fixture()
    result = combine(base, refinement, 2)["integrated"]["joint"]
    assert result["import_lower_mwh"] == 1.25
    assert result["absolute_q_upper_mvarh"] == 1.0
    assert result["pf_lower"] == pytest.approx(1.25 / (1.25**2 + 1) ** 0.5)


@pytest.mark.parametrize(
    "fault", ["overlap", "missing", "negative", "partial", "terminal", "return"]
)
def test_reject_unbound_intervals(fault):
    base, refinement = fixture()
    match fault:
        case "overlap":
            base["windows"][0]["start"] = 1
        case "missing":
            refinement["partitions"].clear()
        case "negative":
            refinement["partitions"]["1"][0]["width"] = -0.25
        case "partial":
            refinement["partitions"]["1"][0]["width"] = 0.125
        case "terminal":
            refinement["partitions"]["1"][0]["receiving_lower"] = {}
        case "return":
            refinement["exact_return"] = False
    with pytest.raises(ValueError):
        combine(base, refinement, 2)

"""Do not resume from a journal with a missing trailer, partial line or wrong binding."""

from gzip import compress
from hashlib import sha256

import pytest

from experiments.optimization_goal.meter_single_forecast import recorded_minutes


@pytest.mark.parametrize("cut", [8, 12])
def test_truncated_last_member_is_not_a_checkpoint(tmp_path, cut):
    raw = compress(b"[1,2,3]\n", mtime=0)[:-cut]
    path = tmp_path / "partial.gz"
    path.write_bytes(raw)
    with pytest.raises(EOFError):
        next(recorded_minutes(path, 1, sha256(raw).hexdigest()))


def test_journal_digest_and_cardinality_checked_before_final_row(tmp_path):
    path = tmp_path / "extra.gz"
    raw = compress(b"{}\n") + compress(b"{}\n")
    path.write_bytes(raw)
    with pytest.raises(ValueError, match="digest differs"):
        next(recorded_minutes(path, 1, "0" * 64))
    with pytest.raises(ValueError, match="length differs"):
        next(recorded_minutes(path, 1, sha256(raw).hexdigest()))

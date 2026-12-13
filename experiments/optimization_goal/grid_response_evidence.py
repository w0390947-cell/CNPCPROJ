"""Offline provisional GB/T 33592-2017 §8.2 timing screen. No action or protection settings."""

import argparse
import json
from hashlib import sha256
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt


class Event(BaseModel):
    """Independent time brackets in microseconds, voltage in millionths of nominal.

    The input must bound one sustained event on a single synchronized clock.
    For an observed disconnection, the voltage band must persist until the
    transition. Otherwise the record must confirm continued connection through
    the specified last timestamp. Small-signal AC results cannot imply this.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)
    event_id: str = Field(min_length=1)
    connection: str
    voltage_ppm: tuple[StrictInt, StrictInt]
    onset_us: tuple[StrictInt, StrictInt]
    disconnection_us: tuple[StrictInt, StrictInt] | None = None
    connected_through_us: StrictInt | None = None
    synchronized: StrictBool
    sustained: StrictBool
    initially_connected: StrictBool


def screen(event):
    lo, hi = event.voltage_ppm
    first, last = event.onset_us
    if lo < 0 or lo > hi or first > last:
        raise ValueError("invalid voltage or onset bracket")
    if event.disconnection_us is not None and event.connected_through_us is not None:
        raise ValueError("ambiguous response evidence")
    if event.connection not in {"public_6kV", "public_10kV", "grid_35kV"}:
        return dict(status="outside_screen_scope")
    if not (event.synchronized and event.sustained and event.initially_connected):
        return dict(status="unverified_event")
    if hi <= 1_100_000:
        return dict(status="not_exercised")
    if lo <= 1_100_000:
        return dict(status="uncertain_onset")
    strictest = 200_000 if hi >= 1_350_000 else 2_000_000
    longest = 200_000 if lo >= 1_350_000 else 2_000_000
    verdict = dict(deadline_us=[strictest, longest])
    if event.disconnection_us is not None:
        a, b = event.disconnection_us
        if a > b or b < first:
            raise ValueError("invalid response chronology")
        lower, upper = a - last, b - first
        verdict["delay_us"] = [lower, upper]
        if lower < 0:
            return dict(**verdict, status="uncertain_sequence")
        if upper <= strictest:
            return dict(**verdict, status="within_window")
        if lower > longest:
            return dict(**verdict, status="late")
        return dict(**verdict, status="indeterminate")
    if event.connected_through_us is not None:
        if event.connected_through_us < last:
            raise ValueError("record ends before confirmed onset")
        if event.connected_through_us - last > longest:
            return dict(**verdict, status="late")
    return dict(**verdict, status="no_confirmed_response")


def audit(raw):
    records = [Event.model_validate(row) for row in json.loads(raw)]
    if not records or len(set(row.event_id for row in records)) != len(records):
        raise ValueError("empty records or duplicate event")
    return dict(
        scope="provisional_timing_screen_only_not_a_field_certificate",
        input_sha256=sha256(raw).hexdigest(),
        script_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
        events={r.event_id: screen(r) for r in records},
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = audit(args.records.read_bytes())
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(result, stream, indent=2, ensure_ascii=False, allow_nan=False)

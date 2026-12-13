"""Measure device reconstruction and envelope costs in the installed two-minute runner."""

import json
from functools import wraps
from hashlib import sha256
from pathlib import Path
from time import process_time_ns, perf_counter_ns
from unittest.mock import patch
from contextlib import ExitStack

from oilfield_energy.workflows.single_execution.api import RenewableForecastAdmission
from . import run_installed_renewable_packet as runner


def profile_method(target, name, journal):
    original = getattr(target, name)

    @wraps(original)
    def timed(self, *args, **kwargs):
        row = dict(method=name)
        if name == "certify":
            row["release"] = args[1] if len(args) > 1 else kwargs["start_second"]
        journal.append(row)
        start = perf_counter_ns()
        cpu = process_time_ns()
        try:
            value = original(self, *args, **kwargs)
            row["completed"] = True
            return value
        finally:
            row["cpu_ns"] = process_time_ns() - cpu
            row["wall_ns"] = perf_counter_ns() - start

    return patch.object(target, name, timed)


def main():
    import sys

    output = Path(sys.argv[3]).with_suffix(".timing.json")
    if output.exists():
        raise FileExistsError(output)
    events = []
    with ExitStack() as stack:
        for name in ("_command_power", "_injection_envelopes", "certify"):
            stack.enter_context(
                profile_method(RenewableForecastAdmission, name, events)
            )
        runner.main()
    report = Path(sys.argv[3]).read_bytes()
    with output.open("x", encoding="utf8") as stream:
        json.dump(
            dict(
                scope="instrumented_installed_packet_with_original_deadlines",
                script=sha256(Path(__file__).read_bytes()).hexdigest(),
                report=sha256(report).hexdigest(),
                events=events,
            ),
            stream,
            indent=2,
        )


if __name__ == "__main__":
    main()

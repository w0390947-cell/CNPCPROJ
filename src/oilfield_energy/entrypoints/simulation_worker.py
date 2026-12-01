"""Arm process ownership before importing the numerical service or its SDKs."""

import argparse
from pathlib import Path

from oilfield_energy.runtime.worker_lifetime import watch_owner_pipe


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--session", type=Path, required=True)
    parser.add_argument("--managed", action="store_true")
    args = parser.parse_args()
    if args.managed:
        watch_owner_pipe()

    # Deliberately after the guard: slow numerical imports are revocable too.
    from oilfield_energy.bootstrap.simulation_worker import run_session

    run_session(args.session.resolve())


if __name__ == "__main__":
    main()

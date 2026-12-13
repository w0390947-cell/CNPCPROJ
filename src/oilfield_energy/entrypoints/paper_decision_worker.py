"""One-shot paper worker entry point."""

import sys

from oilfield_energy.runtime.worker_lifetime import watch_owner_pipe


def main() -> None:
    arguments = sys.argv[1:]
    if "--managed" in arguments:
        watch_owner_pipe()
        arguments.remove("--managed")
    # Arm ownership before importing numerical solvers and their dependencies.
    from oilfield_energy.bootstrap.paper_decision_worker import main as worker_main

    worker_main(arguments)


if __name__ == "__main__":
    main()

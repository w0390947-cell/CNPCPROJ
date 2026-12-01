"""Real session protocol with a fixed historical result, never a solver stand-in.

Only job lifecycle tests launch this script. Production session persistence and
owner revocation remain real; computation is explicitly injected here. The
fixture retains its original model/evidence identities and is not re-certified.
"""

import argparse
import time
from pathlib import Path

from oilfield_energy.runtime.worker_lifetime import watch_owner_pipe


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--session", type=Path, required=True)
    parser.add_argument("--managed", action="store_true")
    parser.add_argument("--gate", type=Path, required=True)
    parser.add_argument("--fixture", type=Path, required=True)
    args = parser.parse_args()
    if args.managed:
        watch_owner_pipe()

    from oilfield_energy import job_worker
    from oilfield_energy.service import ProgressUpdate, SimulationResult

    historical = SimulationResult.model_validate_json(args.fixture.read_bytes())

    def compute(request, callback, *, live_callback=None, trace=None):
        callback(
            ProgressUpdate(
                stage="validating", label="历史结果协议夹具，未执行数值求解", sequence=4
            )
        )
        # Long requests remain running until actual owner-pipe revocation.
        while request.steps >= 96 or not args.gate.exists():
            time.sleep(0.01)
        assert request.steps == historical.metadata.steps
        callback(
            ProgressUpdate(stage="succeeded", label="协议夹具计算边界完成", sequence=6)
        )
        return historical

    job_worker.run_simulation = compute
    job_worker.run_session(args.session, managed=False)


if __name__ == "__main__":
    main()

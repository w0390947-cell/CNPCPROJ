"""Pause before numerical composition to probe the real worker's early guard.

This script is test infrastructure, not a substitute numerical simulator. It
runs the production entrypoint and never manufactures simulation evidence.
"""

import json
import os
import sys
import time
from importlib.abc import MetaPathFinder
from pathlib import Path

load_sdk = "--probe-numerical-import" in sys.argv
if load_sdk:
    sys.argv.remove("--probe-numerical-import")


class PauseComposition(MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname == "oilfield_energy.bootstrap.simulation_worker":
            if load_sdk:
                import numpy
                import scipy.linalg
                import cvxpy
                import pyscipopt

                assert numpy and scipy.linalg and cvxpy and pyscipopt
            session = Path(sys.argv[sys.argv.index("--session") + 1])
            (session / "ready.json").write_text(
                json.dumps({"pid": os.getpid(), "loaded": sorted(sys.modules)}),
                encoding="utf-8",
            )
            time.sleep(30)
            raise RuntimeError(
                "ownership was not revoked while composition was blocked"
            )
        return None


sys.meta_path.insert(0, PauseComposition())

from oilfield_energy.entrypoints.simulation_worker import main  # noqa: E402

main()

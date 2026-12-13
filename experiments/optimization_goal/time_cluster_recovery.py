"""Time opening admission and native execution separately on a verified backup capture."""

import argparse
import json
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.dispatch.contracts import ClusterIntervalObjective
from oilfield_energy.modules.dispatch.highs import select_loss_voltage_options
from oilfield_energy.workflows.cluster_execution.api import ClusterSafetyController
from oilfield_energy.workflows.cluster_execution.api import (
    bind_cluster_domain,
    certify_cluster_finite_step,
    cluster_finite_continuation,
)
from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyEvidence

from .replay_cluster_local_recovery import nominal_budget


class TimedController(ClusterSafetyController):
    def reset_times(self):
        self.simulation_times = []
        self.proof_times = []

    def _simulate(self, *args, **kwargs):
        start = perf_counter()
        try:
            return super()._simulate(*args, **kwargs)
        finally:
            self.simulation_times.append(perf_counter() - start)

    def certify_candidate(self, *args, **kwargs):
        start = perf_counter()
        try:
            return super().certify_candidate(*args, **kwargs)
        finally:
            self.proof_times.append(perf_counter() - start)


def timing(path, offset, grouped):
    raw = path.read_bytes()
    evidence = ClusterSafetyEvidence.model_validate_json(raw)
    continuation = evidence.initial_continuation
    if not continuation or any(s.source != "backup" for s in evidence.steps):
        raise ValueError("backup required")
    if not 0 <= offset < len(evidence.steps):
        raise ValueError("offset outside archived window")
    domain = evidence.domain
    if grouped:
        policy = domain.policy.model_copy(update={"group_native_ac": True})
        domain = bind_cluster_domain(domain.model_copy(update={"policy": policy}))
        box = continuation.initial
        proofs = []
        for k, command in enumerate(continuation.commands):
            proof = certify_cluster_finite_step(domain, box, command, k)
            proofs.append(proof)
            box = proof.endpoints
        continuation = cluster_finite_continuation(
            domain, 0, continuation.initial, continuation.commands, tuple(proofs)
        )
    controller = TimedController(domain, build_finite_backup=lambda _: continuation)
    logs = []
    for k, s in enumerate(evidence.steps[: offset + 1]):
        if s.before != controller.states:
            raise ValueError("state differs from original")
        controller.reset_times()
        start = perf_counter()
        budget = (
            nominal_budget(domain, k, s.before, s.observed, continuation)
            if k == offset
            else 0.01845
        )
        before = perf_counter()
        step = controller.advance(
            s.observed,
            None,
            "no certified rolling dispatch",
            external=tuple(t.external for t in s.simulation),
            scale_rejected_economic=ClusterIntervalObjective("loss", budget),
            select_loss_options=select_loss_voltage_options,
            allow_loss_recovery=k == offset,
        )
        duration = perf_counter() - start
        if any(
            t.failure
            or len(t.interval_certified) != 60
            or not all(t.interval_certified)
            for t in step.simulation
        ):
            raise ValueError("native proof missing")
        logs.append(
            dict(
                minute=k,
                source=step.source,
                total=duration,
                budget=budget,
                budget_time=before - start,
                simulation=controller.simulation_times,
                admission=controller.proof_times,
                residual=duration
                - (before - start)
                - sum(controller.simulation_times)
                - sum(controller.proof_times),
                action_sha256=sha256(
                    step.model_dump_json(include={"commands", "after"}).encode()
                ).hexdigest(),
            )
        )
        print(
            path.stem,
            k,
            step.source,
            duration,
            sum(controller.simulation_times),
            sum(controller.proof_times),
            flush=True,
        )
    return dict(
        capture=sha256(raw).hexdigest(),
        logs=logs,
        context=domain.context_id,
        grouped=domain.policy.group_native_ac,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("captures", nargs="+", type=Path)
    parser.add_argument("--offset", type=int, default=2)
    parser.add_argument("--grouped", action="store_true")
    args = parser.parse_args()
    result = dict(
        source=source_digest(),
        script=sha256(Path(__file__).read_bytes()).hexdigest(),
        scope="timing_only_not_independent_replay",
        windows=[timing(p, args.offset, args.grouped) for p in args.captures],
    )
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)

"""Deterministic logical-clock helpers; never performance evidence."""

from hashlib import sha256
from oilfield_energy.bootstrap.adapters.baseline_optimizer import select_library
from oilfield_energy.bootstrap.paper_decision_worker import solve_job
from oilfield_energy.workflows.baseline_study.api import LibraryController
from oilfield_energy.workflows.baseline_study.contracts import CandidateProposal


class Clock:
    time = 0.0

    def now(self):
        return self.time

    def wait(self, seconds):
        self.time += seconds


def candidate(study):
    def provide(frame, seconds):
        return CandidateProposal(
            commands=study.terminal,
            source="explicit-first-prefix",
            frame_sha256=sha256(frame.model_dump_json().encode()).hexdigest(),
        )

    return provide


def controller(study, method="P-common"):
    return LibraryController(study, method, select_library, candidate(study))


class Worker:
    def __init__(self, clock, latency=0.2, fail=False):
        self.clock, self.latency, self.fail = clock, latency, fail
        self.job = None
        self.starts = []
        self.stops = 0

    def start(self, job):
        self.job = job
        self.started = self.clock.now()
        self.starts.append(job)

    def poll(self):
        if self.fail:
            raise RuntimeError("test worker failure")
        if self.clock.now() - self.started >= self.latency:
            return solve_job(self.job, None)
        return None

    def finish(self):
        self.stop()

    def stop(self):
        self.job = None
        self.stops += 1

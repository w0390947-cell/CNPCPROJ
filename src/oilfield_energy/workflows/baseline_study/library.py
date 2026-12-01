# pyright: strict
"""Construct a disclosed common finite inner approximation, never an optimality oracle."""

from hashlib import sha256
from math import sqrt
from collections import OrderedDict

from oilfield_energy.modules.resources.api import point_box, tube_contains
from oilfield_energy.modules.resources.contracts import TubeBox
from oilfield_energy.workflows.cluster_execution.api import (
    NetworkCertificateCache,
    TerminalCertificateCache,
    certify_cluster_physical_step,
    certify_full_reserve_box,
)
from oilfield_energy.workflows.cluster_execution.contracts import (
    JointPathCertificate as PhysicalStep,
)

from .budget import Budget
from .checks import ablated_reserve, trial_return, trial_step
from .contracts import (
    Commands,
    DeadlineProof,
    DeadlineTask,
    Frame,
    Method,
    PlanOption,
    StudyInput,
)
from .contracts_paths import (
    TrialPath as ClusterContinuation,
)
from .contracts_paths import TrialStep as JointPathCertificate
from .contracts_paths import (
    path_box_at as cluster_continuation_box_at,
)
from .ports import PathBuilder


def basic_deadline(
    study: StudyInput, boxes: tuple[TubeBox, ...], task: DeadlineTask
) -> DeadlineProof:
    """Power/energy/capacity sufficient target, deliberately not a PCC call proof."""
    components = basic_reserve_components(study, boxes, task)
    return DeadlineProof(
        task_id=task.task_id,
        verdict="passed" if components is not None and all(components) else "unknown",
        reason="product outside frozen domain"
        if components is None
        else "basic device reserve only; no network call/return claim",
    )


def basic_reserve_components(
    study: StudyInput, boxes: tuple[TubeBox, ...], task: DeadlineTask
) -> tuple[bool, bool] | None:
    """Shared energy and power criteria; failing these is not a full-call counterexample."""
    r = next(r for r in study.domain.regions if r.region == task.region)
    b = boxes[
        next(i for i, x in enumerate(study.domain.regions) if x.region == task.region)
    ]
    policy, delivery = study.domain.reserve_policy, study.domain.delivery_policy
    if policy is None or delivery is None or task.required_mw > r.required_reserve_mw:
        return None
    i = next(i for i, x in enumerate(r.devices.resources) if x.kind == "storage")
    s = r.devices.resources[i]
    q = max(abs(b.q_mvar[i].low), abs(b.q_mvar[i].high))
    cap = sqrt(max(0.0, s.s_mva**2 - q**2))
    duration = (policy.support_minutes + delivery.response_minutes) / 60
    required = task.required_mw
    # Require room for the first response command under the same lag and ramp.
    power = (
        b.p_mw[i].high + required / s.alpha_p <= min(s.p.high, cap)
        and b.p_mw[i].low - required / s.alpha_p >= max(s.p.low, -cap)
        and required <= s.ramp_p_mw
    )
    energy = (
        b.energy_mwh.low
        >= r.devices.energy_mwh.low + required * duration / r.devices.eta_discharge
        and b.energy_mwh.high
        <= r.devices.energy_mwh.high - required * duration * r.devices.eta_charge
    )
    return energy, power


def task_proofs(
    study: StudyInput,
    path: ClusterContinuation,
    tasks: tuple[DeadlineTask, ...],
    method: Method,
    budget: Budget,
    *,
    terminal_verifier: TerminalCertificateCache | None = None,
) -> tuple[DeadlineProof, ...]:
    proofs: list[DeadlineProof] = []
    cache: dict[int, DeadlineProof] = {}
    for task in tasks:
        budget.check()
        try:
            boxes = cluster_continuation_box_at(path, task.deadline_minute)
            if method == "B1-common":
                proof = basic_deadline(study, boxes, task)
            elif method == "B2-common":
                continue
            else:
                region = next(
                    r for r in study.domain.regions if r.region == task.region
                )
                if task.required_mw > region.required_reserve_mw:
                    raise ValueError(
                        "enhanced commitment requires a new full-call domain"
                    )
                if task.deadline_minute not in cache:
                    if study.settings.profile in ("full", "A1"):
                        event = certify_full_reserve_box(
                            study.domain,
                            boxes,
                            task.deadline_minute,
                            study.terminal,
                            terminal_verifier=terminal_verifier,
                        )
                        cache[task.deadline_minute] = DeadlineProof(
                            task_id=task.task_id, verdict="passed", full_event=event
                        )
                    else:
                        trial = ablated_reserve(
                            study.domain,
                            boxes,
                            task.deadline_minute,
                            study.terminal,
                            study.settings.profile,
                            terminal_verifier=terminal_verifier,
                        )
                        cache[task.deadline_minute] = DeadlineProof(
                            task_id=task.task_id, verdict="passed", ablated_event=trial
                        )
                proof = cache[task.deadline_minute].model_copy(
                    update={"task_id": task.task_id}
                )
        except ValueError as exc:
            proof = DeadlineProof(
                task_id=task.task_id, verdict="unknown", reason=str(exc)
            )
        budget.check()
        proofs.append(proof)
    return tuple(proofs)


def build_path(
    study: StudyInput,
    frame: Frame,
    prefix: tuple[Commands, ...],
    *,
    terminal_verifier: TerminalCertificateCache | None = None,
) -> ClusterContinuation:
    boxes = tuple(point_box(s) for s in frame.states)
    initial = boxes
    steps: list[JointPathCertificate] = []
    for i, command in enumerate(prefix):
        step = trial_step(
            study.domain, boxes, command, frame.minute + i, study.settings.profile
        )
        boxes = step.endpoints
        steps.append(step)
    tail = trial_return(
        study.domain,
        boxes,
        frame.minute + len(prefix),
        study.terminal,
        study.settings.profile,
        terminal_verifier=terminal_verifier,
    )
    return tail.model_copy(
        update={
            "start_minute": frame.minute,
            "initial": initial,
            "commands": prefix + tail.commands,
            "steps": tuple(steps) + tail.steps,
        }
    )


class TerminalCostSteps:
    """Cost-only enclosures for stationary holds, owned by one controller.

    A zero-storage-power hold is checked over the full physical energy band.
    Reuse requires the actual box to be contained in that checked stationary
    box. The broad energy enclosure is never used for state propagation.
    Moving powers retain the ordinary physical check.
    """

    def __init__(self, study: StudyInput) -> None:
        self.domain, self.commands = study.domain, study.terminal
        self.networks = NetworkCertificateCache(study.domain)
        self.holds: OrderedDict[int, PhysicalStep] = OrderedDict()

    def get(
        self, study: StudyInput, boxes: tuple[TubeBox, ...], minute: int
    ) -> PhysicalStep:
        if study.domain is not self.domain or study.terminal != self.commands:
            raise ValueError(
                "terminal cost cache belongs to a different frozen domain/command"
            )
        stationary = len(boxes) == len(self.domain.regions) and all(
            all(
                value.low == value.high == target
                for value, target in zip(
                    (*box.p_mw, *box.q_mvar),
                    (*command.p_mw, *command.q_mvar),
                    strict=True,
                )
            )
            and all(
                command.p_mw[i] == 0
                for i, resource in enumerate(region.devices.resources)
                if resource.kind == "storage"
            )
            for region, box, command in zip(
                self.domain.regions, boxes, self.commands, strict=True
            )
        )
        if stationary:
            for region, box in zip(self.domain.regions, boxes, strict=True):
                if (
                    box.energy_mwh.low < region.devices.energy_mwh.low
                    or box.energy_mwh.high > region.devices.energy_mwh.high
                ):
                    raise ValueError("terminal cost energy box outside physical bounds")
            cached = self.holds.get(minute)
            if cached is not None:
                self.holds.move_to_end(minute)
                return cached
            enclosure = tuple(
                box.model_copy(update={"energy_mwh": region.devices.energy_mwh})
                for region, box in zip(self.domain.regions, boxes, strict=True)
            )
            checked = certify_cluster_physical_step(
                study.domain,
                enclosure,
                study.terminal,
                minute,
                network_verifier=self.networks,
            )
            # Do not infer invariance for a changed device/energy model.
            if checked.endpoints == enclosure and checked.paths == enclosure:
                self.holds[minute] = checked
                if len(self.holds) > 512:
                    self.holds.popitem(last=False)
                return checked
        return certify_cluster_physical_step(
            study.domain,
            boxes,
            study.terminal,
            minute,
            network_verifier=self.networks,
        )


def objective_bound(
    study: StudyInput,
    path: ClusterContinuation,
    *,
    terminal_steps: TerminalCostSteps | None = None,
) -> float:
    """Common robust upper surrogate over a fixed horizon, not actual bill.

    Price forecast is declared exogenous information. Curtailment/throughput
    bounds use physical path boxes; realized costs are independently integrated.
    """
    total = 0.0
    for offset in range(study.settings.horizon_minutes):
        minute = path.start_minute + offset
        prices = study.forecast_prices_cny_per_mwh or study.prices_cny_per_mwh
        price = prices[min(minute, len(prices) - 1)]
        if offset < len(path.steps):
            step = path.steps[offset]
        else:
            physical = (
                terminal_steps.get(study, path.terminal, minute)
                if terminal_steps is not None
                else certify_cluster_physical_step(
                    study.domain, path.terminal, study.terminal, minute
                )
            )
            step = physical
        total += price * (step.pcc_p_mw.high if price >= 0 else step.pcc_p_mw.low) / 60
        for r, box in zip(study.domain.regions, step.paths, strict=True):
            for i, resource in enumerate(r.devices.resources):
                if resource.kind == "storage":
                    total += (
                        max(abs(box.p_mw[i].low), abs(box.p_mw[i].high))
                        * study.settings.throughput_cny_per_mwh
                        / 60
                    )
                elif resource.kind in ("wind", "pv"):
                    total += (
                        max(0.0, resource.p.high - box.p_mw[i].low)
                        * study.settings.curtailment_cny_per_mwh
                        / 60
                    )
    return total


COMMAND_MATCH_TOLERANCE = 1e-12


def command_distance(left: Commands, right: Commands) -> float:
    return sum(
        abs(a - b)
        for u, v in zip(left, right, strict=True)
        for a, b in zip((*u.p_mw, *u.q_mvar), (*v.p_mw, *v.q_mvar), strict=True)
    )


def commands_match(left: Commands, right: Commands) -> bool:
    """The P candidate gate's existing total P/Q command tolerance."""
    return command_distance(left, right) <= COMMAND_MATCH_TOLERANCE


def common_library(
    study: StudyInput,
    frame: Frame,
    method: Method,
    budget: Budget,
    *,
    proposal: Commands | None = None,
    require_first: Commands | None = None,
    path_builder: PathBuilder | None = None,
    terminal_verifier: TerminalCertificateCache | None = None,
    terminal_steps: TerminalCostSteps | None = None,
) -> tuple[PlanOption, ...]:
    def matches(command: Commands) -> bool:
        return require_first is None or commands_match(command, require_first)

    options: list[PlanOption] = []
    # A controller may retain its own fixed-domain computational cache. Decisions,
    # feasible paths and task proofs are never shared across methods or frames.
    terminal_verifier = terminal_verifier or TerminalCertificateCache()
    terminal_steps = terminal_steps or TerminalCostSteps(study)
    extra = ((proposal,),) if proposal is not None else ()
    prefixes = tuple(dict.fromkeys((*study.prefixes, *extra)))
    for prefix in prefixes:
        budget.check()
        # P can never adopt a path whose first command differs from its proposal.
        # Skip only this already-known rejection; do not alter the common family
        # or use it to prune B1/B2/B3. Empty prefixes need their constructed tail.
        if prefix and not matches(prefix[0]):
            continue
        try:
            path = (
                path_builder(study, frame, prefix)
                if path_builder is not None
                else build_path(
                    study, frame, prefix, terminal_verifier=terminal_verifier
                )
            )
            if not matches(command_at(study, path, frame.minute)):
                continue
            cost = objective_bound(study, path, terminal_steps=terminal_steps)
            proofs = task_proofs(
                study,
                path,
                frame.tasks,
                method,
                budget,
                terminal_verifier=terminal_verifier,
            )
        except ValueError:
            # A failed sufficient search is not an infeasibility result.
            continue
        budget.check()
        options.append(
            PlanOption(
                plan_id=sha256(path.model_dump_json().encode()).hexdigest(),
                path=path,
                objective_upper_cny=cost,
                basic=proofs if method == "B1-common" else (),
                full=proofs if method in ("P-common", "B3-common") else (),
            )
        )
    return tuple(options)


def retained_valid(
    study: StudyInput,
    frame: Frame,
    path: ClusterContinuation,
    method: Method,
    budget: Budget,
) -> bool:
    expected = cluster_continuation_box_at(path, frame.minute)
    if not all(
        tube_contains(b, s) for b, s in zip(expected, frame.states, strict=True)
    ):
        return False
    return all(
        p.verdict == "passed"
        for p in task_proofs(study, path, frame.tasks, method, budget)
    )


def command_at(study: StudyInput, path: ClusterContinuation, minute: int) -> Commands:
    offset = minute - path.start_minute
    if offset < 0:
        raise ValueError("cannot execute a future path")
    return path.commands[offset] if offset < len(path.commands) else study.terminal

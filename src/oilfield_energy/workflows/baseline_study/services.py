# pyright: strict
"""Causal E5 lifecycle; future request samples stay with the experiment."""

from hashlib import sha256
from time import perf_counter

from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.resources.contracts import TubeBox, TubeCommand
from oilfield_energy.workflows.cluster_execution.api import (
    TerminalCertificateCache,
    certify_cluster_state_reserve,
    certify_full_reserve_box,
    cluster_nodal_demands,
    cluster_terminal_contains,
    observe_reserve_delivery,
    reserve_activation_command,
)
from oilfield_energy.workflows.cluster_execution.contracts import (
    ReserveActivationCommand,
    ReserveDeliveryObservation,
)

from .checks import ablated_reserve, trial_return, trial_step
from .contracts import (
    Commands,
    Decision,
    Frame,
    Method,
    ServiceRecord,
    ServiceReturnCheck,
    ServiceTick,
    StepResult,
    StudyInput,
)
from .contracts_paths import TrialPath
from .controller import LibraryController


def service_admission(study: StudyInput, frame: Frame, method: Method) -> ServiceRecord:
    boxes = tuple(point_box(s) for s in frame.states)
    if not cluster_terminal_contains(study.domain, boxes, study.terminal):
        raise ValueError("service admission requires terminal standby")
    cert = certify_cluster_state_reserve(study.domain, boxes, frame.minute)
    if cert is None or cert.status != "certified":
        raise ValueError("response/support admission unproven")
    assert study.domain.reserve_policy is not None and study.domain.delivery_policy is not None
    end = (
        frame.minute
        + study.domain.reserve_policy.support_minutes
        + study.domain.delivery_policy.response_minutes
    )
    path = None
    if method in ("P-common", "B3-common"):
        if study.settings.profile in ("full", "A1"):
            full = certify_full_reserve_box(study.domain, boxes, frame.minute, study.terminal)
            path = TrialPath.model_validate(full.successor.model_dump())
        else:
            path = ablated_reserve(
                study.domain,
                boxes,
                frame.minute,
                study.terminal,
                study.settings.profile,
            ).successor
    elif method == "B2-common":
        end_boxes: list[TubeBox] = []
        for r, b, c in zip(study.domain.regions, boxes, cert.regions, strict=True):
            i = next(i for i, x in enumerate(r.devices.resources) if x.kind == "storage")
            p = list(b.p_mw)
            p[i] = c.storage_power_mw
            end_boxes.append(b.model_copy(update={"p_mw": tuple(p), "energy_mwh": c.energy_mwh}))
        path = trial_return(
            study.domain, tuple(end_boxes), end, study.terminal, study.settings.profile
        )
    return ServiceRecord(
        call_id="pending",
        start_minute=frame.minute,
        end_minute=end,
        accepted=True,
        certificate=cert,
        return_path=path,
    )


def service_command(
    study: StudyInput, frame: Frame, record: ServiceRecord, request: tuple[float, ...]
) -> tuple[Commands, ServiceTick]:
    assert record.certificate is not None
    commands: list[TubeCommand] = []
    activation: list[ReserveActivationCommand] = []
    previous = record.ticks[-1].activation if record.ticks else ()
    for i, (r, s, observed, c, requested) in enumerate(
        zip(
            study.domain.regions,
            frame.states,
            frame.observed,
            record.certificate.regions,
            request,
            strict=True,
        )
    ):
        p, q = cluster_nodal_demands(r, point_box(s), observed, exclude_storage=True)
        j = next(j for j, x in enumerate(r.devices.resources) if x.kind == "storage")
        last = previous[i] if previous else None
        a = reserve_activation_command(
            c,
            demand_p_mw=tuple(x.low for x in p),
            demand_q_mvar=tuple(x.low for x in q),
            baseline_power_mw=0,
            previous_power_mw=s.p_mw[j],
            requested_pcc_up_mw=requested,
            previous_request_mw=last.requested_pcc_up_mw if last else 0,
            elapsed_minutes=frame.minute - record.start_minute,
            previous_command=last,
        )
        active = list(s.p_mw)
        active[j] = a.command_storage_mw
        commands.append(TubeCommand(p_mw=tuple(active), q_mvar=s.q_mvar))
        activation.append(a)
    trial_step(
        study.domain,
        tuple(point_box(s) for s in frame.states),
        tuple(commands),
        frame.minute,
        study.settings.profile,
    )
    return tuple(commands), ServiceTick(
        minute=frame.minute,
        activation=tuple(activation),
        delivery=(),
        physical="unknown",
    )


def observed_service_tick(
    study: StudyInput, frame: Frame, row: StepResult, tick: ServiceTick
) -> ServiceTick:
    delivery: list[ReserveDeliveryObservation] = []
    assert study.domain.delivery_policy is not None
    for r, s, observed, a in zip(
        study.domain.regions, row.after, frame.observed, tick.activation, strict=True
    ):
        p, q = cluster_nodal_demands(r, point_box(s), observed, exclude_storage=True)
        j = next(j for j, x in enumerate(r.devices.resources) if x.kind == "storage")
        delivery.append(
            observe_reserve_delivery(
                r.network,
                p,
                q,
                r.network.buses.index(r.devices.resources[j].bus),
                s.p_mw[j],
                a.requested_pcc_up_mw,
                study.domain.delivery_policy.pcc_tolerance_mw,
            )
        )
    return tick.model_copy(update={"delivery": tuple(delivery), "physical": row.physical_verdict})


class ServiceSession:
    def __init__(self, study: StudyInput, method: Method) -> None:
        self.study = study
        self.method: Method = method
        self.records: list[ServiceRecord] = []
        self.locked: int | None = None
        self.pending: ServiceTick | None = None
        self.return_verifier = TerminalCertificateCache()

    def update_return(self, frame: Frame) -> None:
        if self.locked is None:
            return
        rec = self.records[self.locked]
        if frame.minute < rec.end_minute:
            return
        start = perf_counter()
        passed, reason = False, ""
        try:
            certify_full_reserve_box(
                self.study.domain,
                tuple(point_box(s) for s in frame.states),
                frame.minute,
                self.study.terminal,
                terminal_verifier=self.return_verifier,
            )
            if perf_counter() - start > self.study.settings.evaluation_budget_seconds:
                raise ValueError("external service evaluation budget exhausted")
            passed = True
            if rec.first_full_minute is None:
                rec = rec.model_copy(update={"first_full_minute": frame.minute})
            if cluster_terminal_contains(
                self.study.domain,
                tuple(point_box(s) for s in frame.states),
                self.study.terminal,
            ):
                rec = rec.model_copy(update={"returned_minute": frame.minute})
        except ValueError as exc:
            reason = str(exc)
        # The full check above is external measurement, never a hidden A2 gate.
        # Every profile retains the same already-proved, static terminal set.
        in_terminal = cluster_terminal_contains(
            self.study.domain,
            tuple(point_box(s) for s in frame.states),
            self.study.terminal,
        )
        check = ServiceReturnCheck(
            minute=frame.minute,
            full_verdict="passed" if passed else "unknown",
            in_terminal=in_terminal,
            elapsed_seconds=perf_counter() - start,
            reason=reason,
        )
        rec = rec.model_copy(update={"return_checks": (*rec.return_checks, check)})
        if in_terminal:
            rec = rec.model_copy(update={"released_minute": frame.minute})
            self.records[self.locked] = rec
            self.locked = None
        else:
            self.records[self.locked] = rec

    def decide(self, frame: Frame, controller: LibraryController) -> Decision | None:
        self.update_return(frame)
        start = perf_counter()
        for offer in self.study.service_requests:
            if offer.start_minute != frame.minute:
                continue
            record = ServiceRecord(
                call_id=offer.call_id,
                start_minute=frame.minute,
                end_minute=frame.minute + len(offer.requests_mw),
                accepted=False,
            )
            if self.locked is not None:
                record = record.model_copy(
                    update={"reason": "service active or common return not yet completed"}
                )
            else:
                try:
                    record = service_admission(self.study, frame, self.method)
                    if perf_counter() - start > self.study.settings.decision_budget_seconds:
                        raise ValueError("service admission exceeded decision budget")
                    record = record.model_copy(update={"call_id": offer.call_id})
                    self.locked = len(self.records)
                except ValueError as exc:
                    record = record.model_copy(
                        update={
                            "accepted": False,
                            "call_id": offer.call_id,
                            "reason": str(exc),
                        }
                    )
            self.records.append(record)
        if self.locked is None:
            return None
        rec = self.records[self.locked]
        if frame.minute >= rec.end_minute:
            # B1 constructs its own return after execution, never borrows P's.
            return controller.decide(frame, planning_available=controller.retained is None)
        offer = next(c for c in self.study.service_requests if c.call_id == rec.call_id)
        try:
            command, self.pending = service_command(
                self.study,
                frame,
                rec,
                offer.requests_mw[frame.minute - rec.start_minute],
            )
            return Decision(
                method=self.method,
                minute=frame.minute,
                command=command,
                source="reserve",
                elapsed_seconds=perf_counter() - start,
                library_id=sha256(rec.model_dump_json().encode()).hexdigest(),
                options_built=0,
            )
        except ValueError as exc:
            self.pending = None
            self.records[self.locked] = rec.model_copy(
                update={"reason": "accepted service execution failed: " + str(exc)}
            )
            return Decision(
                method=self.method,
                minute=frame.minute,
                command=None,
                source="emergency",
                elapsed_seconds=perf_counter() - start,
                library_id="service-failure",
                options_built=0,
                reason=str(exc),
            )

    def observe(self, frame: Frame, row: StepResult, controller: LibraryController) -> None:
        if self.locked is None:
            return
        rec = self.records[self.locked]
        if self.pending is not None:
            tick = observed_service_tick(self.study, frame, row, self.pending)
            rec = rec.model_copy(update={"ticks": (*rec.ticks, tick)})
            self.pending = None
        if frame.minute + 1 == rec.end_minute:
            complete = len(rec.ticks) == rec.end_minute - rec.start_minute and all(
                t.physical == "passed" and all(d.certified for d in t.delivery) for t in rec.ticks
            )
            rec = rec.model_copy(update={"complete_delivery": complete})
            controller.retained, controller.proven_tasks, controller.proofs = (
                rec.return_path,
                (),
                (),
            )
        self.records[self.locked] = rec

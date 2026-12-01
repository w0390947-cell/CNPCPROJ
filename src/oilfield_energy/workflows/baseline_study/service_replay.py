# pyright: strict
"""Verify recorded service commands, actual delivery and return without optimization."""

from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.workflows.cluster_execution.api import (
    TerminalCertificateCache,
    certify_full_reserve_box,
    cluster_terminal_contains,
)

from .contracts import Frame, StudyInput, StudyResult
from .services import observed_service_tick, service_admission, service_command


def verify_services(
    study: StudyInput,
    result: StudyResult,
    *,
    terminal_verifier: TerminalCertificateCache | None = None,
) -> None:
    terminal_verifier = terminal_verifier or TerminalCertificateCache()
    offers = sorted(study.service_requests, key=lambda c: c.start_minute)
    if [c.call_id for c in offers] != [r.call_id for r in result.service_records]:
        raise ValueError("service offer denominator changed")
    reserve_minutes: set[int] = set()
    locked_until = 0
    for offer, record in zip(offers, result.service_records, strict=True):
        if (
            record.start_minute != offer.start_minute
            or record.end_minute != offer.start_minute + len(offer.requests_mw)
        ):
            raise ValueError("service clock differs")
        if not record.accepted:
            if (
                record.ticks
                or record.complete_delivery
                or record.returned_minute is not None
                or record.released_minute is not None
                or record.return_checks
            ):
                raise ValueError("rejected offer contains delivered service")
            continue
        if record.start_minute < locked_until:
            raise ValueError("service admitted before previous common return")
        locked_until = (
            record.released_minute if record.released_minute is not None else len(result.steps) + 1
        )
        row = result.steps[record.start_minute]
        frame = Frame(
            minute=row.minute,
            states=row.before,
            tasks=(),
            observed=study.observations[row.minute],
        )
        expected = service_admission(study, frame, result.method)
        if record.certificate != expected.certificate or record.return_path != expected.return_path:
            raise ValueError("service admission evidence differs")
        history = record.model_copy(update={"ticks": ()})
        if [t.minute for t in record.ticks] != sorted({t.minute for t in record.ticks}):
            raise ValueError("service tick order differs")
        for tick in record.ticks:
            if (
                tick.minute in reserve_minutes
                or not record.start_minute <= tick.minute < record.end_minute
            ):
                raise ValueError("overlapping or out-of-window service tick")
            reserve_minutes.add(tick.minute)
            row = result.steps[tick.minute]
            frame = Frame(
                minute=row.minute,
                states=row.before,
                tasks=(),
                observed=study.observations[row.minute],
            )
            command, basic = service_command(
                study,
                frame,
                history,
                offer.requests_mw[tick.minute - record.start_minute],
            )
            if (
                row.decision.source != "reserve"
                or row.decision.command != command
                or observed_service_tick(study, frame, row, basic) != tick
            ):
                raise ValueError("actual service command/delivery differs")
            history = history.model_copy(update={"ticks": (*history.ticks, tick)})
        complete = len(record.ticks) == len(offer.requests_mw) and all(
            t.physical == "passed" and all(d.certified for d in t.delivery) for t in record.ticks
        )
        if complete != record.complete_delivery:
            raise ValueError("complete service count differs")
        last = record.released_minute if record.released_minute is not None else len(result.steps)
        if [c.minute for c in record.return_checks] != list(range(record.end_minute, last + 1)):
            raise ValueError("service return observation history missing")
        positives = [c.minute for c in record.return_checks if c.full_verdict == "passed"]
        terminals = [c.minute for c in record.return_checks if c.in_terminal]
        returned = [
            c.minute for c in record.return_checks if c.full_verdict == "passed" and c.in_terminal
        ]
        if (
            record.first_full_minute != next(iter(positives), None)
            or record.returned_minute != next(iter(returned), None)
            or record.released_minute != next(iter(terminals), None)
        ):
            raise ValueError("first full/return/release time differs from observed history")
        for check in record.return_checks:
            states = (
                result.steps[check.minute].before
                if check.minute < len(result.steps)
                else result.steps[-1].after
            )
            boxes = tuple(point_box(s) for s in states)
            if cluster_terminal_contains(study.domain, boxes, study.terminal) != check.in_terminal:
                raise ValueError("service return membership differs")
            if check.full_verdict == "passed":
                certify_full_reserve_box(
                    study.domain,
                    boxes,
                    check.minute,
                    study.terminal,
                    terminal_verifier=terminal_verifier,
                )
        if record.released_minute is not None:
            minute = record.released_minute
            if not record.end_minute <= minute <= len(result.steps):
                raise ValueError("service release clock differs")
            states = (
                result.steps[minute].before
                if minute < len(result.steps)
                else result.steps[-1].after
            )
            if not cluster_terminal_contains(
                study.domain, tuple(point_box(s) for s in states), study.terminal
            ):
                raise ValueError("service released outside common terminal")
        for minute in (record.first_full_minute, record.returned_minute):
            if minute is None:
                continue
            if not record.end_minute <= minute <= len(result.steps):
                raise ValueError("return precedes service end or lies outside run")
            states = (
                result.steps[minute].before
                if minute < len(result.steps)
                else result.steps[-1].after
            )
            certify_full_reserve_box(
                study.domain,
                tuple(point_box(s) for s in states),
                minute,
                study.terminal,
                terminal_verifier=terminal_verifier,
            )
            if minute == record.returned_minute and not cluster_terminal_contains(
                study.domain, tuple(point_box(s) for s in states), study.terminal
            ):
                raise ValueError("common return not reached")
    if reserve_minutes != {row.minute for row in result.steps if row.decision.source == "reserve"}:
        raise ValueError("reserve execution lacks its accepted offer")

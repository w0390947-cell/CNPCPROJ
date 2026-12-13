# pyright: strict
"""Read-only E5 paper assessment on the declared one-minute response product."""

from fractions import Fraction as F
from hashlib import sha256

from oilfield_energy.kernel.enclosures import lower, upper

from .contracts import ServiceRecord, ServiceTick, StudyInput, StudyResult
from .contracts_experiment import ServiceRequest
from .contracts_service_metrics import (
    SERVICE_THRESHOLDS,
    DeliveryVerdict,
    ErrorRange,
    ServiceAssessment,
    ServiceEndpointError,
    ServiceEventAssessment,
    ServiceEventThreshold,
    ServiceThresholdSummary,
)
from .service_error_math import (
    combine,
    error_verdict,
    relative_absolute,
    summarize_errors,
)


def _endpoints(
    offer: ServiceRequest, record: ServiceRecord | None, amplitudes: tuple[float, ...]
) -> tuple[ServiceEndpointError, ...]:
    n = len(amplitudes)
    ticks: dict[int, ServiceTick] = {}
    if record is not None:
        if (
            record.start_minute != offer.start_minute
            or record.end_minute != offer.start_minute + len(offer.requests_mw)
        ):
            raise ValueError("paper service clock differs from external request")
        if not record.accepted and (
            record.ticks
            or record.complete_delivery
            or record.returned_minute is not None
        ):
            raise ValueError("rejected offer contains delivery/return evidence")
        for tick in record.ticks:
            if (
                tick.minute in ticks
                or not record.start_minute <= tick.minute < record.end_minute
            ):
                raise ValueError("duplicate or out-of-window service observation")
            if len(tick.delivery) not in (0, n):
                raise ValueError("service delivery region axes differ")
            ticks[tick.minute] = tick
    points: list[ServiceEndpointError] = []
    for k, requests in enumerate(offer.requests_mw):
        minute = offer.start_minute + k
        tick = ticks.get(minute)
        errors: list[ErrorRange | None] = []
        for i, request in enumerate(requests):
            observation = tick.delivery[i] if tick and tick.delivery else None
            if observation and observation.requested_pcc_up_mw != request:
                raise ValueError(
                    "recorded delivery request differs from external request"
                )
            value = observation.delivered_up_mw if observation else None
            errors.append(
                ErrorRange(
                    low=lower(F(value.low) - F(request)),
                    high=upper(F(value.high) - F(request)),
                )
                if value
                else None
            )
        complete = all(e is not None for e in errors)
        cluster = (
            ErrorRange(
                low=lower(sum((F(e.low) for e in errors if e is not None), F(0))),
                high=upper(sum((F(e.high) for e in errors if e is not None), F(0))),
            )
            if complete
            else None
        )
        points.append(
            ServiceEndpointError(
                request_minute=minute,
                response_minute=minute + 1,
                requested_mw=requests,
                regional_error_mw=tuple(errors),
                cluster_error_mw=cluster,
                regional_absolute_relative=tuple(
                    relative_absolute(e, r)
                    for e, r in zip(errors, amplitudes, strict=True)
                ),
                cluster_absolute_relative=relative_absolute(
                    cluster, sum((F(r) for r in amplitudes), F(0))
                ),
            )
        )
    return tuple(points)


def _event(
    study: StudyInput,
    result: StudyResult,
    offer: ServiceRequest,
    record: ServiceRecord | None,
) -> ServiceEventAssessment:
    amplitudes = tuple(r.required_reserve_mw for r in study.domain.regions)
    total_amplitude = sum((F(r) for r in amplitudes), F(0))
    points = _endpoints(offer, record, amplitudes)
    end = offer.start_minute + len(offer.requests_mw)
    rows = result.steps[offer.start_minute : end]
    admission = (
        "unknown" if record is None else "accepted" if record.accepted else "rejected"
    )
    withdrawn = admission == "accepted" and any(r.service_withdrawn for r in rows)
    violation = any(r.violations for r in rows)
    physical = combine(tuple(r.physical_verdict for r in rows))
    if violation:
        physical = "failed"
    returned = record.returned_minute if record else None
    if returned is not None and not end <= returned <= len(result.steps):
        raise ValueError("service return time lies outside observed post-call window")
    regional = tuple(
        tuple(p.regional_error_mw[i] for p in points) for i in range(len(amplitudes))
    )
    cluster = tuple(p.cluster_error_mw for p in points)
    thresholds: list[ServiceEventThreshold] = []
    for threshold in SERVICE_THRESHOLDS:
        regions: tuple[DeliveryVerdict, ...] = tuple(
            error_verdict(errors, amplitude, threshold)
            for errors, amplitude in zip(regional, amplitudes, strict=True)
        )
        total = error_verdict(cluster, total_amplitude, threshold)
        tracking = combine((*regions, total))
        if admission == "rejected":
            tracking = "not_applicable"
            regions = tuple("not_applicable" for _ in amplitudes)
            total = "not_applicable"
        elif admission == "unknown":
            tracking = "unknown"
        elif withdrawn:
            tracking = "failed"
        safe = (
            combine((tracking, physical))
            if tracking != "not_applicable"
            else "not_applicable"
        )
        cycle = (
            combine((safe, "passed" if returned is not None else "unknown"))
            if safe != "not_applicable"
            else "not_applicable"
        )
        thresholds.append(
            ServiceEventThreshold(
                threshold=threshold,
                regions=regions,
                cluster=total,
                tracking=tracking,
                safe_delivery=safe,
                delivery_and_return=cycle,
            )
        )
    return ServiceEventAssessment(
        call_id=offer.call_id,
        start_minute=offer.start_minute,
        end_minute=end,
        admission=admission,
        strict_complete_delivery=record.complete_delivery if record else None,
        physical_certification=physical,
        observed_physical_violation=violation,
        withdrawn=withdrawn,
        returned_minute=returned,
        return_status="returned"
        if returned is not None
        else "not_applicable"
        if admission == "rejected"
        else "not_observed",
        observation_end_minute=len(result.steps),
        return_window_complete=len(result.steps) >= end + 90,
        regional_errors=tuple(
            summarize_errors(errors, amplitude)
            for errors, amplitude in zip(regional, amplitudes, strict=True)
        ),
        cluster_errors=summarize_errors(cluster, total_amplitude),
        endpoints=points,
        thresholds=tuple(thresholds),
    )


def service_threshold_summary(
    events: tuple[ServiceEventAssessment, ...], index: int
) -> ServiceThresholdSummary:
    accepted = tuple(e for e in events if e.admission == "accepted")
    states = tuple(e.thresholds[index] for e in accepted)
    passed = sum(s.tracking == "passed" for s in states)
    safe = sum(s.safe_delivery == "passed" for s in states)

    def rate(numerator: int, denominator: int) -> float | None:
        return numerator / denominator if denominator else None

    return ServiceThresholdSummary(
        threshold=SERVICE_THRESHOLDS[index],
        external_offers=len(events),
        accepted=len(accepted),
        rejected=sum(e.admission == "rejected" for e in events),
        admission_unknown=sum(e.admission == "unknown" for e in events),
        tracking_passed=passed,
        tracking_failed=sum(s.tracking == "failed" for s in states),
        tracking_unknown=sum(s.tracking == "unknown" for s in states),
        tracking_not_applicable=sum(s.tracking == "not_applicable" for s in states),
        safe_delivery_passed=safe,
        safe_delivery_failed=sum(s.safe_delivery == "failed" for s in states),
        safe_delivery_unknown=sum(s.safe_delivery == "unknown" for s in states),
        delivery_and_return_passed=sum(
            s.delivery_and_return == "passed" for s in states
        ),
        acceptance_rate=rate(len(accepted), len(events)),
        accepted_tracking_success_rate=rate(passed, len(accepted)),
        external_tracking_success_rate=rate(passed, len(events)),
        accepted_safe_delivery_success_rate=rate(safe, len(accepted)),
        external_safe_delivery_success_rate=rate(safe, len(events)),
    )


def evaluate_service_delivery(
    study: StudyInput, result: StudyResult
) -> ServiceAssessment:
    """Assess saved endpoint intervals; caller replays original evidence separately.

    Missing service records/ticks remain unknown. Contradictory identities,
    duplicate samples and changed requests are invalid artifacts, not failures.
    No control tolerance, certificate or historical delivery flag is modified.
    """
    identity = sha256(study.model_dump_json().encode()).hexdigest()
    if (
        result.input_sha256 != identity
        or result.run_id != study.run_id
        or result.seed != study.seed
        or tuple(r.minute for r in result.steps)
        != tuple(range(len(study.observations)))
    ):
        raise ValueError("service assessment requires matching complete input/result")
    records = {r.call_id: r for r in result.service_records}
    if len(records) != len(result.service_records) or set(records) - {
        o.call_id for o in study.service_requests
    }:
        raise ValueError("duplicate or unrequested service record")
    events = tuple(
        _event(study, result, offer, records.get(offer.call_id))
        for offer in study.service_requests
    )
    return ServiceAssessment(
        input_sha256=identity,
        result_sha256=sha256(result.model_dump_json().encode()).hexdigest(),
        regions=tuple(r.region for r in study.domain.regions),
        events=events,
        thresholds=tuple(
            service_threshold_summary(events, i) for i in range(len(SERVICE_THRESHOLDS))
        ),
    )

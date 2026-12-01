# pyright: strict
"""Service sensitivity summaries resampled by complete paired run, not events."""

from .contracts_service_metrics import (
    ServiceAssessment,
    PairedServiceThreshold,
    SERVICE_THRESHOLDS,
)
from .service_metrics import service_threshold_summary
from .statistics import paired_mean_interval


def paired_service_thresholds(
    pairs: tuple[tuple[ServiceAssessment, ServiceAssessment], ...],
    *,
    seed: int,
    draws: int,
) -> tuple[PairedServiceThreshold, ...]:
    rows: list[PairedServiceThreshold] = []
    if not pairs or any(not x.events or not y.events for x, y in pairs):
        raise ValueError(
            "service pairing requires nonempty external offers in every run"
        )
    for index, threshold in enumerate(SERVICE_THRESHOLDS):
        tracking = paired_mean_interval(
            tuple(
                x.thresholds[index].tracking_passed / len(x.events) for x, _ in pairs
            ),
            tuple(
                y.thresholds[index].tracking_passed / len(y.events) for _, y in pairs
            ),
            seed=seed,
            draws=draws,
        )
        safe = paired_mean_interval(
            tuple(
                x.thresholds[index].safe_delivery_passed / len(x.events)
                for x, _ in pairs
            ),
            tuple(
                y.thresholds[index].safe_delivery_passed / len(y.events)
                for _, y in pairs
            ),
            seed=seed,
            draws=draws,
        )
        rows.append(
            PairedServiceThreshold(
                threshold=threshold,
                left=service_threshold_summary(
                    tuple(e for x, _ in pairs for e in x.events), index
                ),
                right=service_threshold_summary(
                    tuple(e for _, y in pairs for e in y.events), index
                ),
                independent_runs=len(pairs),
                tracking_rate_difference_mean=tracking[0],
                tracking_rate_difference_ci95=tracking[1:],
                safe_delivery_rate_difference_mean=safe[0],
                safe_delivery_rate_difference_ci95=safe[1:],
            )
        )
    return tuple(rows)

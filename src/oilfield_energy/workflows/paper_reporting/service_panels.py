# pyright: strict
"""Display recorded E5 relative bounds and denominators without re-evaluation."""

from oilfield_energy.workflows.baseline_study.contracts import ServiceAssessment
from oilfield_energy.modules.reporting.contracts import PlotPanel, PlotLine


def service_panels(report: ServiceAssessment, label: str) -> tuple[PlotPanel, ...]:
    panels: list[PlotPanel] = []
    for event in report.events:
        panels.append(
            PlotPanel(
                title=f"{label}: {event.call_id} ({event.admission})",
                x_label="Absolute minute",
                y_label="Call (row 0), return (row 1)",
                lines=(
                    PlotLine(
                        label="external call window",
                        x=(float(event.start_minute), float(event.end_minute)),
                        y=(0.0, 0.0),
                    ),
                    PlotLine(
                        label=f"return: {event.return_status}",
                        x=(
                            float(
                                event.returned_minute
                                if event.returned_minute is not None
                                else event.observation_end_minute
                            ),
                        ),
                        y=(1.0 if event.returned_minute is not None else None,),
                    ),
                ),
            )
        )
    for index, region in enumerate((*report.regions, "cluster")):
        lines: list[PlotLine] = []
        requests: list[PlotLine] = []
        signed: list[PlotLine] = []
        for event in report.events:
            requested = tuple(
                p.requested_mw[index]
                if index < len(report.regions)
                else sum(p.requested_mw)
                for p in event.endpoints
            )
            errors = tuple(
                p.regional_error_mw[index]
                if index < len(report.regions)
                else p.cluster_error_mw
                for p in event.endpoints
            )
            axis = tuple(float(p.response_minute) for p in event.endpoints)
            requests.append(
                PlotLine(
                    label=f"{event.call_id}: request ({event.admission})",
                    x=axis,
                    y=requested,
                )
            )
            for bound in ("low", "high"):
                requests.append(
                    PlotLine(
                        label=f"{event.call_id}: delivery {bound}",
                        x=axis,
                        y=tuple(
                            r + getattr(e, bound) if e is not None else None
                            for r, e in zip(requested, errors, strict=True)
                        ),
                    )
                )
                signed.append(
                    PlotLine(
                        label=f"{event.call_id}: signed error {bound}",
                        x=axis,
                        y=tuple(
                            getattr(e, bound) if e is not None else None for e in errors
                        ),
                    )
                )
            values = tuple(
                p.regional_absolute_relative[index]
                if index < len(report.regions)
                else p.cluster_absolute_relative
                for p in event.endpoints
            )
            lines.append(
                PlotLine(
                    label=f"{event.call_id}: upper |error|/R ({event.admission})",
                    x=tuple(float(p.response_minute) for p in event.endpoints),
                    y=tuple(100 * e.high if e is not None else None for e in values),
                )
            )
            lines.append(
                PlotLine(
                    label=f"{event.call_id}: lower |error|/R",
                    x=tuple(float(p.response_minute) for p in event.endpoints),
                    y=tuple(100 * e.low if e is not None else None for e in values),
                )
            )
        if not lines:
            continue
        panels.append(
            PlotPanel(
                title=f"{label}: {region} request and delivered interval",
                x_label="Response node k+1 (min)",
                y_label="PCC change (MW)",
                lines=tuple(requests),
            )
        )
        panels.append(
            PlotPanel(
                title=f"{label}: {region} signed error",
                x_label="Response node k+1 (min)",
                y_label="Delivered minus requested (MW)",
                lines=tuple(signed),
            )
        )
        start = min(p.response_minute for e in report.events for p in e.endpoints)
        end = max(p.response_minute for e in report.events for p in e.endpoints)
        for row in report.thresholds:
            lines.append(
                PlotLine(
                    label=f"{row.threshold * 100:g}%"
                    + (" primary" if row.threshold == report.primary_threshold else ""),
                    x=(float(start), float(end)),
                    y=(row.threshold * 100, row.threshold * 100),
                )
            )
        panels.append(
            PlotPanel(
                title=f"{label}: {region} endpoint error bound",
                x_label="Response node (min)",
                y_label="Absolute error / reserve amplitude (%)",
                lines=tuple(lines),
            )
        )
    panels.append(
        PlotPanel(
            title=f"{label}: external-offer success sensitivity",
            x_label="Tracking threshold (%)",
            y_label="External offers (%)",
            lines=(
                PlotLine(
                    label="accepted and tracking passed",
                    x=tuple(r.threshold * 100 for r in report.thresholds),
                    y=tuple(
                        r.external_tracking_success_rate * 100
                        if r.external_tracking_success_rate is not None
                        else None
                        for r in report.thresholds
                    ),
                ),
                PlotLine(
                    label="accepted, tracking and physical certification passed",
                    x=tuple(r.threshold * 100 for r in report.thresholds),
                    y=tuple(
                        r.external_safe_delivery_success_rate * 100
                        if r.external_safe_delivery_success_rate is not None
                        else None
                        for r in report.thresholds
                    ),
                ),
            ),
        )
    )
    return tuple(panels)

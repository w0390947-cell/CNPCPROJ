"""L1 plots preserve separate endpoint, sampled and per-device return evidence."""

from hashlib import sha256

from oilfield_energy.modules.reporting.contracts import (
    PlotLine,
    PlotPanel,
    PlotSource,
    PublicationPlot,
)
from oilfield_energy.workflows.baseline_study.contracts import StudyInput
from oilfield_energy.workflows.literature_service.contracts import L1Comparison


def l1_trace_plot(study: StudyInput, comparison: L1Comparison) -> PublicationPlot:
    if (
        comparison.input_sha256 != sha256(study.model_dump_json().encode()).hexdigest()
        or tuple(r.method for r in comparison.runs)
        != ("DLR-AC-directional-v1", "P-L1-common-target-v1")
        or any(
            r.input_sha256 != comparison.input_sha256
            or r.request != comparison.request
            or len(r.steps) != len(study.observations)
            for r in comparison.runs
        )
    ):
        raise ValueError("L1 plot requires complete distinct methods on the same input")
    x = tuple(float(k + 1) for k in range(len(study.observations)))
    panels = [
        PlotPanel(
            title="Signed PCC request and minute-end delivery",
            x_label="Minute",
            y_label="MW",
            lines=(
                PlotLine(
                    label="Request (recovery: no request)",
                    x=x,
                    y=tuple(row.requested_mw for row in comparison.runs[0].steps),
                ),
            )
            + tuple(
                PlotLine(
                    label=r.method,
                    x=x,
                    y=tuple(row.delivered_mw[-1] for row in r.steps),
                )
                for r in comparison.runs
            ),
        )
    ]
    panels.append(
        PlotPanel(
            title="Within-minute delivery samples (ramps retained)",
            x_label="Minute",
            y_label="MW",
            lines=tuple(
                PlotLine(
                    label=r.method,
                    x=tuple(
                        row.minute + s.second / 60
                        for row in r.steps
                        for s in row.physical.samples
                    ),
                    y=tuple(v for row in r.steps for v in row.delivered_mw),
                )
                for r in comparison.runs
            ),
        )
    )
    for title, field in (
        ("Minute-end absolute tracking error", "endpoint_error_mw"),
        ("Maximum within-minute tracking error", "maximum_sampled_error_mw"),
    ):
        panels.append(
            PlotPanel(
                title=title,
                x_label="Minute",
                y_label="MW",
                lines=tuple(
                    PlotLine(
                        label=r.method,
                        x=x,
                        y=tuple(getattr(row, field) for row in r.steps),
                    )
                    for r in comparison.runs
                ),
            )
        )
    for i, region in enumerate(study.domain.regions):
        panels.append(
            PlotPanel(
                title=region.region
                + " energy error relative to its own initial energy",
                x_label="Minute",
                y_label="MWh",
                lines=tuple(
                    PlotLine(
                        label=r.method,
                        x=(0.0,) + x,
                        y=(0.0,) + tuple(row.energy_error_mwh[i] for row in r.steps),
                    )
                    for r in comparison.runs
                ),
            )
        )
    return PublicationPlot(
        title="L1 same-target "
        + comparison.request.direction
        + " / "
        + comparison.request.network_condition,
        panels=tuple(panels),
        sources=(
            PlotSource(role="input", sha256=comparison.input_sha256),
            PlotSource(
                role="comparison",
                sha256=sha256(comparison.model_dump_json().encode()).hexdigest(),
            ),
        ),
        note="Primary: endpoint tracking + physical validity + per-device initial energy and stopped power at the original deadline. Sampled tracking is separate. P is the disclosed L1 finite-candidate specialization, not production ADMM replay.",
    )

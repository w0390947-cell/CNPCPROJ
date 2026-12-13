# pyright: strict
"""Turn complete recorded traces into source-bound plotting read models."""

from hashlib import sha256

from oilfield_energy.modules.reporting.contracts import (
    PlotLine,
    PlotPanel,
    PlotSource,
    PublicationPlot,
)
from oilfield_energy.workflows.baseline_study.api import (
    comparison_identity,
    evaluate_service_delivery,
    single_storage_states,
)
from oilfield_energy.workflows.baseline_study.contracts import (
    ServiceAssessment,
    StudyInput,
    StudyResult,
)

from .contracts import ComparisonTrace
from .service_panels import service_panels


def study_trace_plot(
    study: StudyInput, results: tuple[StudyResult, ...]
) -> PublicationPlot:
    identity = sha256(study.model_dump_json().encode()).hexdigest()
    if (
        not results
        or len({r.method for r in results}) != len(results)
        or any(
            r.input_sha256 != identity or len(r.steps) != len(study.observations)
            for r in results
        )
    ):
        raise ValueError(
            "trace plot requires complete distinct methods on the identical input"
        )
    return _trace_plot(
        study,
        results,
        tuple(r.method for r in results),
        (
            PlotSource(role="study-input", sha256=identity),
            *(
                PlotSource(
                    role=r.method,
                    sha256=sha256(r.model_dump_json().encode()).hexdigest(),
                )
                for r in results
            ),
        ),
        service_assessments=tuple(evaluate_service_delivery(study, r) for r in results)
        if study.service_requests
        else (),
    )


def comparison_trace_plot(traces: tuple[ComparisonTrace, ...]) -> PublicationPlot:
    """Compare variants on common inputs while preserving each full input hash."""
    if not traces:
        raise ValueError("nonempty comparison traces required")
    identities = tuple(
        comparison_identity(t.study, t.result, t.comparison) for t in traces
    )
    if (
        len({i.variant for i in identities}) != len(identities)
        or len({(i.case_id, i.common_input_sha256) for i in identities}) != 1
        or any(len(t.result.steps) != len(t.study.observations) for t in traces)
    ):
        raise ValueError(
            "trace comparison requires complete distinct variants on common external inputs"
        )
    return _trace_plot(
        traces[0].study,
        tuple(t.result for t in traces),
        tuple(i.variant for i in identities),
        tuple(
            source
            for t, i in zip(traces, identities, strict=True)
            for source in (
                PlotSource(role=i.variant + ":input", sha256=t.comparison.input_sha256),
                PlotSource(role=i.variant + ":comparison", sha256=i.comparison_sha256),
                PlotSource(
                    role=i.variant + ":result",
                    sha256=sha256(t.result.model_dump_json().encode()).hexdigest(),
                ),
            )
        ),
        service_assessments=tuple(
            evaluate_service_delivery(t.study, t.result) for t in traces
        )
        if traces[0].study.service_requests
        else (),
    )


def _trace_plot(
    study: StudyInput,
    results: tuple[StudyResult, ...],
    labels: tuple[str, ...],
    sources: tuple[PlotSource, ...],
    service_assessments: tuple[ServiceAssessment, ...] = (),
) -> PublicationPlot:
    panels: list[PlotPanel] = []

    def storage_line(
        result: StudyResult, label: str, region: int, device: int
    ) -> PlotLine:
        points: list[tuple[float, float | None]] = []
        for row in result.steps:
            samples = {s.second: s for s in row.samples}
            for second in range(0, 61, study.settings.sampling_seconds):
                sample = samples.get(second)
                points.append(
                    (
                        row.minute + second / 60,
                        sample.states[region].p_mw[device] if sample else None,
                    )
                )
        return PlotLine(
            label=label, x=tuple(p[0] for p in points), y=tuple(p[1] for p in points)
        )

    opening = single_storage_states(study.domain)
    for j, (region, initial) in enumerate(zip(study.domain.regions, opening, strict=True)):
        storage = next(
            i for i, r in enumerate(region.devices.resources) if r.kind == "storage"
        )
        panels.append(
            PlotPanel(
                title=f"Actual storage power: {region.region}",
                x_label="Time (min)",
                y_label="Storage power (MW)",
                lines=tuple(
                    storage_line(r, label, j, storage)
                    for r, label in zip(results, labels, strict=True)
                ),
            )
        )
        panels.append(
            PlotPanel(
                title=f"Storage energy: {region.region}",
                x_label="Time (min)",
                y_label="Stored energy (MWh)",
                lines=tuple(
                    PlotLine(
                        label=label,
                        x=tuple(float(k) for k in range(len(r.steps) + 1)),
                        y=(
                            initial.energy_mwh,
                            *(s.after[j].energy_mwh for s in r.steps),
                        ),
                    )
                    for r, label in zip(results, labels, strict=True)
                ),
            )
        )
    powers: list[PlotLine] = []
    costs: list[PlotLine] = []
    times: list[PlotLine] = []
    status: list[str] = []
    for result, label in zip(results, labels, strict=True):
        points = tuple(
            (
                row.minute + sample.second / 60,
                None
                if any(n is None for n in sample.networks)
                else sum(n.pcc_p_mw for n in sample.networks if n is not None),
            )
            for row in result.steps
            for sample in row.samples
        )
        if not points:
            raise ValueError("trace plot requires saved physical observations")
        powers.append(
            PlotLine(
                label=label,
                x=tuple(p[0] for p in points),
                y=tuple(p[1] for p in points),
            )
        )
        bill: list[float | None] = [0.0]
        for row in result.steps:
            last = bill[-1]
            bill.append(
                None
                if last is None or row.purchase_cny is None
                else last + row.purchase_cny + row.curtailment_cny + row.throughput_cny
            )
        costs.append(
            PlotLine(
                label=label,
                x=tuple(float(k) for k in range(len(bill))),
                y=tuple(bill),
            )
        )
        times.append(
            PlotLine(
                label=label,
                x=tuple(float(s.minute) for s in result.steps),
                y=tuple(s.decision.elapsed_seconds for s in result.steps),
            )
        )
        status.append(
            f"{label}: failed={sum(s.physical_verdict == 'failed' for s in result.steps)}, unknown={sum(s.physical_verdict == 'unknown' for s in result.steps)} min"
        )
    panels.extend(
        (
            PlotPanel(
                title="Observed cluster import",
                x_label="Time (min)",
                y_label="PCC import (MW)",
                lines=tuple(powers),
            ),
            PlotPanel(
                title="Cumulative recorded bill",
                x_label="Time (min)",
                y_label="Cost (CNY)",
                lines=tuple(costs),
            ),
            PlotPanel(
                title="Decision computation",
                x_label="Decision minute",
                y_label="Elapsed time (s)",
                lines=tuple(times),
            ),
        )
    )
    for report, label in zip(service_assessments, labels):
        panels.extend(service_panels(report, label))
        sources += (
            PlotSource(
                role=label + ":service-assessment",
                sha256=sha256(report.model_dump_json().encode()).hexdigest(),
            ),
        )
    return PublicationPlot(
        title=f"{study.run_id}: recorded common-family traces",
        panels=tuple(panels),
        sources=sources,
        note="Energy shown at control nodes; missing observations/bills remain gaps. "
        + "; ".join(status)
        + (
            "; E5: endpoint interval bounds; 1% primary; missing data are gaps, upper-bound exceedance alone is not proven failure. Strict certification, relative tracking and return remain separate."
            if service_assessments
            else ""
        ),
    )

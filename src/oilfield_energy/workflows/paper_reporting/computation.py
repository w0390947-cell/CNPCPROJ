# pyright: strict
"""Budget figures from recorded whole-run metrics, including failed runs."""

from hashlib import sha256
from statistics import mean

from oilfield_energy.modules.reporting.contracts import (
    PlotBand,
    PlotLine,
    PlotPanel,
    PlotSource,
    PublicationPlot,
)
from oilfield_energy.workflows.baseline_study.api import (
    binary_rate_interval,
    paired_mean_interval,
)
from oilfield_energy.workflows.paper_realtime.contracts import ComputationMetrics


def computation_plot(rows: tuple[ComputationMetrics, ...]) -> PublicationPlot:
    if not rows:
        raise ValueError("nonempty computation metrics required")
    if len({r.physical.assessment is not None for r in rows}) != 1:
        raise ValueError(
            "regenerate all computation metrics with the same assessment scope"
        )
    identities = {(r.variant, r.physical.seed) for r in rows}
    if len(identities) != len(rows):
        raise ValueError("duplicate variant/seed in computation figure")
    seeds = {r.physical.seed for r in rows}
    for variant in {r.variant for r in rows}:
        if {r.physical.seed for r in rows if r.variant == variant} != seeds:
            raise ValueError("balanced seed coverage required; retain failed runs")
    for seed in seeds:
        if (
            len(
                {
                    (
                        r.common_input_sha256,
                        r.physical.inventory_value_cny_per_stored_mwh,
                    )
                    for r in rows
                    if r.physical.seed == seed
                }
            )
            != 1
        ):
            raise ValueError("plot one external scenario/scale at a time")
    panels: list[PlotPanel] = []
    for mode in sorted({r.settings.execution_mode for r in rows}):
        selected = tuple(r for r in rows if r.settings.execution_mode == mode)
        groups: dict[str, dict[float, list[ComputationMetrics]]] = {}
        for row in selected:
            windows = row.settings.budget_windows
            if len(windows) > 1:
                raise ValueError("plot each single-budget-window experiment separately")
            budget = windows[0].seconds if windows else row.default_budget_seconds
            label = f"{row.physical.method}/{row.settings.launch_mode}"
            if windows:
                label += f"/window {windows[0].start_minute}-{windows[0].end_minute}"
            groups.setdefault(label, {}).setdefault(budget, []).append(row)
        for field, title, unit in (
            ("latency", "Mean observed termination latency", "Seconds"),
            ("timeout", "Measured worker timeout rate", "Fraction"),
            ("cost", "Inventory-adjusted complete bill", "CNY"),
            (
                "success",
                "Assessed task/physical run success"
                if rows[0].physical.assessment
                else "Historical strict composite success",
                "Fraction",
            ),
        ):
            lines: list[PlotLine] = []
            for label, budgets in sorted(groups.items()):
                values: list[float | None] = []
                lower: list[float | None] = []
                upper: list[float | None] = []
                for budget in sorted(budgets):
                    sample = budgets[budget]
                    observed = [
                        r.end_to_end.mean
                        if field == "latency"
                        else r.timeout_rate
                        if field == "timeout"
                        else r.physical.inventory_adjusted_bill_cny
                        if field == "cost"
                        else float(
                            r.physical.assessment.task_physical_success == "passed"
                        )
                        if r.physical.assessment is not None
                        else float(r.physical.service_and_safety_success)
                        for r in sample
                    ]
                    values.append(
                        mean(float(v) for v in observed if v is not None)
                        if all(v is not None for v in observed)
                        else None
                    )
                    complete = tuple(float(v) for v in observed if v is not None)
                    interval = None
                    if len(complete) == len(sample):
                        if field == "success":
                            interval = binary_rate_interval(
                                int(sum(complete)), len(complete)
                            )
                        else:
                            bootstrap = paired_mean_interval(
                                complete,
                                (0.0,) * len(complete),
                                seed=90001,
                                draws=10000,
                            )
                            interval = bootstrap[1], bootstrap[2]
                    lower.append(interval[0] if interval else None)
                    upper.append(interval[1] if interval else None)
                lines.append(
                    PlotBand(
                        label=label,
                        x=tuple(sorted(budgets)),
                        y=tuple(values),
                        low=tuple(lower),
                        high=tuple(upper),
                    )
                )
            panels.append(
                PlotPanel(
                    title=f"{mode}: {title}",
                    x_label="Complete-decision budget (s)",
                    y_label=unit,
                    lines=tuple(lines),
                )
            )
    return PublicationPlot(
        version="recorded-paper-plot-v2",
        title="Recorded E4/E8 computation evidence",
        panels=tuple(panels),
        sources=tuple(
            PlotSource(
                role=f"{r.variant}/seed-{r.physical.seed}",
                sha256=sha256(r.model_dump_json().encode()).hexdigest(),
            )
            for r in rows
        ),
        note="Whole-run means and 95% intervals (success: Wilson; other means: run bootstrap, seed 90001, 10000 draws). End cancellation excluded from latency, counted in submitted jobs; failures retained, missing values remain gaps. Quality pauses object time. Accelerated/late online runs are not timing-valid. Warm labels do not imply cache hits. Success uses independent task/physical assessment when supplied, otherwise the labeled historical strict composite.",
    )

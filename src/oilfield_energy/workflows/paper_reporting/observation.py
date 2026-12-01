# pyright: strict
"""Read models for task clocks and separately evaluated reserve readiness."""

from oilfield_energy.modules.reporting.contracts import PlotLine, PlotPanel
from oilfield_energy.workflows.baseline_study.contracts import PaperAssessment


def observation_panels(report: PaperAssessment, label: str) -> tuple[PlotPanel, ...]:
    panels: list[PlotPanel] = []

    def step_line(name: str, values: tuple[float | None, ...]) -> PlotLine:
        return PlotLine(
            label=name,
            x=tuple(float(k) for i in range(len(values) - 1) for k in (i, i + 1))
            + (float(len(values) - 1),),
            y=tuple(v for value in values[:-1] for v in (value, value)) + (values[-1],),
        )

    def numeric(value: str) -> float | None:
        return 1.0 if value == "passed" else 0.0 if value == "failed" else None

    for i, region in enumerate(report.regions):
        panels.append(
            PlotPanel(
                title=f"{label}: {region} observed readiness",
                x_label="Control node (min)",
                y_label="Criterion passed (1), failed (0); unknown gap",
                lines=(
                    step_line(
                        "energy criterion",
                        tuple(numeric(n.energy[i]) for n in report.nodes),
                    ),
                    step_line(
                        "power criterion",
                        tuple(numeric(n.power[i]) for n in report.nodes),
                    ),
                ),
            )
        )
    panels.append(
        PlotPanel(
            title=f"{label}: full cluster capability and availability",
            x_label="Control node (min)",
            y_label="Passed (1), failed (0); unknown gap",
            lines=(
                step_line(
                    "full reserve certificate",
                    tuple(numeric(n.full) for n in report.nodes),
                ),
                step_line(
                    "can accept a new call (terminal standby)"
                    if report.version == "paper-observation-assessment-v2"
                    else "historical full/unoccupied proxy (v1)",
                    tuple(numeric(n.accepting_new_request) for n in report.nodes),
                ),
                step_line("service occupied", tuple(float(n.occupied) for n in report.nodes)),
            ),
        )
    )
    for task in report.tasks:
        lines: list[PlotLine] = []
        if task.released_minute <= task.observation_end_minute:
            lines.append(
                PlotLine(
                    label="observed window (row 0)",
                    x=(float(task.released_minute), float(task.observation_end_minute)),
                    y=(0.0, 0.0),
                )
            )
        lines.append(
            PlotLine(
                label=f"original deadline ({task.deadline})",
                x=(float(task.deadline_minute),) * 2,
                y=(0.0, 3.0),
            )
        )
        for i, (name, minute) in enumerate(
            (
                ("first energy", task.first_energy_minute),
                ("first power", task.first_power_minute),
                ("first full", task.first_full_minute),
            ),
            start=1,
        ):
            lines.append(
                PlotLine(
                    label=f"row {i}: {name}" + (" (censored/unknown)" if minute is None else ""),
                    x=(float(minute if minute is not None else task.observation_end_minute),),
                    y=(float(i) if minute is not None else None,),
                )
            )
        panels.append(
            PlotPanel(
                title=f"{label}: task {task.task_id}",
                x_label="Absolute minute",
                y_label="Milestone row (see legend)",
                lines=tuple(lines),
            )
        )
    return tuple(panels)

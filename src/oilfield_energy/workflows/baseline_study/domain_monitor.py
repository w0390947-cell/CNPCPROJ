# pyright: strict
"""Causal observed-state departure from the previously adopted tube."""

from .contracts import Frame, StepResult
from .contracts_paths import path_box_at

WITHDRAWAL_POLICY = "domain-exit-policy: withdraw-on-retained-tube-exit-v1"
# Numerical detection thresholds, not an enlargement of certified tubes.
POWER_DETECTION_TOLERANCE = 1e-9  # MW / Mvar
ENERGY_DETECTION_TOLERANCE = 1e-10  # MWh


def observed_domain_exit(previous: StepResult, current: Frame) -> str:
    if previous.minute + 1 != current.minute or previous.after != current.states:
        raise ValueError("domain monitor requires consecutive measured states")
    path = previous.decision.path
    if path is None:
        return ""
    try:
        boxes = path_box_at(path, current.minute)
        covered = all(
            box.energy_mwh.low - ENERGY_DETECTION_TOLERANCE
            <= state.energy_mwh
            <= box.energy_mwh.high + ENERGY_DETECTION_TOLERANCE
            and all(
                b.low - POWER_DETECTION_TOLERANCE
                <= value
                <= b.high + POWER_DETECTION_TOLERANCE
                for b, value in zip(
                    (*box.p_mw, *box.q_mvar), (*state.p_mw, *state.q_mvar), strict=True
                )
            )
            for box, state in zip(boxes, current.states, strict=True)
        )
    except ValueError:
        covered = False
    return (
        ""
        if covered
        else f"observed-domain-exit at minute {current.minute}: actual state left previously adopted tube; withdrawal latched pending explicit new model/domain"
    )

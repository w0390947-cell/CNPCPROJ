"""Continuous radial AC evidence over a partition of one normalized cycle."""

from typing import Literal, Self

from pydantic import Field, model_validator

from .contracts_envelope import ACBoxCertificate, EnvelopeValue, PowerInterval


class ACPathSegment(EnvelopeValue, frozen=True):
    start_fraction: float = Field(ge=0, lt=1)
    end_fraction: float = Field(gt=0, le=1)
    enclosure: ACBoxCertificate

    @model_validator(mode="after")
    def ordered_and_certified(self) -> Self:
        if self.start_fraction >= self.end_fraction or not self.enclosure.certified:
            raise ValueError("AC path segments must be nonempty and certified")
        return self


class _ACPathBounds(EnvelopeValue, frozen=True):
    voltage_bounds: tuple[PowerInterval, ...]
    branch_mva_upper: tuple[float, ...]
    branch_current_pu_bounds: tuple[PowerInterval, ...]
    pcc_p_mw: PowerInterval
    pcc_q_mvar: PowerInterval
    contraction_upper: float
    high_voltage_uniqueness_upper: float


class ACPathCertificate(_ACPathBounds, frozen=True):
    """Each segment has its own voltage discs and safe operating enclosure."""

    model: Literal["radial-ac-path-v1"] = "radial-ac-path-v1"
    certified: Literal[True] = True
    reason: Literal[""] = ""
    segments: tuple[ACPathSegment, ...] = Field(min_length=2)

    @classmethod
    def from_segments(cls, segments: tuple[ACPathSegment, ...]) -> Self:
        return cls(segments=segments, **_summarize(segments).model_dump())

    @model_validator(mode="after")
    def continuous_and_conservative(self) -> Self:
        end = 0.0
        for segment in self.segments:
            if segment.start_fraction != end:
                raise ValueError("AC path segments must meet without gaps or overlaps")
            end = segment.end_fraction
        if end != 1:
            raise ValueError("AC path segments must cover the entire cycle")
        bounds = _summarize(self.segments)
        if any(getattr(self, axis) != getattr(bounds, axis) for axis in _ACPathBounds.model_fields):
            raise ValueError("AC path bounds must enclose every certified segment")
        return self


def _hull(bounds: tuple[PowerInterval, ...]) -> PowerInterval:
    return PowerInterval(low=min(v.low for v in bounds), high=max(v.high for v in bounds))


def _summarize(segments: tuple[ACPathSegment, ...]) -> _ACPathBounds:
    boxes = tuple(segment.enclosure for segment in segments)
    p: list[PowerInterval] = []
    q: list[PowerInterval] = []
    contraction: list[float] = []
    uniqueness: list[float] = []
    for box in boxes:
        if (
            box.pcc_p_mw is None
            or box.pcc_q_mvar is None
            or box.contraction_upper is None
            or box.high_voltage_uniqueness_upper is None
            or len(box.branch_mva_upper) != len(box.branch_current_pu_bounds)
        ):
            raise ValueError("missing AC segment bounds")
        p.append(box.pcc_p_mw)
        q.append(box.pcc_q_mvar)
        contraction.append(box.contraction_upper)
        uniqueness.append(box.high_voltage_uniqueness_upper)
    return _ACPathBounds(
        voltage_bounds=tuple(
            _hull(axis) for axis in zip(*(box.voltage_bounds for box in boxes), strict=True)
        ),
        branch_mva_upper=tuple(
            max(axis) for axis in zip(*(box.branch_mva_upper for box in boxes), strict=True)
        ),
        branch_current_pu_bounds=tuple(
            _hull(axis)
            for axis in zip(*(box.branch_current_pu_bounds for box in boxes), strict=True)
        ),
        pcc_p_mw=_hull(tuple(p)),
        pcc_q_mvar=_hull(tuple(q)),
        contraction_upper=max(contraction),
        high_voltage_uniqueness_upper=max(uniqueness),
    )

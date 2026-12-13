"""Freeze a prepared cluster case and reconstruct it in the managed worker."""

from hashlib import sha256
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from oilfield_energy.workflows.simulation.contracts_numerical import ProjectCase

from .research_case import ResearchProjectCase
from .source_snapshot import source_digest

_MAX_CASE_BYTES = 64 * 1024 * 1024
_PROJECT = TypeAdapter(ProjectCase)
_RESEARCH = TypeAdapter(ResearchProjectCase)


class FrozenPreparedStudy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    version: Literal["prepared-study-case-v1"] = "prepared-study-case-v1"
    case_type: Literal["project", "research"]
    case_json: str = Field(max_length=_MAX_CASE_BYTES)
    case_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    code_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


def freeze_prepared_study(case: ProjectCase) -> FrozenPreparedStudy:
    if type(case) is ResearchProjectCase:
        case_type = "research"
        raw = _RESEARCH.dump_json(case)
    elif type(case) is ProjectCase:
        case_type = "project"
        raw = _PROJECT.dump_json(case)
    else:
        raise TypeError("unsupported prepared study case type")
    if len(raw) > _MAX_CASE_BYTES:
        raise ValueError("prepared study case exceeds the supported byte limit")
    return FrozenPreparedStudy(
        case_type=case_type,
        case_json=raw.decode("utf-8"),
        case_sha256=sha256(raw).hexdigest(),
        code_sha256=source_digest(),
    )


def load_prepared_study(record: object) -> ProjectCase:
    frozen = FrozenPreparedStudy.model_validate(record)
    raw = frozen.case_json.encode("utf-8")
    if len(raw) > _MAX_CASE_BYTES or sha256(raw).hexdigest() != frozen.case_sha256:
        raise ValueError("prepared study case bytes differ from the frozen case identity")
    if source_digest() != frozen.code_sha256:
        raise ValueError("prepared study case code identity changed before execution")
    if frozen.case_type == "research":
        return _RESEARCH.validate_json(raw, strict=True)
    return _PROJECT.validate_json(raw, strict=True)

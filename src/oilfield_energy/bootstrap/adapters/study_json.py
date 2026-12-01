"""Serialize numerical study inputs in the format used by their archives."""

import json
from collections.abc import Iterable, Mapping
from dataclasses import fields, is_dataclass
from datetime import datetime
from enum import Enum
from io import BytesIO, TextIOWrapper
from typing import cast

import numpy as np
from pydantic import BaseModel


def _json_value(value: object) -> object:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: _json_value(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in cast(Mapping[object, object], value).items()}
    if isinstance(value, (list, tuple, np.ndarray)):
        return [_json_value(item) for item in cast(Iterable[object], value)]
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def encode_study_json(value: object) -> bytes:
    """Preserve the byte representation used for snapshot SHA-256 identities."""
    buffer = BytesIO()
    with TextIOWrapper(buffer, encoding="utf-8", newline="\n") as stream:
        json.dump(_json_value(value), stream, ensure_ascii=False, allow_nan=False, indent=2)
        stream.flush()
        return buffer.getvalue()

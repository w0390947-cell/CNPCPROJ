"""Exact real-valued NumPy vector representation for a frozen prepared case."""

from base64 import b64decode, b64encode
from typing import Annotated

import numpy as np
from numpy.typing import NDArray
from pydantic import BaseModel, ConfigDict, GetCoreSchemaHandler, GetPydanticSchema
from pydantic_core import CoreSchema, core_schema


class ProfileSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    dtype: str
    data: str
    writable: bool


def _decode(profile: ProfileSnapshot) -> NDArray[np.generic]:
    dtype = np.dtype(profile.dtype)
    if dtype.kind not in "biuf" or dtype.str != profile.dtype:
        raise ValueError("prepared profile requires a real scalar dtype")
    raw = b64decode(profile.data, validate=True)
    if len(raw) % dtype.itemsize:
        raise ValueError("prepared profile bytes do not align with the dtype")
    values = np.frombuffer(raw, dtype=dtype).copy()
    values.setflags(write=profile.writable)
    return values


def _encode(values: NDArray[np.generic]) -> ProfileSnapshot:
    if values.ndim != 1 or values.dtype.kind not in "biuf":
        raise ValueError("prepared profile requires a real numeric vector")
    return ProfileSnapshot(
        dtype=values.dtype.str,
        data=b64encode(values.tobytes()).decode("ascii"),
        writable=values.flags.writeable,
    )


def _schema(_source: object, handler: GetCoreSchemaHandler) -> CoreSchema:
    snapshot = handler.generate_schema(ProfileSnapshot)
    return core_schema.no_info_after_validator_function(
        _decode,
        snapshot,
        serialization=core_schema.plain_serializer_function_ser_schema(
            _encode, return_schema=snapshot, when_used="json"
        ),
    )


ProfileVector = Annotated[NDArray[np.generic], GetPydanticSchema(_schema)]

"""Portable register definitions shared by the standalone converter and the offline panel."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt


class Point(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    offset: StrictInt = Field(ge=0, le=124)
    key: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]{0,79}$")
    position: str | None = Field(None, pattern=r"^[a-zA-Z][a-zA-Z0-9_]{0,79}$")
    type: Literal["int16", "uint16", "uint32", "bit"]
    bit: StrictInt | None = Field(None, ge=0, le=15)
    scale: float = Field(1.0, gt=0, allow_inf_nan=False)
    unit: str | None = Field(None, max_length=80)


class Group(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    prefix: str = Field(pattern=r"^([a-zA-Z][a-zA-Z0-9_]{0,31})?$")
    first: StrictInt = Field(ge=1, le=9999)
    count: StrictInt = Field(ge=1, le=256)
    start: StrictInt = Field(ge=0, le=65535)
    step: StrictInt = Field(ge=0, le=65535)
    fields: list[Point] = Field(min_length=1, max_length=2000)

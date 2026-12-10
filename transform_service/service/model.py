"""A resolved poll. Both configuration backends return the same model."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Parameter:
    output_key: str
    code: str
    template_code: str
    version: int
    offset: int
    word_count: int
    data_type: str
    unit: str | None
    multiplier: str
    library_version: int
    source: str
    instance_id: int | None = None
    slot_number: int | None = None


@dataclass(frozen=True)
class Poll:
    asset_code: str
    layout_code: str
    layout_version: int
    block_code: str
    start: int
    count: int
    word_order: str
    parameters: tuple[Parameter, ...]
    poll_id: str | None = None

"""Build the JSON payload expected by the SCADA JSONPath mappings."""
import json

from ...addressing import topic_for

__all__ = ["serialize", "topic_for"]


def serialize(values):
    return json.dumps(
        {"object": values}, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    )

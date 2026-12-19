"""Build the JSON payload expected by the SCADA JSONPath mappings."""
import json


def serialize(values):
    return json.dumps(
        {"object": values}, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    )


def topic_for(cabinet, topic_template):
    return topic_template.format(cabinet=cabinet.lower())

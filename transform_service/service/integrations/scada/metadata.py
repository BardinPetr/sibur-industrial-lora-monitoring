"""Load and cache the cold metadata used to resolve SCADA keys."""
from dataclasses import dataclass
import re

from sqlalchemy import text


ACTIVE_METADATA_QUERY = text("""
    SELECT
        i.id AS instance_id,
        l.id AS location_id,
        l.code AS cabinet,
        s.slot_number AS slot_number,
        p.transform_config ->> 'output_key' AS output_key,
        p.data_type AS data_type
    FROM telemetry.instance AS i
    JOIN telemetry.location AS l ON l.id = i.location_id
    JOIN telemetry.slot AS s ON s.template_id = i.template_id
    JOIN telemetry.parameter AS p ON p.id = s.parameter_id
    WHERE l.type IN ('cabinet', 'room')
      AND i.valid_from <= now()
      AND (i.valid_to IS NULL OR i.valid_to > now())
      AND NULLIF(p.transform_config ->> 'output_key', '') IS NOT NULL
""")

KEY = re.compile(r"[A-Za-z0-9_]{1,80}")


@dataclass(frozen=True)
class MeasurementMetadata:
    cabinet: str
    key: str
    data_type: str


def build_metadata(metadata_rows):
    metadata = {}
    keys_by_cabinet = {}
    for row in metadata_rows:
        output_key = row["output_key"]
        if KEY.fullmatch(output_key) is None:
            raise ValueError(f"Invalid SCADA output_key: {output_key!r}")
        cabinet = row["cabinet"]
        cabinet_keys = keys_by_cabinet.setdefault(cabinet, {})
        slot = (row["instance_id"], row["slot_number"])
        owner = cabinet_keys.setdefault(output_key, slot)
        if owner != slot:
            raise ValueError(
                f"Duplicate SCADA key {output_key!r} in cabinet {cabinet}: "
                f"instance/slot {owner} and {slot}"
            )
        metadata[(row["instance_id"], row["slot_number"])] = MeasurementMetadata(
            cabinet=cabinet,
            key=output_key,
            data_type=row["data_type"],
        )
    return metadata


class MetadataCache:
    def __init__(self, engine):
        self.engine = engine
        self._metadata = {}
        self._loaded = False

    def refresh(self):
        with self.engine.connect() as connection:
            rows = connection.execute(ACTIVE_METADATA_QUERY).mappings().all()
        self._metadata = build_metadata(rows)
        self._loaded = True

    @property
    def instance_ids(self):
        return sorted({instance_id for instance_id, _ in self._metadata})

    def get(self, instance_id, slot_number):
        if not self._loaded:
            self.refresh()
        return self._metadata.get((instance_id, slot_number))

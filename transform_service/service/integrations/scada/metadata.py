"""Load and cache the cold metadata used to resolve SCADA tags."""
from dataclasses import dataclass
import re

from sqlalchemy import text


LOCATIONS_QUERY = text("""
    SELECT id, parent_id, code
    FROM telemetry.location
""")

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
    WHERE l.type = 'cabinet'
      AND i.valid_from <= now()
      AND (i.valid_to IS NULL OR i.valid_to > now())
      AND NULLIF(p.transform_config ->> 'output_key', '') IS NOT NULL
""")


@dataclass(frozen=True)
class MeasurementMetadata:
    cabinet: str
    tag: str
    data_type: str


def _location_paths(rows):
    locations = {row["id"]: row for row in rows}
    paths = {}

    def resolve(location_id, visited):
        if location_id in paths:
            return paths[location_id]
        if location_id in visited:
            raise ValueError(f"Cycle in location hierarchy at id={location_id}")
        location = locations.get(location_id)
        if location is None:
            raise ValueError(f"Missing location id={location_id}")
        code = location["code"]
        if not code or "." in code:
            raise ValueError(f"Invalid location code for id={location_id}: {code!r}")
        parent_id = location["parent_id"]
        path = (resolve(parent_id, visited | {location_id}) if parent_id is not None else ()) + (code,)
        paths[location_id] = path
        return path

    for location_id in locations:
        resolve(location_id, set())
    return paths


def build_metadata(location_rows, metadata_rows):
    paths = _location_paths(location_rows)
    metadata = {}
    for row in metadata_rows:
        output_key = row["output_key"]
        if not output_key or "." in output_key:
            raise ValueError(f"Invalid SCADA output_key: {output_key!r}")
        tag = ".".join((*paths[row["location_id"]], output_key))
        metadata[(row["instance_id"], row["slot_number"])] = MeasurementMetadata(
            cabinet=row["cabinet"],
            tag=tag,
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
            locations = connection.execute(LOCATIONS_QUERY).mappings().all()
            rows = connection.execute(ACTIVE_METADATA_QUERY).mappings().all()
        self._metadata = build_metadata(locations, rows)
        self._loaded = True

    @property
    def instance_ids(self):
        return sorted({instance_id for instance_id, _ in self._metadata})

    def get(self, instance_id, slot_number):
        if not self._loaded:
            self.refresh()
        return self._metadata.get((instance_id, slot_number))

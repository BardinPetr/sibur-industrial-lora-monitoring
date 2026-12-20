"""Load and cache the cold metadata used to resolve SCADA keys."""
from dataclasses import dataclass
import logging
import re

from sqlalchemy import text

from ..addressing import LOCATION_PATHS, object_path

log = logging.getLogger(__name__)

ACTIVE_METADATA_QUERY = text(LOCATION_PATHS + """
    SELECT
        i.id AS instance_id,
        l.id AS location_id,
        l.code AS cabinet,
        paths.codes, paths.kinds, p.code AS position,
        s.slot_number AS slot_number,
        p.transform_config ->> 'output_key' AS output_key,
        p.data_type AS data_type,
        p.id AS parameter_id,
        u.code AS unit_code
    FROM telemetry.instance AS i
    JOIN telemetry.location AS l ON l.id = i.location_id
    JOIN paths ON paths.id = l.id
    JOIN telemetry.slot AS s ON s.template_id = i.template_id
    JOIN telemetry.parameter AS p ON p.id = s.parameter_id
    LEFT JOIN telemetry.unit AS u ON u.id = p.unit_id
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
    unit: str | None = None
    tag: str | None = None


def build_metadata(metadata_rows):
    metadata = {}
    keys_by_cabinet = {}
    tags = set()
    for row in metadata_rows:
        output_key = row["output_key"]
        if KEY.fullmatch(output_key) is None:
            raise ValueError(f"Invalid SCADA output_key: {output_key!r}")
        path = object_path(row.get("codes"), row.get("kinds"))
        cabinet = path or row["cabinet"]
        tag = f"{path}.{row['position']}" if path else None
        if tag:
            if tag.lower() in tags:
                raise ValueError(f"Несколько назначений для тега {tag}")
            tags.add(tag.lower())
        cabinet_keys = keys_by_cabinet.setdefault(cabinet, {})
        slot = (row["instance_id"], row["slot_number"])
        parameter_id = row.get("parameter_id")
        owner = cabinet_keys.setdefault(output_key, (slot, parameter_id))
        if owner[0] != slot:
            if path:
                raise ValueError(f"Повтор ключа MQTT {output_key} у {path}")
            # Дубликаты ключа в шкафе (переиспользованный параметр или один и тот же
            # регистр в разных settings) публикуются один раз: значение совпадает.
            # Разные параметры с одним ключом — тоже коллапсируются в первый слот;
            # строгий конфликт разруливается на стороне карты регистров.
            log.warning(
                "SCADA key %r in cabinet %s published once: instance/slot %s wins over %s",
                output_key, cabinet, owner[0], slot,
            )
            continue
        metadata[slot] = MeasurementMetadata(
            cabinet=cabinet,
            key=output_key,
            data_type=row["data_type"],
            unit=row.get("unit_code"),
            tag=tag,
        )
    return metadata


def unit_index(metadata_rows):
    """Map (cabinet, output_key) → unit code; the first slot for a key wins."""
    units = {}
    for row in metadata_rows:
        entry = (object_path(row.get("codes"), row.get("kinds")) or row["cabinet"], row["output_key"])
        units.setdefault(entry, row.get("unit_code"))
    return units


class MetadataCache:
    def __init__(self, engine):
        self.engine = engine
        self._metadata = {}
        self._units = {}
        self._loaded = False

    def refresh(self):
        with self.engine.connect() as connection:
            rows = connection.execute(ACTIVE_METADATA_QUERY).mappings().all()
        self._metadata = build_metadata(rows)
        self._units = unit_index(rows)
        self._loaded = True

    @property
    def paths(self):
        return {item.cabinet for item in self._metadata.values()}

    @property
    def instance_ids(self):
        return sorted({instance_id for instance_id, _ in self._metadata})

    def get(self, instance_id, slot_number):
        if not self._loaded:
            self.refresh()
        return self._metadata.get((instance_id, slot_number))

    def unit_for(self, cabinet, key):
        if not self._loaded:
            self.refresh()
        return self._units.get((cabinet, key))

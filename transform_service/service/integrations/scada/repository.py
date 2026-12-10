"""Read latest measurements and enrich them from cached cold metadata."""
from sqlalchemy import Integer, bindparam, create_engine, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.engine import make_url

from .metadata import MetadataCache


LATEST_MEASUREMENTS = text("""
    SELECT DISTINCT ON (instance_id, slot_number)
        instance_id,
        slot_number,
        value,
        measured_at
    FROM telemetry.measurement
    WHERE instance_id = ANY(:instance_ids)
    ORDER BY instance_id, slot_number, measured_at DESC, id DESC
""").bindparams(bindparam("instance_ids", type_=ARRAY(Integer)))


class ScadaRepository:
    def __init__(self, database_url, metadata_refresh_interval=60):
        if not database_url:
            raise ValueError("DATABASE_URL is required for SCADA publishing")
        self.engine = create_engine(
            make_url(database_url).set(drivername="postgresql+psycopg"),
            connect_args={"connect_timeout": 3,
                          "options": "-c search_path=telemetry,pg_catalog -c statement_timeout=10000"},
            pool_pre_ping=True,
        )
        self.metadata = MetadataCache(self.engine)
        self.metadata_refresh_interval = metadata_refresh_interval
        self._last_metadata_refresh = 0

    def refresh_metadata_if_due(self, now):
        if (not self._last_metadata_refresh
                or now - self._last_metadata_refresh >= self.metadata_refresh_interval):
            self.metadata.refresh()
            self._last_metadata_refresh = now

    def get_latest_by_cabinet(self, now):
        self.refresh_metadata_if_due(now)
        cabinets = {}
        instance_ids = self.metadata.instance_ids
        if not instance_ids:
            return cabinets
        with self.engine.connect() as connection:
            rows = connection.execute(
                LATEST_MEASUREMENTS, {"instance_ids": instance_ids}
            ).mappings()
            for row in rows:
                metadata = self.metadata.get(row["instance_id"], row["slot_number"])
                if metadata is None:
                    continue
                value = bool(row["value"]) if metadata.data_type == "boolean" else row["value"]
                cabinets.setdefault(metadata.cabinet, {})[metadata.tag] = value
        return cabinets

    def close(self):
        self.engine.dispose()

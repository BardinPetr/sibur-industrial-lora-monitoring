"""Fresh readings and durable, independent acknowledgement positions per output."""
import os

from sqlalchemy import Integer, bindparam, create_engine, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.engine import make_url

from .metadata import MetadataCache


CREATE_CURSOR = text("""
    CREATE TABLE IF NOT EXISTS telemetry.publisher_cursor (
        destination text NOT NULL,
        instance_id integer NOT NULL,
        slot_number integer NOT NULL,
        measured_at timestamptz NOT NULL,
        measurement_id bigint NOT NULL,
        PRIMARY KEY (destination, instance_id, slot_number)
    )
""")

LATEST = text("""
    WITH fresh AS (
        SELECT DISTINCT ON (instance_id, slot_number)
            instance_id, slot_number, value, measured_at, id
        FROM telemetry.measurement
        WHERE instance_id = ANY(:instance_ids)
          AND measured_at BETWEEN now() - make_interval(secs => :max_age) AND now()
        ORDER BY instance_id, slot_number, measured_at DESC, id DESC
    )
    SELECT f.*, c.measurement_id IS NULL OR
           (f.measured_at, f.id) > (c.measured_at, c.measurement_id) AS pending
    FROM fresh f
    JOIN telemetry.instance i ON i.id = f.instance_id
        AND i.valid_from <= now() AND (i.valid_to IS NULL OR i.valid_to > now())
    LEFT JOIN telemetry.publisher_cursor c
      ON c.destination = :destination
     AND c.instance_id = f.instance_id AND c.slot_number = f.slot_number
""").bindparams(bindparam("instance_ids", type_=ARRAY(Integer)))

CONFIRM = text("""
    INSERT INTO telemetry.publisher_cursor AS c
        (destination, instance_id, slot_number, measured_at, measurement_id)
    VALUES (:destination, :instance_id, :slot_number, :measured_at, :id)
    ON CONFLICT (destination, instance_id, slot_number) DO UPDATE
    SET measured_at = excluded.measured_at, measurement_id = excluded.measurement_id
    WHERE (excluded.measured_at, excluded.measurement_id) > (c.measured_at, c.measurement_id)
""")


class LatestRepository:
    destination: str
    full_snapshot = False

    def __init__(self, database_url, metadata_refresh_interval=60):
        if not database_url:
            raise ValueError("DATABASE_URL is required for publishing")
        try:
            self.max_age = int(os.getenv("MEASUREMENT_MAX_AGE_SECONDS", "600"))
        except ValueError:
            raise ValueError("MEASUREMENT_MAX_AGE_SECONDS должен быть целым числом секунд") from None
        if self.max_age <= 0:
            raise ValueError("MEASUREMENT_MAX_AGE_SECONDS должен быть положительным")
        self.engine = create_engine(
            make_url(database_url).set(drivername="postgresql+psycopg"),
            connect_args={"connect_timeout": 3,
                          "options": "-c search_path=telemetry,pg_catalog -c statement_timeout=10000"},
            pool_pre_ping=True,
        )
        self.metadata = MetadataCache(self.engine)
        self.metadata_refresh_interval = metadata_refresh_interval
        self._last_metadata_refresh = None
        self.pending = {}
        # Both publishers can start simultaneously against an existing installation.
        with self.engine.begin() as conn:
            conn.execute(text("SELECT pg_advisory_xact_lock(hashtext('telemetry.publisher_cursor'))"))
            conn.execute(CREATE_CURSOR)

    def get_latest_by_cabinet(self, now):
        if self._last_metadata_refresh is None or now - self._last_metadata_refresh >= self.metadata_refresh_interval:
            self.metadata.refresh()
            self._last_metadata_refresh = now
        self.pending = {}
        if not self.metadata.instance_ids:
            return {}
        with self.engine.connect() as conn:
            rows = conn.execute(LATEST, {"instance_ids": self.metadata.instance_ids,
                                        "destination": self.destination, "max_age": self.max_age}).mappings()
            return self._collect(rows)

    def _collect(self, rows):
        cabinets = {}
        changed = set()
        for row in rows:
            meta = self.metadata.get(row["instance_id"], row["slot_number"])
            if meta is None:
                continue
            if row["pending"]:
                changed.add(meta.cabinet)
                self.pending[meta.cabinet, meta.key] = {
                    "destination": self.destination, "instance_id": row["instance_id"],
                    "slot_number": row["slot_number"], "measured_at": row["measured_at"], "id": row["id"],
                }
            if self.full_snapshot or row["pending"]:
                value = bool(row["value"]) if meta.data_type == "boolean" else row["value"]
                cabinets.setdefault(meta.cabinet, {})[meta.key] = value
        return {key: values for key, values in cabinets.items() if key in changed}

    def confirm(self, positions):
        if positions:
            with self.engine.begin() as conn:
                conn.execute(CONFIRM, positions)

    def close(self):
        self.engine.dispose()

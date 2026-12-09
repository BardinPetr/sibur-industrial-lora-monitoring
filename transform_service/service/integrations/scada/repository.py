"""Read the latest available value of every parameter in each active cabinet."""
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url


LATEST_MEASUREMENTS = text("""
    SELECT DISTINCT ON (l.id, s.slot_number)
        l.code AS cabinet,
        p.transform_config ->> 'output_key' AS output_key,
        p.data_type AS data_type,
        m.value AS value,
        m.measured_at AS measured_at
    FROM telemetry.measurement AS m
    JOIN telemetry.instance AS i ON i.id = m.instance_id
    JOIN telemetry.location AS l ON l.id = i.location_id
    JOIN telemetry.slot AS s
      ON s.template_id = i.template_id AND s.slot_number = m.slot_number
    JOIN telemetry.parameter AS p ON p.id = s.parameter_id
    WHERE l.type = 'cabinet'
      AND i.valid_from <= now()
      AND (i.valid_to IS NULL OR i.valid_to > now())
      AND p.transform_config ? 'output_key'
      AND NULLIF(p.transform_config ->> 'output_key', '') IS NOT NULL
    ORDER BY l.id, s.slot_number, m.measured_at DESC, m.id DESC
""")


class ScadaRepository:
    def __init__(self, database_url):
        if not database_url:
            raise ValueError("DATABASE_URL is required for SCADA publishing")
        self.engine = create_engine(
            make_url(database_url).set(drivername="postgresql+psycopg"),
            connect_args={"connect_timeout": 3,
                          "options": "-c search_path=telemetry,pg_catalog -c statement_timeout=10000"},
            pool_pre_ping=True,
        )

    def get_latest_by_cabinet(self):
        cabinets = {}
        with self.engine.connect() as connection:
            for row in connection.execute(LATEST_MEASUREMENTS).mappings():
                value = bool(row["value"]) if row["data_type"] == "boolean" else row["value"]
                cabinets.setdefault(row["cabinet"], {})[row["output_key"]] = value
        return cabinets

    def close(self):
        self.engine.dispose()

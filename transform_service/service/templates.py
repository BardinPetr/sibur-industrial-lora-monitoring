"""Resolve a register poll and record its measurements using the team's ER model."""
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb
from .fixtures import ASSETS, BINDINGS, LAYOUTS, ROUTES, SEMANTICS, TEMPLATES, UNITS, make_poll
from .model import Parameter, Poll


class TemplateUnavailable(ValueError):
    pass


class FixtureTemplates:
    def __init__(self):
        self.routes = {(device, poll): make_poll(asset, block) for device, poll, asset, block in ROUTES}

    def resolve(self, device_id, poll_id, observed_at=None):
        result = self.routes.get((device_id, poll_id))
        if result is None:
            raise TemplateUnavailable("Unknown device and poll")
        return result


class PostgresTemplates:
    def __init__(self, dsn):
        if not dsn:
            raise ValueError("DATABASE_URL is required for postgres mode")
        self.dsn = dsn

    def connect(self):
        return psycopg.connect(self.dsn, connect_timeout=3,
                               options="-c search_path=telemetry,pg_catalog -c statement_timeout=10000")

    def resolve(self, device_id, poll_id, observed_at):
        with self.connect() as conn:
            rows = conn.execute("""
                SELECT l.code,t.code,v.version,b.code,i.base_register+b.start_offset,b.word_count,
                       i.word_order,tp.output_key,p.code,pt.code,pv.version,tp.modbus_offset-b.start_offset,
                       CASE WHEN pv.raw_data_type='uint32' THEN 2 ELSE 1 END,p.data_type::text,u.code,
                       pv.multiplier::text,(pv.transform_config->>'library_version')::int,
                       pv.transform_config->>'source',ip.id
                FROM poll_route r JOIN location l ON l.id=r.location_id
                JOIN template_instance i ON i.location_id=l.id
                JOIN template_version v ON v.id=i.template_version_id
                JOIN template t ON t.id=v.template_id
                JOIN poll_block b ON b.template_version_id=v.id AND b.code=r.block_code
                JOIN template_parameter tp ON tp.template_version_id=v.id AND tp.block_code=b.code
                JOIN instance_parameter ip ON ip.template_instance_id=i.id AND ip.template_parameter_id=tp.id
                JOIN parameter_template_version pv ON pv.id=tp.parameter_template_version_id
                JOIN parameter_template pt ON pt.id=pv.parameter_template_id
                JOIN parameter p ON p.id=pv.parameter_id LEFT JOIN unit u ON u.id=p.unit_id
                WHERE r.device_id=%s AND r.poll_id=%s AND tstzrange(i.valid_from,i.valid_to,'[)') @> %s::timestamptz
                ORDER BY tp.output_key COLLATE "C"
            """, (device_id, poll_id, observed_at)).fetchall()
        if not rows:
            raise TemplateUnavailable("Unknown device, poll or instance at measurement time")
        return Poll(*rows[0][:7], tuple(Parameter(*row[7:]) for row in rows))

    def saved(self, key):
        with self.connect() as conn:
            row = conn.execute("SELECT result FROM processed_event WHERE event_key=%s", (key,)).fetchone()
            return row[0] if row else None

    def record(self, key, result, route, received_at):
        with self.connect() as conn:
            inserted = conn.execute("""
                INSERT INTO processed_event VALUES (%s,%s,%s)
                ON CONFLICT DO NOTHING RETURNING event_key
            """, (key, result["payload_sha256"], Jsonb(result))).fetchone()
            if not inserted:
                return conn.execute("SELECT result FROM processed_event WHERE event_key=%s", (key,)).fetchone()[0]
            with conn.cursor() as cur:
                cur.executemany("""
                    INSERT INTO measurement(instance_parameter_id,value,received_at,measured_at)
                    VALUES (%s,%s,%s,%s)
                """, ((p.instance_id, float(result["data"][p.output_key]), received_at,
                       result["observed_at"]) for p in route.parameters))
        return result


def seed_demo(dsn):
    repo = PostgresTemplates(dsn)
    with repo.connect() as conn:
        conn.execute(Path(__file__).with_name("schema.sql").read_text())
        # Serialize first-time demo initialization. Never overwrite configured instances.
        conn.execute("SELECT pg_advisory_xact_lock(19674021)")
        if conn.execute("SELECT EXISTS(SELECT FROM template)").fetchone()[0]:
            return
        for code, name, kind, parent in ASSETS:
            conn.execute("""INSERT INTO location(code,name,type,parent_id)
                        VALUES (%s,%s,%s,(SELECT id FROM location WHERE code=%s))""",(code,name,kind,parent))
        for code, name in UNITS.items():
            conn.execute("INSERT INTO unit(code,name) VALUES (%s,%s)",(code,name))
        for code,(kind,unit) in SEMANTICS.items():
            conn.execute("""INSERT INTO parameter(code,name,data_type,unit_id)
                        VALUES (%s,%s,%s,(SELECT id FROM unit WHERE code=%s))""",(code,code,kind,unit))
        parameter_versions = {}
        for code,(param,scale,width,source) in TEMPLATES.items():
            family = conn.execute("INSERT INTO parameter_template(code,name) VALUES (%s,%s) RETURNING id",
                                  (code,code)).fetchone()[0]
            raw = "uint32" if width==2 else ("int16" if param=="temperature" else "uint16")
            parameter_versions[code] = conn.execute("""
                INSERT INTO parameter_template_version(parameter_template_id,parameter_id,version,
                    multiplier,raw_data_type,transform_config,reason)
                SELECT %s,id,1,%s,%s,%s,'Initial demo map' FROM parameter WHERE code=%s RETURNING id
            """,(family,scale,raw,Jsonb({"source":source,"library_version":1}),param)).fetchone()[0]
        versions = {}
        for code,blocks in LAYOUTS.items():
            family = conn.execute("INSERT INTO template(code,name) VALUES (%s,%s) RETURNING id",
                                  (code,code)).fetchone()[0]
            version = conn.execute("""INSERT INTO template_version(template_id,version,reason)
                               VALUES (%s,1,'Initial demo map') RETURNING id""",(family,)).fetchone()[0]
            versions[code] = version
            for block,(start,count,params) in blocks.items():
                conn.execute("INSERT INTO poll_block VALUES (%s,%s,'holding',%s,%s)",(version,block,start,count))
                for key,script,offset in params:
                    conn.execute("""INSERT INTO template_parameter(template_version_id,parameter_template_version_id,
                          modbus_table,modbus_offset,output_key,block_code) VALUES (%s,%s,'holding',%s,%s,%s)""",
                                 (version,parameter_versions[script],offset,key,block))
            conn.execute("UPDATE template_version SET published=true WHERE id=%s",(version,))
        for asset,(layout,base,order) in BINDINGS.items():
            conn.execute("""INSERT INTO template_instance(location_id,template_version_id,valid_from,base_register,word_order)
                        SELECT id,%s,'-infinity',%s,%s FROM location WHERE code=%s""",(versions[layout],base,order,asset))
        for device,poll,asset,block in ROUTES:
            conn.execute("INSERT INTO poll_route SELECT %s,%s,id,%s FROM location WHERE code=%s",
                         (device,poll,block,asset))

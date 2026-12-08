-- Run with psql -v ON_ERROR_STOP=1 -f migrations/from_v2.sql.
BEGIN ISOLATION LEVEL REPEATABLE READ;
\ir ../service/schema.sql

DO $$
BEGIN
    IF EXISTS (SELECT FROM telemetry.location)
       OR EXISTS (SELECT FROM telemetry.template)
    THEN
        RAISE EXCEPTION 'Migration requires an empty telemetry schema';
    END IF;
END $$;

INSERT INTO telemetry.unit (code, name)
SELECT code, symbol FROM transform_config.unit;

INSERT INTO telemetry.location (code, name, type, description)
SELECT code, name, kind::text::telemetry.location_kind, NULL
FROM transform_config.asset;

UPDATE telemetry.location l
SET parent_id = parent.id
FROM transform_config.asset a
JOIN telemetry.location parent ON parent.code = a.parent_code
WHERE l.code = a.code AND a.parent_code IS NOT NULL;

DO $$
DECLARE
    old record;
    parent_parameter_id integer;
BEGIN
    FOR old IN
        SELECT lp.layout_code, lp.layout_version, lp.output_key, lp.template_code,
               pvt.version, pvt.parent_version, pvt.multiplier, pvt.word_count,
               pvt.source, pvt.library_version, p.code AS parameter_code, p.data_type,
               p.unit_code, u.id AS unit_id
        FROM transform_config.layout_parameter lp
        JOIN transform_config.parameter_template pvt
          ON pvt.code = lp.template_code AND pvt.version = lp.template_version
        JOIN transform_config.parameter p ON p.code = pvt.parameter_code
        LEFT JOIN telemetry.unit u ON u.code = p.unit_code
        ORDER BY pvt.version, lp.layout_code, lp.layout_version, lp.output_key
    LOOP
        parent_parameter_id := NULL;
        IF old.parent_version IS NOT NULL THEN
            SELECT id INTO parent_parameter_id
            FROM telemetry.parameter
            WHERE code = old.parameter_code
              AND version = old.parent_version
              AND transform_config->>'output_key' = old.output_key
              AND transform_config->>'template_code' = old.template_code
            ORDER BY id
            LIMIT 1;
        END IF;

        INSERT INTO telemetry.parameter (
            parent_id, version, code, name, data_type, unit_id, multiplier,
            raw_data_type, transform_config
        )
        VALUES (
            parent_parameter_id, old.version, old.parameter_code, old.parameter_code,
            old.data_type::text::telemetry.data_kind, old.unit_id, old.multiplier,
            (CASE
                WHEN old.word_count = 2 THEN 'uint32'
                WHEN old.parameter_code = 'temperature' THEN 'int16'
                ELSE 'uint16'
             END)::telemetry.raw_kind,
            jsonb_build_object(
                'source', old.source,
                'library_version', old.library_version,
                'template_code', old.template_code,
                'output_key', old.output_key,
                'layout_code', old.layout_code,
                'layout_version', old.layout_version
            )
        );
    END LOOP;
END $$;

DO $$
DECLARE
    old record;
    parent_template_id integer;
BEGIN
    FOR old IN
        SELECT b.layout_code, b.layout_version, b.code, l.parent_version
        FROM transform_config.layout_block b
        JOIN transform_config.layout l
          ON l.code = b.layout_code AND l.version = b.layout_version
        ORDER BY l.version, b.layout_code, b.code
    LOOP
        parent_template_id := NULL;
        IF old.parent_version IS NOT NULL THEN
            SELECT id INTO parent_template_id
            FROM telemetry.template
            WHERE code = old.code AND version = old.parent_version;
        END IF;

        INSERT INTO telemetry.template (parent_id, version, code, name)
        VALUES (
            parent_template_id, old.layout_version, old.code,
            old.layout_code || ': ' || old.code
        );
    END LOOP;
END $$;

INSERT INTO telemetry.slot (template_id, parameter_id, slot_number, modbus_offset)
SELECT
    t.id,
    p.id,
    row_number() OVER (
        PARTITION BY lp.layout_code, lp.layout_version, lp.block_code
        ORDER BY lp.output_key COLLATE "C"
    ) - 1,
    lp.register_offset - b.start_offset
FROM transform_config.layout_parameter lp
JOIN transform_config.layout_block b
  ON b.layout_code = lp.layout_code
 AND b.layout_version = lp.layout_version
 AND b.code = lp.block_code
JOIN telemetry.template t
  ON t.code = b.code AND t.version = b.layout_version
JOIN telemetry.parameter p
  ON p.code = (
      SELECT pt.parameter_code
      FROM transform_config.parameter_template pt
      WHERE pt.code = lp.template_code AND pt.version = lp.template_version
  )
 AND p.version = lp.template_version
 AND p.transform_config->>'layout_code' = lp.layout_code
 AND p.transform_config->>'layout_version' = lp.layout_version::text
 AND p.transform_config->>'output_key' = lp.output_key
 AND p.transform_config->>'template_code' = lp.template_code;

INSERT INTO telemetry.instance (
    location_id, template_id, modbus_base_address, valid_from
)
SELECT
    l.id,
    t.id,
    b.base_register,
    '-infinity'
FROM transform_config.asset_binding b
JOIN telemetry.location l ON l.code = b.asset_code
JOIN transform_config.layout_block lb
  ON lb.layout_code = b.layout_code AND lb.layout_version = b.layout_version
JOIN telemetry.template t
  ON t.code = lb.code AND t.version = lb.layout_version;

COMMIT;

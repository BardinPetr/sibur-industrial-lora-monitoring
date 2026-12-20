-- Version the CC01 environment template and its temperature parameter.
BEGIN;
SET LOCAL search_path TO telemetry, pg_catalog;
DO $$
DECLARE
    old_instance record;
    old_template record;
    old_parameter record;
    new_parameter_id integer;
    new_template_id integer;
    new_instance_id integer;
    cutover timestamptz := '2026-11-11 00:00:00+00';
BEGIN
    SELECT i.* INTO STRICT old_instance
    FROM instance i
    JOIN location l ON l.id = i.location_id
    JOIN template t ON t.id = i.template_id
    WHERE l.code = 'CC01' AND t.code = 'cc_environment' AND i.valid_to IS NULL
    FOR UPDATE OF i;

    SELECT * INTO STRICT old_template
    FROM template WHERE id = old_instance.template_id;

    SELECT p.* INTO STRICT old_parameter
    FROM slot s
    JOIN parameter p ON p.id = s.parameter_id
    WHERE s.template_id = old_template.id
      AND p.transform_config->>'output_key' = 'temperature_c';

    INSERT INTO parameter (
        parent_id, version, code, name, data_type, unit_id, multiplier,
        raw_data_type, transform_config
    )
    VALUES (
        old_parameter.id, old_parameter.version + 1, old_parameter.code,
        old_parameter.name, old_parameter.data_type, old_parameter.unit_id,
        old_parameter.multiplier, old_parameter.raw_data_type,
        jsonb_set(
            old_parameter.transform_config,
            '{source}',
            to_jsonb(E'def convert(words, order):\n    return read_s16(words[0]) + 100\n'::text)
        )
    )
    RETURNING id INTO new_parameter_id;

    INSERT INTO template (parent_id, version, code, name)
    VALUES (
        old_template.id, old_template.version + 1, old_template.code, old_template.name
    )
    RETURNING id INTO new_template_id;

    INSERT INTO slot (template_id, parameter_id, slot_number, modbus_offset)
    SELECT
        new_template_id,
        CASE WHEN s.parameter_id = old_parameter.id THEN new_parameter_id ELSE s.parameter_id END,
        s.slot_number,
        s.modbus_offset
    FROM slot s
    WHERE s.template_id = old_template.id;

    UPDATE instance SET valid_to = cutover WHERE id = old_instance.id;
    INSERT INTO instance (
        location_id, template_id, modbus_base_address, valid_from
    )
    VALUES (
        old_instance.location_id, new_template_id, old_instance.modbus_base_address, cutover
    ) RETURNING id INTO new_instance_id;

    -- Close and reopen the device routes at the same instant as the instance.
    -- Delayed frames must still resolve against the previous template.
    WITH closed AS (
        UPDATE device_setting SET valid_to = cutover
        WHERE instance_id = old_instance.id AND valid_to IS NULL
        RETURNING *
    )
    INSERT INTO device_setting (
        device_eui, device_name, setting_number, poll_id, block_code, instance_id,
        register_count, word_order, map_name, map_sha256, valid_from
    )
    SELECT device_eui, device_name, setting_number, poll_id, block_code, new_instance_id,
           register_count, word_order, map_name, map_sha256, cutover
    FROM closed;
END $$;
COMMIT;

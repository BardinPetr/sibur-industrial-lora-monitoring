-- psql -v ON_ERROR_STOP=1 -f migrations/from_v2.sql (run during a configuration freeze)
BEGIN ISOLATION LEVEL REPEATABLE READ;
\ir ../service/schema.sql
DO $$
BEGIN
 IF EXISTS(SELECT FROM telemetry.location) OR EXISTS(SELECT FROM telemetry.template)
 THEN RAISE EXCEPTION 'Migration requires an empty telemetry schema'; END IF;
END $$;
INSERT INTO unit(code,name) SELECT code,symbol FROM transform_config.unit;
INSERT INTO parameter(code,name,data_type,unit_id)
SELECT p.code,p.code,p.data_type::text::data_kind,u.id FROM transform_config.parameter p
LEFT JOIN telemetry.unit u ON u.code=p.unit_code;
INSERT INTO location(code,name,type,description)
SELECT code,name,kind::text::location_kind,NULL FROM transform_config.asset;
UPDATE location l SET parent_id=parent.id FROM transform_config.asset a, location parent
WHERE l.code=a.code AND parent.code=a.parent_code;
INSERT INTO parameter_template(code,name) SELECT DISTINCT code,code FROM transform_config.parameter_template;
INSERT INTO template(code,name) SELECT DISTINCT code,code FROM transform_config.layout;
DO $$
DECLARE old record;
BEGIN
 FOR old IN SELECT * FROM transform_config.parameter_template ORDER BY version LOOP
   IF old.word_count NOT IN (1,2) THEN RAISE EXCEPTION 'Unsupported v2 word_count for %',old.code; END IF;
   INSERT INTO parameter_template_version(parameter_template_id,parameter_id,version,parent_version_id,
       multiplier,raw_data_type,transform_config,reason)
   SELECT t.id,p.id,old.version,parent.id,old.multiplier,
       (CASE WHEN old.word_count=2 THEN 'uint32' WHEN old.parameter_code='temperature' THEN 'int16' ELSE 'uint16' END)::raw_kind,
       jsonb_build_object('source',old.source,'library_version',old.library_version),old.reason
   FROM parameter_template t CROSS JOIN parameter p LEFT JOIN parameter_template_version parent
     ON parent.parameter_id=p.id AND parent.parameter_template_id=(SELECT id FROM parameter_template WHERE code=old.code)
        AND parent.version=old.parent_version
   WHERE t.code=old.code AND p.code=old.parameter_code;
 END LOOP;
 FOR old IN SELECT * FROM transform_config.layout ORDER BY version LOOP
   INSERT INTO template_version(template_id,version,parent_version_id,reason)
   SELECT t.id,old.version,parent.id,old.reason FROM template t
   LEFT JOIN template_version parent ON parent.template_id=t.id AND parent.version=old.parent_version
   WHERE t.code=old.code;
 END LOOP;
END $$;
INSERT INTO poll_block SELECT v.id,b.code,'holding',b.start_offset,b.word_count
FROM transform_config.layout_block b JOIN template t ON t.code=b.layout_code
JOIN template_version v ON v.template_id=t.id AND v.version=b.layout_version;
INSERT INTO template_parameter(template_version_id,parameter_template_version_id,modbus_table,modbus_offset,output_key,block_code)
SELECT v.id,pv.id,'holding',p.register_offset,p.output_key,p.block_code FROM transform_config.layout_parameter p
JOIN template t ON t.code=p.layout_code JOIN template_version v ON v.template_id=t.id AND v.version=p.layout_version
JOIN parameter_template pt ON pt.code=p.template_code JOIN parameter_template_version pv ON pv.parameter_template_id=pt.id AND pv.version=p.template_version;
UPDATE template_version v SET published=true FROM template t JOIN transform_config.layout l ON l.code=t.code
WHERE t.id=v.template_id AND l.version=v.version AND l.published;
INSERT INTO template_instance(location_id,template_version_id,valid_from,base_register,word_order)
SELECT l.id,v.id,'-infinity',b.base_register,b.word_order FROM transform_config.asset_binding b
JOIN location l ON l.code=b.asset_code JOIN template t ON t.code=b.layout_code
JOIN template_version v ON v.template_id=t.id AND v.version=b.layout_version;
INSERT INTO poll_route SELECT r.device_id,r.poll_id,l.id,r.block_code FROM transform_config.poll_route r
JOIN location l ON l.code=r.asset_code;
COMMIT;

-- Demo cutover at a known event time. CC14 retains its binding.
BEGIN;
SET LOCAL search_path TO telemetry,pg_catalog;
DO $$
DECLARE old_config template_instance%ROWTYPE; old_script parameter_template_version%ROWTYPE;
 new_script int; new_version int; cutover timestamptz := '2026-11-11 00:00:00+00';
BEGIN
 SELECT i.* INTO STRICT old_config FROM template_instance i JOIN location l ON l.id=i.location_id
 WHERE l.code='CC01' AND i.valid_to IS NULL FOR UPDATE OF i;
 SELECT v.* INTO STRICT old_script FROM parameter_template_version v
 JOIN parameter_template t ON t.id=v.parameter_template_id WHERE t.code='temperature' AND v.version=1;
 INSERT INTO parameter_template_version(parameter_template_id,parameter_id,version,parent_version_id,
   multiplier,raw_data_type,transform_config,reason)
 VALUES(old_script.parameter_template_id,old_script.parameter_id,2,old_script.id,
   old_script.multiplier,old_script.raw_data_type,
   jsonb_set(old_script.transform_config,'{source}',to_jsonb(E'def convert(words, order):\n    return read_s16(words[0]) + 100\n'::text)),
   'Demo calibration +1 C') RETURNING id INTO new_script;
 INSERT INTO template_version(template_id,version,parent_version_id,reason)
 SELECT template_id,2,id,'CC01 temperature calibration' FROM template_version WHERE id=old_config.template_version_id
 RETURNING id INTO new_version;
 INSERT INTO poll_block SELECT new_version,code,modbus_table,start_offset,word_count
 FROM poll_block WHERE template_version_id=old_config.template_version_id;
 INSERT INTO template_parameter(template_version_id,parameter_template_version_id,modbus_table,modbus_offset,output_key,block_code)
 SELECT new_version,CASE WHEN parameter_template_version_id=old_script.id THEN new_script ELSE parameter_template_version_id END,
 modbus_table,modbus_offset,output_key,block_code FROM template_parameter WHERE template_version_id=old_config.template_version_id;
 UPDATE template_version SET published=true WHERE id=new_version;
 UPDATE template_instance SET valid_to=cutover WHERE id=old_config.id;
 INSERT INTO template_instance(location_id,template_version_id,valid_from,base_register,word_order)
 VALUES(old_config.location_id,new_version,cutover,old_config.base_register,old_config.word_order);
END $$;
COMMIT;

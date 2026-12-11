CREATE INDEX CONCURRENTLY IF NOT EXISTS measurement_instance_slot_latest
    ON telemetry.measurement(instance_id, slot_number, measured_at DESC, id DESC);

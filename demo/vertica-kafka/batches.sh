#!/bin/sh
exec watch -n 5 -x docker compose exec -T vertica /opt/vertica/bin/vsql -U dbadmin -d demo -c "
    SELECT time AS loaded_at, processed_row_count AS batch_size
    FROM dc_requests_completed
    WHERE table_name = 'measurements' AND command_tag = 'COPY_UDL' AND success
    ORDER BY time DESC LIMIT 10"

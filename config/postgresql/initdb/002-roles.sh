#!/bin/bash
set -euo pipefail
psql -v ON_ERROR_STOP=1 -v cs_password="$CHIRPSTACK_DB_PASSWORD" --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
-- ChirpStack подключается не суперпользователем: в schema public сам применяет миграции Diesel.
create role chirpstack with login password :'cs_password';

grant connect on database chirpstack to chirpstack;
grant usage, create on schema public to chirpstack;
SQL

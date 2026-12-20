#!/bin/bash
# Пакеты (event_up, …) ChirpStack пишет только через PostgreSQL-интеграцию.
# У интеграции свой Diesel и своя __diesel_schema_migrations — в ту же database,
# что и ядро, класть нельзя (официально и по форуму). Поэтому вторая database
# на ЭТОМ ЖЕ Timescale: данные не копируем MQTT→SQL, ChirpStack сам пишет сюда.
set -euo pipefail

psql -v ON_ERROR_STOP=1 -v role_password="$EVENTS_DB_PASSWORD" --username "$POSTGRES_USER" --dbname="$POSTGRES_DB" <<-EOSQL
    create role chirpstack_as with login password :'role_password';
    create database chirpstack_as with owner chirpstack_as;
EOSQL

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname="chirpstack_as" <<-EOSQL
    create extension if not exists hstore;
    grant all on schema public to chirpstack_as;
EOSQL

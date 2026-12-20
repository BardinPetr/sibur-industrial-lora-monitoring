#!/bin/bash
# Схема команды (transform_service) на том же сервере, что ChirpStack.
# DDL не копируем: файл монтируется из ../transform_service/service/schema.sql
set -euo pipefail
SCHEMA=/telemetry-schema.sql
if [ ! -f "$SCHEMA" ]; then
  echo "004-telemetry: нет $SCHEMA, пропуск"
  exit 0
fi

psql -v ON_ERROR_STOP=1 -v role_password="$TELEMETRY_DB_PASSWORD" --username "$POSTGRES_USER" --dbname="$POSTGRES_DB" <<-EOSQL
    create extension if not exists btree_gist;
    create role telemetry with login password :'role_password';
    grant connect on database chirpstack to telemetry;
EOSQL

# SET LOCAL в schema.sql работает только в транзакции
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname="$POSTGRES_DB" -1 -f "$SCHEMA"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname="$POSTGRES_DB" <<-'EOSQL'
    alter schema telemetry owner to telemetry;
    grant usage on schema telemetry to telemetry;
    grant create on database chirpstack to telemetry;
    grant all on all tables in schema telemetry to telemetry;
    grant all on all sequences in schema telemetry to telemetry;
    grant all on all functions in schema telemetry to telemetry;
    -- формы "on all types in schema" в PostgreSQL нет, выдаём usage на каждый enum.
    -- heredoc закавычен: внутри $$ dollar-quoting, иначе shell подставит PID.
    do $$ declare r record; begin
      for r in select typname from pg_type ty join pg_namespace ns on ns.oid = ty.typnamespace
               where ns.nspname = 'telemetry' and ty.typtype = 'e' loop
        execute format('grant usage on type telemetry.%I to telemetry', r.typname);
      end loop;
    end $$;
    -- schema.sql применялся от postgres, а seed-demo под ролью telemetry делает ALTER TABLE
    do $$ declare r record; begin
      for r in select tablename from pg_tables where schemaname = 'telemetry' loop
        execute format('alter table telemetry.%I owner to telemetry', r.tablename);
      end loop;
      for r in select sequencename from pg_sequences where schemaname = 'telemetry' loop
        execute format('alter sequence telemetry.%I owner to telemetry', r.sequencename);
      end loop;
      for r in select p.oid::regprocedure as sig from pg_proc p join pg_namespace n on n.oid = p.pronamespace
               where n.nspname = 'telemetry' loop
        execute format('alter function %s owner to telemetry', r.sig);
      end loop;
    end $$;
    alter default privileges in schema telemetry grant all on tables to telemetry;
    alter default privileges in schema telemetry grant all on sequences to telemetry;
    revoke all on schema telemetry from public;
    revoke all on schema telemetry from chirpstack;
EOSQL

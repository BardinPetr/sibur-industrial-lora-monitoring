#!/bin/bash
# Расширения в основной БД. ChirpStack сюда подключается уже не суперпользователем.
set -euo pipefail

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname="$POSTGRES_DB" <<-EOSQL
    create extension if not exists timescaledb cascade;
    create extension if not exists pg_trgm;
    create extension if not exists hstore;
EOSQL

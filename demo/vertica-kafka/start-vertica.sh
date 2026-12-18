#!/bin/bash
set -eu
cd /tmp
bin=/opt/vertica/bin
node=v_demo_node0001
if [ ! -d catalog ]; then
    mkdir -p data
    "$bin/bootstrap-catalog" -D /tmp/catalog -C demo -n "$node" -S /tmp/data \
        -U dbadmin -A password -a "$VSQL_PASSWORD" -H 127.0.0.1 -T \
        -L /opt/vertica/config/licensing/vertica_community_edition.license.key
fi

"$bin/vertica" -D /tmp/catalog -C demo -n "$node" -h 127.0.0.1
sql=("$bin/vsql" -U dbadmin -d demo -v ON_ERROR_STOP=1)
until "${sql[@]}" -c "SELECT 1" >/dev/null 2>&1; do sleep 1; done
if [ ! -f initialized ]; then
    "${sql[@]}" -f /init.sql
    touch initialized
fi

# Сервер Vertica работает в фоне.
read -r pid < catalog/vertica.pid
trap '"${sql[@]}" -c "SELECT SHUTDOWN(true)"; wait' TERM INT
tail --pid="$pid" -f /dev/null &
wait

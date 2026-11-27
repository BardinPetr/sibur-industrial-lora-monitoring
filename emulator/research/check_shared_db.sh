#!/usr/bin/env bash
# Две проверки тимлида: ChirpStack не снёс sibur; мы читаем его таблицы (и event_up).
set -euo pipefail
cd "$(dirname "$0")/.."

PSQL=(docker compose exec -T postgres psql -v ON_ERROR_STOP=1)

echo "== schema sibur цела (роль chirpstack не должна сюда писать) =="
"${PSQL[@]}" -U postgres -d chirpstack -c "select count(*) as productions from sibur.productions;"
"${PSQL[@]}" -U postgres -d chirpstack -c "select count(*) as seed_measurements from sibur.measurements;"

echo "== ChirpStack public.device (после provision) =="
"${PSQL[@]}" -U postgres -d chirpstack -c \
  "select encode(dev_eui,'hex') as dev_eui, name, last_seen_at from public.device order by name;"

echo "== JOIN sibur.instances ↔ public.device =="
"${PSQL[@]}" -U sibur -d chirpstack -c \
  "select i.name, encode(i.dev_eui,'hex') as dev_eui, d.name as cs_name, d.last_seen_at
   from sibur.instances i
   left join public.device d on d.dev_eui = i.dev_eui
   order by i.name;"

echo "== пакеты в chirpstack_as.event_up (после uplink) =="
if ! "${PSQL[@]}" -U chirpstack_as -d chirpstack_as -c "select count(*) as event_up_rows from event_up;" 2>/dev/null; then
  echo "(таблицы ещё нет — подними ChirpStack)"
else
  "${PSQL[@]}" -U chirpstack_as -d chirpstack_as -c \
    "select trim(dev_eui) as dev_eui, f_port, time from event_up order by time desc limit 5;"
fi

echo "== права: chirpstack не видит запись в sibur =="
if docker compose exec -T postgres \
    psql -U chirpstack -d chirpstack -c "insert into sibur.productions(name) values ('взлом')" \
    >/dev/null 2>&1; then
  echo "FAIL: роль chirpstack смогла писать в sibur"
  exit 1
fi
echo "OK: insert от chirpstack в sibur отклонён"

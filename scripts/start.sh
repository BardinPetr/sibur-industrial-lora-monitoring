#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
fail() { echo "$*" >&2; exit 1; }
[[ $# == 0 || ( $# == 1 && $1 == --check ) ]] || fail 'Использование: ./start.sh [--check]'
[[ -s .env ]] || fail 'Сначала выполните ./install.sh с IPv4 этого сервера в сети БС.'
if grep -q '_PASSWORD=GENERATE_ON_INSTALL$' .env; then
  fail 'В .env остались пустые шаблоны паролей. Используйте .env, созданный установщиком.'
fi

# An exported variable from another project must not redirect this installation.
while IFS='=' read -r key _; do
  if [[ $key =~ ^[A-Z][A-Z0-9_]+$ ]]; then unset "$key"; fi
done < env.example
unset CHIRPSTACK_TOKEN SCADA_MQTT_QOS SCADA_METADATA_REFRESH_INTERVAL VERTICA_METADATA_REFRESH_INTERVAL
compose=(docker compose --env-file .env -f docker-compose.yml)
"${compose[@]}" config -q
# Let Compose parse the file including quotes. Never execute .env or print credentials.
settings=$("${compose[@]}" config --environment | grep -E '^(MQTT_TLS_BIND|MQTT_TLS_PORT|MQTT_SERVER_NAME|COMPOSE_PROFILES|SCADA_MQTT_HOST|SCADA_MQTT_PORT|SCADA_TOPIC_TEMPLATE|SCADA_MQTT_TLS|SCADA_MQTT_CA_FILE|SCADA_MQTT_CLIENT_ID|VERTICA_KAFKA_BOOTSTRAP|VERTICA_KAFKA_TOPIC|MEASUREMENT_MAX_AGE_SECONDS|PULT_PORT)=')
while IFS='=' read -r key value; do printf -v "$key" '%s' "$value"; done <<< "$settings"

port_ok() { [[ $1 =~ ^[0-9]{1,5}$ ]] && (( 10#$1 > 0 && 10#$1 <= 65535 )); }
ip -o -4 addr show | awk -v ip="$MQTT_TLS_BIND" 'split($4,a,"/") && a[1]==ip {found=1} END {exit !found}' ||
  fail 'MQTT_TLS_BIND должен совпадать с IPv4 сервера. Проверьте ip -br -4 addr.'
port_ok "$MQTT_TLS_PORT" || fail 'Укажите MQTT_TLS_PORT от 1 до 65535.'
[[ $MQTT_SERVER_NAME =~ ^[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}$ ]] || fail 'Проверьте MQTT_SERVER_NAME. Нужен IP или имя без порта.'
echo "Вход БС — MQTT с сертификатами, $MQTT_TLS_BIND:$MQTT_TLS_PORT, имя в сертификате $MQTT_SERVER_NAME"
case "${COMPOSE_PROFILES:-}" in
  ''|scada|vertica|scada,vertica|vertica,scada) ;;
  *) fail 'В COMPOSE_PROFILES допустимы scada, vertica, scada,vertica или пустая строка.' ;;
esac
[[ $MEASUREMENT_MAX_AGE_SECONDS =~ ^[1-9][0-9]*$ ]] || fail 'Задайте MEASUREMENT_MAX_AGE_SECONDS в секундах.'
disabled=()
if [[ $COMPOSE_PROFILES == *scada* ]]; then
  [[ $SCADA_MQTT_HOST =~ ^[a-zA-Z0-9.-]+$ ]] || fail 'Укажите SCADA_MQTT_HOST без протокола и порта.'
  port_ok "$SCADA_MQTT_PORT" || fail 'Укажите SCADA_MQTT_PORT от 1 до 65535.'
  [[ $SCADA_MQTT_TLS == 1 || $SCADA_MQTT_TLS == 0 ]] || fail 'Укажите SCADA_MQTT_TLS (1 или 0).'
  [[ $SCADA_TOPIC_TEMPLATE == *'{cabinet}'* ]] || fail 'В SCADA_TOPIC_TEMPLATE нужен шаблон с {cabinet}.'
  [[ -n $SCADA_MQTT_CLIENT_ID ]] || fail 'Задайте уникальное имя SCADA_MQTT_CLIENT_ID.'
  if [[ -n $SCADA_MQTT_CA_FILE ]]; then
    [[ $SCADA_MQTT_TLS == 1 && $SCADA_MQTT_CA_FILE == /ca/ca.pem && -s config/scada/ca.pem ]] ||
      fail 'Для своего центра сертификации нужны TLS=1, файл config/scada/ca.pem и SCADA_MQTT_CA_FILE=/ca/ca.pem.'
  fi
  echo "SCADA — MQTT $SCADA_MQTT_HOST:$SCADA_MQTT_PORT, TLS=$SCADA_MQTT_TLS, тема $SCADA_TOPIC_TEMPLATE"
else
  disabled+=(scada-publisher)
  echo 'SCADA — отправка выключена'
fi
if [[ $COMPOSE_PROFILES == *vertica* ]]; then
  [[ $VERTICA_KAFKA_BOOTSTRAP =~ ^[a-zA-Z0-9.-]+:[0-9]+(,[a-zA-Z0-9.-]+:[0-9]+)*$ ]] ||
    fail 'Укажите VERTICA_KAFKA_BOOTSTRAP в формате имя:порт,имя:порт.'
  IFS=, read -ra brokers <<< "$VERTICA_KAFKA_BOOTSTRAP"
  for broker in "${brokers[@]}"; do
    port_ok "${broker##*:}" || fail 'Проверьте номера портов в VERTICA_KAFKA_BOOTSTRAP.'
  done
  [[ $VERTICA_KAFKA_TOPIC =~ ^[a-zA-Z0-9._-]+$ ]] || fail 'Укажите VERTICA_KAFKA_TOPIC.'
  echo "Озеро — Kafka $VERTICA_KAFKA_BOOTSTRAP, топик $VERTICA_KAFKA_TOPIC"
else
  disabled+=(vertica-publisher)
  echo 'Озеро — отправка выключена'
fi
if [[ ${1:-} == --check ]]; then
  echo 'Настройки проверены. Контейнеры не запускались, соединения с получателями не проверялись.'
  exit 0
fi

# Compose compares bind mount path strings. After replacing data/ the same
# path can point to a different directory while a running service keeps the old one.
check_mounts() {
  local id mounts source target current mounted
  for id in "$@"; do
    mounts=$(docker inspect --format '{{range .Mounts}}{{if eq .Type "bind"}}{{printf "%s\t%s\n" .Source .Destination}}{{end}}{{end}}' "$id")
    while IFS=$'\t' read -r source target; do
      [[ $source == "$PWD/data/"* ]] || continue
      # Some images use the bind itself as WORKDIR. It may no longer exist.
      current=$(stat -Lc '%d:%i' "$source" 2>/dev/null || true)
      mounted=$(docker exec -w / "$id" stat -Lc '%d:%i' "$target" 2>/dev/null || true)
      if [[ -z $current || ( -n $mounted && $mounted != "$current" ) ]]; then
        echo "Каталог ${source#"$PWD/"} заменён. Пересоздаю контейнеры с текущими каталогами."
        recreate=(--force-recreate)
        return
      fi
    done <<< "$mounts"
  done
}

# Compose leaves old profiled services running when a profile is disabled.
if (( ${#disabled[@]} )); then
  "${compose[@]}" --profile '*' stop "${disabled[@]}"
fi
recreate=()
running=$("${compose[@]}" ps --status running -q)
if [[ -n $running ]]; then
  mapfile -t ids <<< "$running"
  check_mounts "${ids[@]}"
fi
"${compose[@]}" up -d "${recreate[@]}" --no-build --pull never --wait --wait-timeout 180
"${compose[@]}" ps -a
echo "Сервер запущен. Проверка на сервере — curl -fsS http://127.0.0.1:$PULT_PORT/api/health"

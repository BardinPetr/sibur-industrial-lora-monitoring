#!/usr/bin/env bash
# Один раз на новую поставку. Повторная установка сохраняет .env и data/.
set -euo pipefail
umask 077
cd "$(dirname "$0")"
fail() { echo "$*" >&2; exit 1; }

if [[ -f .env ]]; then
  [[ $# -le 2 ]] || fail 'Использование: ./install.sh [IPv4 [DNS]]'
  if (( $# >= 1 )); then grep -Fxq "MQTT_TLS_BIND=$1" .env || fail 'Проверьте MQTT_TLS_BIND в .env.'; fi
  if (( $# == 2 )); then grep -Fxq "MQTT_SERVER_NAME=$2" .env || fail 'Проверьте MQTT_SERVER_NAME в .env.'; fi
  echo 'Сохраняю существующий .env.'
else
  [[ ! -d data || -z $(find data -mindepth 1 -maxdepth 1 -print -quit) ]] ||
    fail 'В data/ есть данные. Восстановите .env из резервной копии этой установки.'
  [[ $# == 1 || $# == 2 ]] || fail 'Укажите IPv4 сервера в сети БС и при необходимости DNS. Пример: ./install.sh 10.42.0.15'
  address=$1
  host=${2:-$address}
  ip -o -4 addr show | awk -v ip="$address" 'split($4,a,"/") && a[1]==ip {found=1} END {exit !found}' ||
    fail "Адрес $address не назначен этому серверу. Проверьте ip -br -4 addr."
  [[ $host =~ ^[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}$ ]] || fail 'Укажите имя сервера без протокола и порта.'
fi

sha256sum -c SHA256SUMS --quiet
# Файлы должны читаться службами и после распаковки с umask 077.
chmod a+rx config/postgresql/initdb config/postgresql/initdb/*.sh config/mosquitto
chmod a+r config/mosquitto/{acl,mosquitto.conf} transform_service/service/schema.sql
docker load -i images.tar
while read -r tag id; do
  [[ $(docker image inspect --format '{{.Id}}' "$tag") == "$id" ]] || fail "Образ не совпадает с поставкой: $tag"
done < images.txt

mkdir -p data config/scada
if [[ ! -e .env ]]; then
  # У разных установок имя каталога одинаковое. Разделяем их проекты в Docker.
  secret() { od -An -N "$1" -tx1 /dev/urandom | tr -d ' \n'; }
  tmp=$(mktemp .env.XXXXXX)
  trap 'rm -f "$tmp"' EXIT
  echo "COMPOSE_PROJECT_NAME=sibur-core-$(secret 6)" > "$tmp"
  sed -f - .env.example >> "$tmp" <<EOF
s/^MQTT_TLS_BIND=.*/MQTT_TLS_BIND=$address/
s/^MQTT_SERVER_NAME=.*/MQTT_SERVER_NAME=$host/
s/^POSTGRES_PASSWORD=$/POSTGRES_PASSWORD=$(secret 24)/
s/^CHIRPSTACK_DB_PASSWORD=$/CHIRPSTACK_DB_PASSWORD=$(secret 24)/
s/^EVENTS_DB_PASSWORD=$/EVENTS_DB_PASSWORD=$(secret 24)/
s/^TELEMETRY_DB_PASSWORD=$/TELEMETRY_DB_PASSWORD=$(secret 24)/
EOF
  ln "$tmp" .env
  echo 'Создан .env. Отправка показаний отключена.'
fi
echo 'Образы загружены. Проверьте .env и выполните ./start.sh.'

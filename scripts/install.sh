#!/usr/bin/env bash
# Установка сервера из архива без доступа в интернет.
set -euo pipefail
cd "$(dirname "$0")"
umask 077
if (( $# )); then
  echo 'Запустите ./install.sh без аргументов. Адрес сервера задайте в .env.' >&2
  exit 2
fi
if [[ ! -f .env && -d data && -n $(find data -mindepth 1 -maxdepth 1 -print -quit) ]]; then
  echo 'В data/ есть данные. Восстановите .env из резервной копии этой установки.' >&2
  exit 1
fi

sha256sum -c SHA256SUMS --quiet
# Конфигурацию читают разные пользователи внутри контейнеров.
chmod a+rx config/postgresql/initdb config/postgresql/initdb/*.sh config/mosquitto
chmod a+r config/mosquitto/{acl,mosquitto.conf} transform_service/service/schema.sql
docker image load -i images.tar
while read -r tag id; do
  if [[ $(docker image inspect --format '{{.Id}}' "$tag") != "$id" ]]; then
    echo "Образ не совпадает с поставкой: $tag" >&2
    exit 1
  fi
done < images.txt

mkdir -p data config/scada
if [[ -f .env ]]; then
  echo 'Образы загружены. Настройки .env сохранены.'
  exit 0
fi

# Пароли БД и уникальное имя установки создаются один раз.
secret() { od -An -N "$1" -tx1 /dev/urandom | tr -d ' \n'; }
tmp=$(mktemp .env.XXXXXX)
trap 'rm -f "$tmp"' EXIT
sed -f - .env.example > "$tmp" <<SETTINGS
s/^COMPOSE_PROJECT_NAME=$/COMPOSE_PROJECT_NAME=sibur-core-$(secret 6)/
s/^POSTGRES_PASSWORD=$/POSTGRES_PASSWORD=$(secret 24)/
s/^CHIRPSTACK_DB_PASSWORD=$/CHIRPSTACK_DB_PASSWORD=$(secret 24)/
s/^EVENTS_DB_PASSWORD=$/EVENTS_DB_PASSWORD=$(secret 24)/
s/^TELEMETRY_DB_PASSWORD=$/TELEMETRY_DB_PASSWORD=$(secret 24)/
s/^MQTT_TLS_BIND=.*/MQTT_TLS_BIND=/
s/^MQTT_SERVER_NAME=.*/MQTT_SERVER_NAME=/
SETTINGS
ln "$tmp" .env
echo 'Образы загружены. Заполните MQTT_TLS_BIND и MQTT_SERVER_NAME в .env.'

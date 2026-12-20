#!/usr/bin/env bash
# First installation on the target Linux host. Never reads the build machine's .env.
set -euo pipefail
umask 077
cd "$(dirname "$0")"
fail() { echo "$*" >&2; exit 1; }

if [[ -f .env ]]; then
  # Repeating the original install command must not rotate credentials.
  if (( $# > 2 )) || { (( $# >= 1 )) && ! grep -Fxq "MQTT_TLS_BIND=$1" .env; } ||
     { (( $# == 2 )) && ! grep -Fxq "MQTT_SERVER_NAME=$2" .env; }; then
    fail 'В .env уже указан другой адрес. Проверьте MQTT_TLS_BIND и MQTT_SERVER_NAME или повторите ./install.sh без аргументов.'
  fi
  echo 'Сохраняю существующий .env.'
else
  if [[ -d data ]] && [[ -n $(find data -mindepth 1 -maxdepth 1 -print -quit) ]]; then
    fail 'В этой папке есть data/ с данными, но нет .env с паролями. Восстановите .env из копии или распакуйте новую установку в пустую папку.'
  fi
  [[ $# == 1 || $# == 2 ]] || fail 'Укажите IPv4 этого сервера в сети БС и при необходимости его DNS-имя. Пример: ./install.sh 10.42.0.15'
  bind=$1
  name=${2:-$bind}
  [[ $bind =~ ^[0-9]+(\.[0-9]+){3}$ ]] || fail 'Укажите IPv4 сервера без маски и порта.'
  ip -o -4 addr show | awk -v ip="$bind" 'split($4,a,"/") && a[1]==ip {found=1} END {exit !found}' ||
    fail "Адрес $bind не назначен этому серверу. Проверьте адреса командой ip -br -4 addr."
  [[ "$name" =~ ^[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}$ ]] ||
    fail 'Вторым аргументом укажите имя сервера без протокола и порта.'
fi

docker compose version
docker compose config --help | grep -q -- '--environment' || fail 'Обновите Docker Compose. Нужна поддержка config --environment.'
docker compose up --help | grep -q -- '--wait-timeout' || fail 'Обновите Docker Compose. Нужна поддержка up --wait-timeout.'
sha256sum -c SHA256SUMS --quiet
# tar honours the user's umask. Only the shipped, non-secret files below
# need to be readable by the service accounts inside the containers.
chmod a+rx config/postgresql/initdb config/postgresql/initdb/00{1-extensions,2-roles,3-chirpstack_as,4-telemetry}.sh
chmod a+rx config/mosquitto
chmod a+r config/mosquitto/{acl,mosquitto.conf} transform_service/service/schema.sql
docker load -i images.tar
while read -r tag id; do
  [[ "$(docker image inspect "$tag" --format '{{.Id}}')" == "$id" ]] ||
    fail "Образ не совпадает с поставкой: $tag"
done < images.txt

mkdir -p data config/scada
if [[ ! -e .env ]]; then
  tmp=$(mktemp .env.XXXXXX)
  trap 'rm -f "$tmp"' EXIT
  while IFS= read -r line; do
    case "$line" in
      MQTT_TLS_BIND=*) printf 'MQTT_TLS_BIND=%s\n' "$bind" ;;
      MQTT_SERVER_NAME=*) printf 'MQTT_SERVER_NAME=%s\n' "$name" ;;
      COMPOSE_PROJECT_NAME=*) printf 'COMPOSE_PROJECT_NAME=sibur-core-%s\n' "$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n')" ;;
      *_PASSWORD=GENERATE_ON_INSTALL)
        value=$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')
        printf '%s=%s\n' "${line%%=*}" "$value" ;;
      *) printf '%s\n' "$line" ;;
    esac
  done < env.example > "$tmp"
  ln "$tmp" .env
  echo 'Создан .env. Отправка показаний отключена. При необходимости заполните раздел «ПЛОЩАДКА».'
fi
echo "Данные сервера — $PWD/data/"
echo 'Образы загружены. Проверка настроек без запуска — ./start.sh --check. Запуск — ./start.sh'

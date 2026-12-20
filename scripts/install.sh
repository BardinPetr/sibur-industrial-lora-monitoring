#!/usr/bin/env bash
# First installation on the target Linux host. Never reads the build machine's .env.
set -euo pipefail
umask 077
cd "$(dirname "$0")"
fail() { echo "$*" >&2; exit 1; }

if [[ -f .env ]]; then
  [[ $# == 0 ]] || fail 'Уже есть .env. Для повторной загрузки образов выполните ./install.sh без аргументов. Адрес меняйте в .env.'
  echo 'Сохраняю существующий .env.'
else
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
if [[ ! -f .env ]]; then
  volumes=$(docker volume ls -q)
  while IFS='=' read -r key value; do
    case "$key" in
      *_VOLUME)
        if grep -Fxq "$value" <<< "$volumes"; then
          fail "Уже есть том $value. Для существующей установки восстановите её .env и secrets. Данные не изменены."
        fi ;;
    esac
  done < env.example
fi
docker load -i images.tar
while read -r tag id; do
  [[ "$(docker image inspect "$tag" --format '{{.Id}}')" == "$id" ]] ||
    fail "Образ не совпадает с поставкой: $tag"
done < images.txt

mkdir -p secrets config/scada
if [[ ! -e .env ]]; then
  tmp=$(mktemp .env.XXXXXX)
  trap 'rm -f "$tmp"' EXIT
  while IFS= read -r line; do
    case "$line" in
      MQTT_TLS_BIND=*) printf 'MQTT_TLS_BIND=%s\n' "$bind" ;;
      MQTT_SERVER_NAME=*) printf 'MQTT_SERVER_NAME=%s\n' "$name" ;;
      *_PASSWORD=GENERATE_ON_INSTALL)
        value=$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')
        printf '%s=%s\n' "${line%%=*}" "$value" ;;
      *) printf '%s\n' "$line" ;;
    esac
  done < env.example > "$tmp"
  ln "$tmp" .env
  echo 'Создан .env. Отправка показаний отключена. При необходимости заполните раздел «ПЛОЩАДКА».'
fi
echo 'Образы загружены. Проверка настроек без запуска — ./start.sh --check. Запуск — ./start.sh'

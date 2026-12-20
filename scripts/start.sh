#!/usr/bin/env bash
# Запуск уже установленной поставки. Образы и .env готовит install.sh.
set -euo pipefail
cd "$(dirname "$0")"
[[ -s .env ]] || { echo 'Сначала выполните ./install.sh с IPv4 сервера в сети БС.' >&2; exit 1; }
[[ $# == 0 || ( $# == 1 && $1 == --check ) ]] || { echo 'Использование: ./start.sh [--check]' >&2; exit 2; }

# Compose проверяет конфигурацию и выбирает службы для активных профилей.
services=$(docker compose config --services)
if [[ ${1:-} == --check ]]; then
  echo 'Включённые службы:'
  echo "$services"
  exit 0
fi

# При выключении профиля Compose оставляет прежнего отправителя запущенным.
for service in scada-publisher vertica-publisher; do
  if ! grep -Fxq "$service" <<< "$services"; then
    docker compose --profile '*' stop "$service"
  fi
done

# После подмены data/ работающий контейнер может всё ещё видеть старый каталог.
# Сравниваем устройство и inode. Штатный повторный запуск не прерывает работу БД.
recreate=()
for id in $(docker compose ps --status running -q); do
  mounts=$(docker inspect --format '{{range .Mounts}}{{printf "%s\t%s\n" .Source .Destination}}{{end}}' "$id")
  while IFS=$'\t' read -r source target; do
    [[ $source == "$PWD/data/"* ]] || continue
    current=$(stat -Lc '%d:%i' "$source" 2>/dev/null || true)
    mounted=$(docker exec -w / "$id" stat -Lc '%d:%i' "$target" 2>/dev/null || true)
    if [[ -z $current || ( -n $mounted && $mounted != "$current" ) ]]; then
      echo "Каталог $source заменён. Подключаю текущие данные."
      recreate=(--force-recreate)
      break 2
    fi
  done <<< "$mounts"
done

docker compose up -d "${recreate[@]}" --no-build --pull never --wait --wait-timeout 180
docker compose ps -a

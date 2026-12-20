#!/usr/bin/env bash
set -euo pipefail
if [[ $# != 1 || ! -f $1 || ! -s $1 || ! -r $1 ]]; then
  echo 'Укажите файл с ключом OpenRouter в первой строке. Пример запуска ./start.sh /путь/lm_key.txt' >&2
  exit 2
fi
MAP_KEY_FILE=$(realpath -- "$1")
MAP_USER="$(id -u):$(id -g)"
export MAP_KEY_FILE MAP_USER
cd "$(dirname "$0")"
if [[ -f image.tar ]]; then
  docker image load -i image.tar
else
  docker build -t sibur-map:local -f Dockerfile ..
fi
docker compose up -d --wait --no-build --pull never --wait-timeout 60
echo "Откройте http://127.0.0.1:${MAP_WEB_PORT:-18082}/"

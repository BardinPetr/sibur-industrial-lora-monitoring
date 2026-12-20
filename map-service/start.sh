#!/usr/bin/env bash
set -euo pipefail
if (( $# )); then
  echo 'Запустите ./start.sh без аргументов. Задайте LLM_API_URL, LLM_MODEL и LLM_API_KEY в окружении или в .env рядом с compose.yaml.' >&2
  exit 2
fi
cd "$(dirname "$0")"
docker compose config -q
if [[ -f image.tar ]]; then
  docker image load -i image.tar
else
  docker build -t sibur-map:local -f Dockerfile ..
fi
docker compose up -d --wait --no-build --pull never --wait-timeout 60
echo "Откройте http://$(docker compose port recognize 18082)/"

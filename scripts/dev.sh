#!/usr/bin/env bash
# Start a source checkout. Never read or replace settings from an installed bundle.
set -euo pipefail
cd "$(dirname "$0")/.."
# Ignore exported deployment settings, including the project name and recipients.
while IFS='=' read -r key _; do
  if [[ $key =~ ^[A-Z][A-Z0-9_]+$ ]]; then unset "$key"; fi
done < scripts/env.example
unset COMPOSE_FILE COMPOSE_ENV_FILES
if [[ ! -e .env ]]; then
  if [[ -d data && -n $(find data -mindepth 1 -print -quit) ]]; then
    echo 'В data/ есть данные. Восстановите .env этой копии проекта.' >&2
    exit 1
  fi
  tmp=$(mktemp .env.XXXXXX)
  trap 'rm -f "$tmp"' EXIT
  while IFS= read -r line; do
    case "$line" in
      COMPOSE_PROJECT_NAME=*) printf 'COMPOSE_PROJECT_NAME=sibur-dev-%s\n' "$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n')" ;;
      *_PASSWORD=GENERATE_ON_INSTALL) printf '%s=%s\n' "${line%%=*}" "$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')" ;;
      *) printf '%s\n' "$line" ;;
    esac
  done < scripts/env.example > "$tmp"
  ln "$tmp" .env
  echo 'Создан .env для локальной разработки. Отправка показаний отключена.'
fi
if grep -q '_PASSWORD=GENERATE_ON_INSTALL$' .env; then
  echo 'Замените GENERATE_ON_INSTALL в .env отдельными паролями.' >&2
  exit 1
fi
# Build shared images before starting the services which refer to their tags.
compose=(docker compose --env-file .env -f docker-compose.yml)
"${compose[@]}" build pult worker
"${compose[@]}" up -d --no-build --wait --wait-timeout 180
echo "Пульт — http://$("${compose[@]}" port pult 8080)/"

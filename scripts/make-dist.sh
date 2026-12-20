#!/usr/bin/env bash
# Собрать автономный комплект сервера. Рабочий .env в поставку не входит.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 022
version=$(date +%Y%m%d-%H%M%S)
release="dist/sibur-core-$version"
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
dest="$stage/sibur-core"
mkdir -p "$dest/config"/{chirpstack,mosquitto,postgresql/initdb,scada} "$dest/transform_service/service"

# В комплекте один Compose с фиксированными тегами. Сборка остаётся в репозитории.
sed -e "s/sibur-pult:local/sibur-pult:$version/" \
    -e "s/sibur-transform:local/sibur-transform:$version/" docker-compose.yml > "$dest/docker-compose.yml"

# Compose проверяет наличие паролей даже для build. Эти значения не попадают в образы.
export POSTGRES_PASSWORD=unused CHIRPSTACK_DB_PASSWORD=unused EVENTS_DB_PASSWORD=unused TELEMETRY_DB_PASSWORD=unused
compose=(docker compose --env-file .env.example --project-directory . -f "$dest/docker-compose.yml" --profile '*')
pull=missing
build=()
case "$*" in
  --refresh) pull=always; build=(--pull) ;;
  "") ;;
  *) echo "Usage: $0 [--refresh]" >&2; exit 2 ;;
esac
"${compose[@]}" pull --policy "$pull" postgres redis mosquitto chirpstack chirpstack-rest-api
"${compose[@]}" -f docker-compose.override.yml build "${build[@]}" pult worker

# Сохранить только образы, перечисленные в Compose поставки.
"${compose[@]}" config --images | sort -u > "$stage/images"
mapfile -t images < "$stage/images"
for image in "${images[@]}"; do
  [[ $(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$image") == linux/amd64 ]] || {
    echo "Нужен образ для linux/amd64: $image" >&2
    exit 1
  }
  printf '%s %s\n' "$image" "$(docker image inspect --format '{{.Id}}' "$image")"
done > "$dest/images.txt"
docker image save -o "$dest/images.tar" "${images[@]}"

cp config/chirpstack/{chirpstack,region_ru864}.toml "$dest/config/chirpstack/"
cp config/mosquitto/{acl,mosquitto.conf} "$dest/config/mosquitto/"
cp config/postgresql/initdb/00{1-extensions,2-roles,3-chirpstack_as,4-telemetry}.sh "$dest/config/postgresql/initdb/"
cp transform_service/service/schema.sql "$dest/transform_service/service/"
cp scripts/{install,start,issue-gateway}.sh DEPLOY.md .env.example "$dest/"
(cd "$dest" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS)

mkdir -p "$release"
tar -C "$stage" -cf - sibur-core | gzip -1 > "$release/sibur-core.tar.gz"
cp "$dest/DEPLOY.md" "$release/"
(cd "$release" && sha256sum sibur-core.tar.gz > sibur-core.tar.gz.sha256)
echo "Передайте на площадку каталог $release целиком."

#!/usr/bin/env bash
# Online build machine. Keep working .env, credentials, data and demo projects out of the bundle.
set -euo pipefail
umask 022
cd "$(dirname "$0")/.."
case "$*" in
  "") policy=missing; build=() ;;
  --refresh) policy=always; build=(--pull) ;;
  *) echo "Usage: $0 [--refresh]" >&2; exit 2 ;;
esac
[[ $(docker info --format '{{.OSType}}/{{.Architecture}}') =~ ^linux/(x86_64|amd64)$ ]] || {
  echo 'Для этой поставки нужен Docker Engine на Linux x86-64.' >&2
  exit 1
}
mkdir -p dist
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
version=$(date +%Y%m%d-%H%M%S)
release="dist/sibur-core-$version"
dest="$stage/sibur-core"
mkdir -p "$dest/transform_service/service" "$dest/config/scada"
# A new delivery must not replace the :local images of a different installation.
sed -E "s|^(  image: sibur-[a-z]+):local$|\\1:$version|" docker-compose.yml > "$stage/build.yml"
compose=(docker compose --project-directory "$PWD" --env-file scripts/env.example -f "$stage/build.yml" --profile '*')
"${compose[@]}" config -q
"${compose[@]}" pull --policy "$policy" postgres redis mosquitto chirpstack chirpstack-rest-api
"${compose[@]}" build "${build[@]}" worker pult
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

# Exclude source builds and the local demo host alias. Keep site variables unexpanded.
sed -e '/^    build: /d' -e '/^    extra_hosts: .*host.docker.internal:host-gateway/d' "$stage/build.yml" > "$dest/docker-compose.yml"
mkdir -p "$dest/config"/{chirpstack,mosquitto,postgresql/initdb}
cp config/chirpstack/{chirpstack,region_ru864}.toml "$dest/config/chirpstack/"
cp config/mosquitto/{acl,mosquitto.conf} "$dest/config/mosquitto/"
cp config/postgresql/initdb/00{1-extensions,2-roles,3-chirpstack_as,4-telemetry}.sh "$dest/config/postgresql/initdb/"
cp transform_service/service/schema.sql "$dest/transform_service/service/"
cp scripts/{install,start,issue-gateway}.sh "$dest/"
cp DEPLOY.md "$dest/"
cp scripts/env.example "$dest/env.example"
(
  cd "$dest"
  docker compose --env-file env.example -f docker-compose.yml --profile '*' config --images | sort -u | diff -u "$stage/images" -
  find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS
)
mkdir "$release"
tar -C "$stage" -cf - sibur-core | gzip -1 > "$release/sibur-core.tar.gz"
cp "$dest/DEPLOY.md" "$release/"
(cd "$release" && sha256sum sibur-core.tar.gz > sibur-core.tar.gz.sha256)
echo "Передайте на площадку каталог $release целиком."
ls -lh "$release"

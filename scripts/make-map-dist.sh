#!/usr/bin/env bash
# Сборка распознавания карт. Токен провайдера не требуется.
set -euo pipefail
cd "$(dirname "$0")/.."
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
version=$(date +%Y%m%d-%H%M%S)
image="sibur-map:$version"
dest="$stage/sibur-map"
release="dist/sibur-map-$version"
mkdir -p "$dest" "$release"
docker build -t "$image" -f map-service/Dockerfile .
docker image save -o "$dest/image.tar" "$image"
sed -e '/# dev-only$/d' -e "s/sibur-map:local/$image/" map-service/compose.yaml > "$dest/compose.yaml"
cp DEPLOY.md scripts/start.sh map-service/.env.example "$dest/"
tar -C "$stage" -czf "$release/sibur-map.tar.gz" sibur-map
cp "$dest/DEPLOY.md" "$release/"
(cd "$release" && sha256sum sibur-map.tar.gz > sibur-map.tar.gz.sha256)
echo "Пакет распознавания для компьютера с интернетом — $release"

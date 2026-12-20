#!/usr/bin/env bash
# Each invocation issues a NEW certificate. Keep the resulting archive private.
set -euo pipefail
umask 077
id=${1:-}
[[ $id =~ ^[0-9a-f]{16}$ ]] || { echo "Usage: $0 <16 lowercase hex Gateway ID> [output.tar.gz]" >&2; exit 2; }
out=${2:-gateway-$id.tar.gz}
here="$(cd "$(dirname "$0")" && pwd)"
[[ -f "$here/docker-compose.yml" ]] || here="$(dirname "$here")"
tmp=$(mktemp "$out.XXXXXX")
trap 'rm -f "$tmp"' EXIT
(cd "$here" && docker compose run --rm --no-deps -T server-init python server_setup.py issue "$id") > "$tmp"
tar tzf "$tmp" >/dev/null
# Avoid overwriting a credential bundle or following a symlink.
ln "$tmp" "$out"
echo "$out"

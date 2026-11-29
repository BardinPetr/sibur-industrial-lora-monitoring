#!/bin/sh
set -eu
apk add --no-cache openssl >/dev/null
exec /bin/sh /pki/gen-certs.sh "$@"

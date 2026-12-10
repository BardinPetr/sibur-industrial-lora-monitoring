#!/bin/sh
# Сборка архива для реальной базовой станции.
#   ./build-bs-archive.sh <GATEWAY_ID> [SERVER_IP]
#
# GATEWAY_ID — EUI шлюза (16 hex-символов, с наклейки/веб-морды БС).
#              На сервере под него выпускается клиентский сертификат (CN = Gateway ID).
# SERVER_IP  — адрес этого сервера, к которому БС пойдёт по MQTT/TLS (:8883).
#              Без аргумента берётся основной IP этого компьютера.
#
# Результат: ~/Downloads/bs-<GATEWAY_ID>.tar.gz — его копируешь на БС и запускаешь install.sh.
set -eu
cd "$(dirname "$0")"

GW="${1:-${GW_ID:-}}"
SRV="${2:-${SERVER_IP:-}}"
if [ -z "$GW" ]; then
  echo "использование: $0 <GATEWAY_ID> [SERVER_IP]"
  exit 1
fi
GW=$(printf '%s' "$GW" | tr 'A-Z' 'a-z' | tr -d ' :')

if [ -z "$SRV" ]; then
  SRV=$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i=1;i<=NF;i++) if ($i=="src") {print $(i+1); exit}}')
fi
[ -n "$SRV" ] || SRV=$(hostname -I 2>/dev/null | awk '{print $1}')
if [ -z "$SRV" ]; then
  echo "не смог определить IP сервера — укажи его вторым аргументом: $0 $GW <SERVER_IP>"
  exit 1
fi

# 1. Сертификат клиента БС: подписывает наш CA (ключ CA остаётся на сервере).
if [ ! -f "../pki/gw-$GW.crt" ]; then
  if command -v openssl >/dev/null; then
    sh ../pki/gen-certs.sh "$GW" >/dev/null
  else
    docker run --rm -v "$(cd ../pki && pwd):/pki" -w /pki alpine:3.21 sh gen-certs.sh "$GW" >/dev/null
  fi
fi
[ -f "../pki/gw-$GW.crt" ] && [ -f "../pki/gw-$GW.key" ] || { echo "сертификат для $GW не создался"; exit 1; }

# 2. Сборка пакета.
STAGE="bs-$GW"
rm -rf "$STAGE"
mkdir -p "$STAGE/certs"
cp ../pki/ca.crt "../pki/gw-$GW.crt" "../pki/gw-$GW.key" "$STAGE/certs/"
cp install.sh README.md docker-compose.yml "$STAGE/"
sed "s|ssl://SERVER_IP:8883|ssl://$SRV:8883|" chirpstack-gateway-bridge.toml > "$STAGE/chirpstack-gateway-bridge.toml"
printf 'GW_ID=%s\nSERVER_IP=%s\nUDP_PORT=1700\n' "$GW" "$SRV" > "$STAGE/.env"
chmod +x "$STAGE/install.sh"

OUT="${HOME:-/root}/Downloads"
mkdir -p "$OUT"
tar -czf "$OUT/$STAGE.tar.gz" "$STAGE"
rm -rf "$STAGE"

echo "✓ архив:      $OUT/$STAGE.tar.gz"
echo "  шлюз (EUI): $GW"
echo "  сервер:     $SRV (mTLS, порт 8883 — проверь, что он открыт/проброшен)"
echo "Дальше: скопировать архив на БС, распаковать, sudo ./install.sh"
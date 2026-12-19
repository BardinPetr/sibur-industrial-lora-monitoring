#!/bin/sh
# Учебный PKI: CA, сертификат брокера, клиентские сертификаты БС.
#   gen-certs.sh                       — CA + брокер + мост + шлюз $GATEWAY_ID (по умолчанию 0102030405060708)
#   gen-certs.sh <GATEWAY_ID> [...]    — ещё сертификаты для других БС
# CN клиентского сертификата = Gateway ID (его же заводишь в веб ChirpStack).
# В контейнере pki (alpine) openssl ставится на ходу; на хосте обычно уже установлен.
set -eu
cd "$(dirname "$0")"
command -v openssl >/dev/null || apk add --no-cache openssl >/dev/null
DAYS=825
DEFAULT_GW="${GATEWAY_ID:-0102030405060708}"

if [ ! -f ca.key ]; then
  openssl req -x509 -newkey rsa:2048 -nodes -keyout ca.key -out ca.crt -days 3650 \
    -subj "/O=LoRaWAN stand/CN=LoRaWAN stand CA"
  echo "CA: ca.crt"
fi

if [ ! -f broker.crt ]; then
  openssl req -newkey rsa:2048 -nodes -keyout broker.key -out broker.csr \
    -subj "/O=LoRaWAN stand/CN=mqtt-broker"
  cat > broker.ext <<EOF
subjectAltName=DNS:localhost,DNS:mosquitto,DNS:host.docker.internal,IP:127.0.0.1
extendedKeyUsage=serverAuth
EOF
  openssl x509 -req -in broker.csr -CA ca.crt -CAkey ca.key -CAcreateserial \
    -out broker.crt -days "$DAYS" -extfile broker.ext
  rm -f broker.csr broker.ext
  echo "брокер: broker.crt"
fi

if [ "$#" -eq 0 ]; then
  set -- "$DEFAULT_GW"
fi

echo "extendedKeyUsage=clientAuth" > client.ext

# Мост в compose: один MQTT-клиент на все БС (Packet Forwarder → UDP 1700).
if [ ! -f bridge.crt ]; then
  openssl req -newkey rsa:2048 -nodes -keyout bridge.key -out bridge.csr \
    -subj "/O=LoRaWAN stand/CN=gateway-bridge"
  openssl x509 -req -in bridge.csr -CA ca.crt -CAkey ca.key -CAcreateserial \
    -out bridge.crt -days "$DAYS" -extfile client.ext
  rm -f bridge.csr
  echo "мост: bridge.crt"
fi

for gw in "$@"; do
  gw=$(echo "$gw" | tr 'A-Z' 'a-z')
  if [ -f "gw-$gw.crt" ]; then
    continue
  fi
  openssl req -newkey rsa:2048 -nodes -keyout "gw-$gw.key" -out "gw-$gw.csr" \
    -subj "/O=LoRaWAN stand/CN=$gw"
  openssl x509 -req -in "gw-$gw.csr" -CA ca.crt -CAkey ca.key -CAcreateserial \
    -out "gw-$gw.crt" -days "$DAYS" -extfile client.ext
  rm -f "gw-$gw.csr"
  echo "БС $gw: gw-$gw.crt"
done
rm -f client.ext

# Имена без ID — для моста/шлюза по умолчанию в docker-compose.
# При выпуске сертификатов для СТОРОННИХ БС (аргументы) дефолтный алиас не трогаем.
case " $* " in
  *" $DEFAULT_GW "*)
    cp "gw-$DEFAULT_GW.crt" gw.crt
    cp "gw-$DEFAULT_GW.key" gw.key
    ;;
esac

# mosquitto (uid 1883) и gateway-bridge (nobody) читают ключи
chmod 644 ./*.key ./*.crt 2>/dev/null || true

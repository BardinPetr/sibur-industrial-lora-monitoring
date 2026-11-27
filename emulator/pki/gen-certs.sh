#!/usr/bin/env bash
# Учебный PKI для стенда: CA, серверный сертификат брокера и клиентские сертификаты БС.
#   ./gen-certs.sh                       — CA + брокер + шлюз 0102030405060708
#   ./gen-certs.sh <GATEWAY_ID> [...]    — выпустить сертификаты для других БС
# CN клиентского сертификата = Gateway ID. Брокер берёт CN как имя пользователя
# (use_identity_as_username), и ACL пускает БС только в её собственные топики.
# В проде CA и ключи живут в корпоративном PKI / Vault, а не в каталоге проекта.
set -euo pipefail
cd "$(dirname "$0")"
DAYS=825

if [ ! -f ca.key ]; then
  openssl req -x509 -newkey rsa:2048 -nodes -keyout ca.key -out ca.crt -days 3650 \
    -subj "/O=LoRaWAN stand/CN=LoRaWAN stand CA" 2>/dev/null
  echo "CA: ca.crt"
fi

if [ ! -f broker.crt ]; then
  openssl req -newkey rsa:2048 -nodes -keyout broker.key -out broker.csr \
    -subj "/O=LoRaWAN stand/CN=mqtt-broker" 2>/dev/null
  openssl x509 -req -in broker.csr -CA ca.crt -CAkey ca.key -CAcreateserial -out broker.crt -days $DAYS \
    -extfile <(printf "subjectAltName=DNS:localhost,DNS:mosquitto,DNS:host.docker.internal,IP:127.0.0.1\nextendedKeyUsage=serverAuth") 2>/dev/null
  rm -f broker.csr
  echo "брокер: broker.crt"
fi

GWS=("$@"); [ ${#GWS[@]} -eq 0 ] && GWS=(0102030405060708)
for gw in "${GWS[@]}"; do
  gw=${gw,,}
  [ -f "gw-$gw.crt" ] && continue
  openssl req -newkey rsa:2048 -nodes -keyout "gw-$gw.key" -out "gw-$gw.csr" \
    -subj "/O=LoRaWAN stand/CN=$gw" 2>/dev/null
  openssl x509 -req -in "gw-$gw.csr" -CA ca.crt -CAkey ca.key -CAcreateserial -out "gw-$gw.crt" -days $DAYS \
    -extfile <(printf "extendedKeyUsage=clientAuth") 2>/dev/null
  rm -f "gw-$gw.csr"
  echo "БС $gw: gw-$gw.crt"
done

# контейнеры mosquitto (uid 1883) и gateway bridge (nobody) должны прочитать ключи — только для стенда
chmod 644 ./*.key

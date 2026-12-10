#!/bin/sh
# Установка моста на базовой станции. Запуск на БС: sudo ./install.sh
# Требуется интернет (тянет образ chirpstack/chirpstack-gateway-bridge:4).
set -eu
cd "$(dirname "$0")"

[ "$(id -u)" = "0" ] || { echo "запускай через sudo: sudo ./install.sh"; exit 1; }
[ -f .env ] || { echo "нет .env — архив повреждён, пересобери на сервере"; exit 1; }
. ./.env

# docker / docker compose
if ! command -v docker >/dev/null 2>&1; then
  echo "docker не найден — устанавливаю (get.docker.com)..."
  curl -fsSL https://get.docker.com | sh
fi
if docker compose version >/dev/null 2>&1; then
  DC="docker compose"
elif command -v docker-compose >/dev/null 2>&1; then
  DC="docker-compose"
else
  echo "docker compose не найден — установи плагин docker-compose и повтори"
  exit 1
fi

# контейнер моста работает от nobody — ключи должны быть читаемыми
chmod 644 certs/ca.crt "certs/gw-$GW_ID.crt" "certs/gw-$GW_ID.key"

$DC up -d
sleep 3
$DC ps
echo
echo "✓ мост запущен: шлюз $GW_ID → $SERVER_IP:8883 (TLS, клиентский сертификат)"
echo "  логи:        $DC logs -f gateway-bridge"
echo
echo "Дальше на этой БС:"
echo "  1) Packet Forwarder (Semtech UDP) должен слать на 127.0.0.1:$UDP_PORT"
echo "  2) На сервере заведи шлюз $GW_ID: веб :8080 → Gateways → Add gateway"
echo "  3) Проверка: у шлюза должен пойти Last seen"
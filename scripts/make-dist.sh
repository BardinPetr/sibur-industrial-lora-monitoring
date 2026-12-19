#!/usr/bin/env bash
# Сборка поставки SIBUR LoRaWAN:
#   dist/sibur-lorawan-src-<дата>.tar.gz   — исходники (git archive HEAD)
#   dist/sibur-lorawan-prod-<дата>.tar.gz  — образы docker save + дерево запуска + install.sh
# Запуск: ./scripts/make-dist.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIST="${ROOT}/dist"
STAMP="$(date +%Y%m%d-%H%M)"
SRC_TGZ="${DIST}/sibur-lorawan-src-${STAMP}.tar.gz"
PROD_NAME="sibur-lorawan-prod-${STAMP}"
PROD_DIR="${DIST}/${PROD_NAME}"
PROD_TGZ="${DIST}/${PROD_NAME}.tar.gz"

cd "${ROOT}"
mkdir -p "${DIST}"

echo "==> 1/4 Исходники (git archive HEAD)"
git archive --format=tar.gz -o "${SRC_TGZ}" HEAD

echo "==> 2/4 Сборка образов стенда"
docker compose --profile transform --profile pult --profile scada --profile vertica \
  build worker pult scada-publisher vertica-publisher

echo "==> 3/4 Упаковка образов (docker save | gzip)"
IMAGES=(
  sibur-stand-worker
  sibur-stand-pult
  sibur-stand-scada-publisher
  sibur-stand-vertica-publisher
  timescale/timescaledb:2.17.2-pg14
  redis:7-alpine
  eclipse-mosquitto:2
  chirpstack/chirpstack:4
  chirpstack/chirpstack-rest-api:4
  chirpstack/chirpstack-gateway-bridge:4
  alpine:3.21
)
mkdir -p "${PROD_DIR}/images"
docker save "${IMAGES[@]}" | gzip > "${PROD_DIR}/images/images.tar.gz"

echo "==> 4/4 Дерево запуска (compose + конфиги + install.sh)"
cp docker-compose.yml "${PROD_DIR}/docker-compose.yml"
cp .env "${PROD_DIR}/.env"
mkdir -p "${PROD_DIR}/emulator"
cp -r emulator/configuration "${PROD_DIR}/emulator/configuration"
rm -rf "${PROD_DIR}/emulator/configuration/postgresql/initdb/archive" 2>/dev/null || true
cp -r emulator/pki "${PROD_DIR}/emulator/pki"
mkdir -p "${PROD_DIR}/emulator/research"
cp emulator/research/api_token.txt "${PROD_DIR}/emulator/research/api_token.txt" 2>/dev/null || \
  echo "(api_token.txt не найден — вставьте ключ ChirpStack на месте)" > "${PROD_DIR}/emulator/research/api_token.txt"
mkdir -p "${PROD_DIR}/transform_service/service"
cp transform_service/service/schema.sql "${PROD_DIR}/transform_service/service/schema.sql"

cat > "${PROD_DIR}/install.sh" <<'INSTALL'
#!/usr/bin/env bash
# Разворачивание стенда на месте: образы уже в images/images.tar.gz.
set -euo pipefail
cd "$(dirname "$0")"
echo "==> Загрузка образов"
docker load < images/images.tar.gz
echo "==> Сертификаты MQTT (если ещё не сгенерированы)"
if [ ! -f emulator/pki/certs/server.crt ]; then
  docker compose run --rm pki
fi
echo "==> Запуск стенда"
docker compose --profile transform --profile pult --profile scada --profile vertica up -d
docker compose ps
echo
echo "Готово:"
echo "  Пульт:      http://localhost:8081"
echo "  ChirpStack: http://localhost:8080 (admin/admin)"
INSTALL
chmod +x "${PROD_DIR}/install.sh"

cat > "${PROD_DIR}/README.md" <<'README'
# Поставка SIBUR LoRaWAN

## Состав
- `images/images.tar.gz` — все образы стенда (docker save), устанавливаются без реестра.
- `docker-compose.yml`, `.env` — конфигурация стенда (профили: transform, pult, scada, vertica).
- `emulator/configuration/` — конфиги ChirpStack, mosquitto, PostgreSQL (включая схему telemetry).
- `emulator/pki/` — генерация mTLS-сертификатов.
- `install.sh` — запуск одной командой.
- Исходники для воспроизведения — в соседнем архиве `sibur-lorawan-src-*.tar.gz`.

## Запуск с полпинка
```bash
tar xzf sibur-lorawan-prod-*.tar.gz
cd sibur-lorawan-prod-*
./install.sh
```
Требования: Linux x86-64, Docker с compose-плагином; свободные порты 8080, 8081, 8090, 1700/udp, 1883, 5433.

## Проверка
- `docker compose ps` — все контейнеры Up, worker healthy.
- Пульт: http://localhost:8081 → вкладка «Поток данных» показывает счётчики этапов.
- ChirpStack: http://localhost:8080.
- SCADA предприятия получает снапшоты `pir4400/cr110/device/<шкаф>/rx`,
  Vertica — теги `<шкаф>.<параметр>` в Kafka-топике `measurements`.

## Настройка под площадку
- Ключ ChirpStack API: `emulator/research/api_token.txt`.
- Брокер БС/шлюз: `emulator/configuration/gateway-bridge/chirpstack-gateway-bridge.toml`.
- Подключения к SCADA/Vertica предприятия: `.env` (SCADA_MQTT_HOST/PORT, VERTICA_KAFKA_BOOTSTRAP).
README

echo "==> Архивирование прод-пакета"
tar czf "${PROD_TGZ}" -C "${DIST}" "${PROD_NAME}"

echo
ls -lh "${SRC_TGZ}" "${PROD_TGZ}"
echo "Готово. Дерево прод-пакета: ${PROD_DIR}"
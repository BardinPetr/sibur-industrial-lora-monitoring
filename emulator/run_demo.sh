#!/bin/sh
# Весь демо-стенд одной командой: инфраструктура + устройства + эмулятор шкафа.
#
#   ./run_demo.sh
#
# Один раз понадобится API-ключ ChirpStack: веб http://localhost:8080 (admin/admin)
# → API keys → сохранить в research/api_token.txt. Без него регистрация устройств
# невозможна (выпуск ключа сам требует авторизации).
set -eu
cd "$(dirname "$0")"

echo "== 1/3. Инфраструктура (docker compose) =="
docker compose up -d --remove-orphans

echo "== 2/3. Устройства (provision: шлюз, профиль, кодек, 2 СИ-23) =="
if [ ! -s research/api_token.txt ]; then
    echo >&2 "Нужен API-ключ ChirpStack: открой http://localhost:8080 (admin/admin),"
    echo >&2 "Network Server -> API keys -> Add, сохрани ключ в research/api_token.txt."
    exit 1
fi
if [ -x .venv/bin/python ]; then PY=.venv/bin/python
elif [ -x ../.venv/bin/python ]; then PY="$(cd ../.venv/bin && pwd)/python"
else PY=python3; fi
"$PY" -m sibur_chirpstack provision -n 2

echo "== 3/3. Эмулятор шкафа (sim.py в фоне) =="
nohup "$PY" research/sim.py --devices-file research/devices.json \
    --polls configuration/polls.json --cabinet --interval 15 \
    > /tmp/sim.log 2>&1 &
echo "Стенд запущен. Лог эмулятора: tail -f /tmp/sim.log"
echo "События: docker compose exec mosquitto mosquitto_sub -t 'application/+/device/+/event/up' -v"

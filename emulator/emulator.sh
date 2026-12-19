#!/bin/sh
# Эмулятор шкафа СИБУР: единая точка входа (только логика эмулятора).
#
#   ./emulator.sh start       запустить эмулятор (sim.py в фоне, лог /tmp/emulator-sim.log)
#   ./emulator.sh stop        остановить
#   ./emulator.sh status      что работает + последние измерения из БД
#   ./emulator.sh provision   разовая регистрация шлюза/устройств (нужен API-ключ)
#
# ChirpStack и transform запускаются отдельно:
#   docker compose up -d                      (инфраструктура, этот же каталог)
#   docker run -d --name sibur-transform-worker-v3 --network sibur-stand …   (transform Никиты)
set -eu
cd "$(dirname "$0")"

if [ -x .venv/bin/python ]; then PY=.venv/bin/python
elif [ -x ../.venv/bin/python ]; then PY="$(cd ../.venv/bin && pwd)/python"
else PY=python3; fi

SIM_LOG=${SIM_LOG:-/tmp/emulator-sim.log}

# Отдельный профиль CR110 использует собственный файл устройств и процесс.
SIM_PATTERN='research/sim[.]py .*--devices-file ([^ ]*/)?devices[.]json( |$)'
sim_pid() { pgrep -f "$SIM_PATTERN" | head -1 || true; }

cmd_start() {
    if [ -n "$(sim_pid)" ]; then
        echo "Эмулятор уже запущен (PID $(sim_pid)), лог: tail -f $SIM_LOG"
        return 0
    fi
    [ -s research/devices.json ] || {
        echo >&2 "Нет research/devices.json — сначала: ./emulator.sh provision (нужен API-ключ ChirpStack)"
        exit 1
    }
    nohup "$PY" research/sim.py --devices-file research/devices.json \
        --polls configuration/polls.json --cabinet --interval 15 \
        > "$SIM_LOG" 2>&1 &
    echo "Эмулятор запущен (PID $!), лог: tail -f $SIM_LOG"
}

cmd_stop() {
    if pkill -f "$SIM_PATTERN" 2>/dev/null; then
        echo "Эмулятор остановлен"
    else
        echo "Эмулятор не был запущен"
    fi
}

cmd_status() {
    echo "— сервисы (docker compose):"
    docker compose ps --format '  {{.Service}}: {{.Status}}' 2>/dev/null || echo "  docker compose недоступен"
    echo "— эмулятор шкафа:"
    if [ -n "$(sim_pid)" ]; then
        echo "  запущен, PID $(sim_pid) (лог: tail -f $SIM_LOG)"
    else
        echo "  не запущен (./emulator.sh start)"
    fi
    echo "— transform (Никита):"
    docker ps --format '  {{.Names}}: {{.Status}}' 2>/dev/null | grep -E 'transform' \
        || echo "  не запущен (docker run … transform_service-worker …)"
    echo "— последние измерения (Timescale):"
    docker compose exec -T postgres psql -U telemetry -d chirpstack -c \
      "select l.code as шкаф, tp.output_key as параметр, m.value, u.code as ед, m.measured_at \
       from telemetry.measurement m \
       join telemetry.instance_parameter ip on ip.id=m.instance_parameter_id \
       join telemetry.template_instance i on i.id=ip.template_instance_id \
       join telemetry.location l on l.id=i.location_id \
       join telemetry.template_parameter tp on tp.id=ip.template_parameter_id \
       left join telemetry.unit u on u.id=(select p.unit_id from telemetry.parameter p \
         join telemetry.parameter_template_version pv on pv.parameter_id=p.id \
         where pv.id=tp.parameter_template_version_id) \
       order by m.id desc limit 5" 2>/dev/null \
        || echo "  БД/схема telemetry недоступны (worker или seed ещё не поднимались)"
}

cmd_provision() {
    if [ ! -s research/api_token.txt ]; then
        echo >&2 "Нужен API-ключ ChirpStack: http://localhost:8080 (admin/admin) → API keys →"
        echo >&2 "сохрани его в research/api_token.txt и повтори."
        exit 1
    fi
    "$PY" -m sibur_chirpstack provision -n 2
}

case "${1:-}" in
    start) cmd_start ;;
    stop) cmd_stop ;;
    status) cmd_status ;;
    provision) cmd_provision ;;
    *) echo "Использование: $0 {start|stop|status|provision}"; exit 1 ;;
esac
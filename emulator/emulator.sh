#!/bin/sh
# Отдельный симулятор. Для отправки нужен только UDP-вход Gateway Bridge.
set -eu
cd "$(dirname "$0")"
umask 077

if [ -x .venv/bin/python ]; then PY=.venv/bin/python
elif [ -x ../.venv/bin/python ]; then PY=../.venv/bin/python
else PY=python3; fi

SIM_LOG=${SIM_LOG:-"$PWD/.sim.log"}
pid_file=.sim.pid
script="$PWD/research/sim.py"

sim_pid() {
    [ -r "$pid_file" ] || return 1
    read -r pid < "$pid_file" || return 1
    case "$pid" in ''|*[!0-9]*) return 1 ;; esac
    # После аварийного выхода PID может принадлежать другой программе.
    [ -r "/proc/$pid/cmdline" ] || return 1
    tr '\0' '\n' < "/proc/$pid/cmdline" | grep -Fxq -- "$script" || return 1
    echo "$pid"
}

case "${1:-}" in
    start|run)
        if pid=$(sim_pid); then
            echo "Симулятор уже запущен (PID $pid)"
            exit 0
        fi
        [ -s research/devices.json ] || {
            echo >&2 "Нет research/devices.json. Сначала зарегистрируйте устройства через ./emulator.sh provision"
            exit 1
        }
        if [ "$1" = start ]; then
            nohup ./emulator.sh run >> "$SIM_LOG" 2>&1 </dev/null &
            echo "Запуск симулятора (PID $!), лог $SIM_LOG"
            exit 0
        fi
        # Один экземпляр на рабочий каталог. PID сохраняется при exec.
        exec 9>.sim.lock
        flock -n 9 || { echo "Симулятор уже запускается" >&2; exit 1; }
        echo "$$" > "$pid_file"
        exec "$PY" -u "$script" --devices-file research/devices.json \
            --host "${GATEWAY_HOST:-127.0.0.1}" --port "${UDP_PORT:-1700}" \
            --polls configuration/polls.json --cabinet --interval 15
        ;;
    stop)
        if pid=$(sim_pid); then
            kill "$pid"
            echo "Симулятор остановлен (PID $pid)"
        else
            echo "Симулятор не запущен"
        fi
        ;;
    status)
        if pid=$(sim_pid); then
            echo "Симулятор запущен (PID $pid)"
        else
            echo "Симулятор не запущен"
        fi
        ;;
    provision)
        # Только для первичной регистрации. Дальше ключ API симулятору не нужен.
        exec "$PY" -m sibur_chirpstack provision -n 2
        ;;
    *) echo "Использование: $0 {run|start|stop|status|provision}" >&2; exit 1 ;;
esac

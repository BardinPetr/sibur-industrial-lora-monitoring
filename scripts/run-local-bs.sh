#!/usr/bin/env bash
# The station receives no server configuration, API token or CA signing key.
set -euo pipefail
[[ $# == 1 ]] || { echo "Использование: $0 путь-к-архиву-симулятора.tar.gz" >&2; exit 2; }
root=$(cd "$(dirname "$0")/.." && pwd)
python="$root/emulator/.venv/bin/python"
[[ -x $python ]] || python=python3
export PYTHONPATH="$root:$root/emulator"
exec "$python" -B "$root/emulator/run_bundle.py" "$1"

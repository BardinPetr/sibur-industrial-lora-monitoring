#!/usr/bin/env bash
# Весь MQTT-трафик: БС <-> Network Server (gateway/...), события приложения (application/...), регистры (sibur/...).
# Аргумент — фильтр топика, например: ./watch.sh 'application/#'
cd "$(dirname "$0")/.."
echo "docker compose exec -T mosquitto mosquitto_sub -v -t '${1:-#}'" | newgrp docker

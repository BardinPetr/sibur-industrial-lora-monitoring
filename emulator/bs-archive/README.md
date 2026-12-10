# Мост для базовой станции → центральный сервер ChirpStack

Пакет ставит на БС контейнер gateway-bridge: он принимает пакеты локального
packet forwarder'а по Semtech UDP (localhost:1700) и передаёт их на центральный
сервер по MQTT/TLS с клиентским сертификатом (mTLS, порт 8883). Наружу с БС
уходит только зашифрованный MQTT — UDP не покидает станцию.

## Установка

```sh
tar xzf bs-<GATEWAY_ID>.tar.gz
cd bs-<GATEWAY_ID>
sudo ./install.sh
```

Скрипт сам поставит docker, если его нет, запустит мост и покажет логи.

## Packet Forwarder

В ПО БС (веб-интерфейс или конфиг) включи Semtech UDP packet forwarder:

| параметр | значение |
|---|---|
| server / address | `127.0.0.1` |
| port up/down | `1700` |
| Gateway ID (EUI) | должен совпадать с тем, что в имени сертификата (`certs/`) |

Если у БС нет встроенного форвардера — сообщи модель платы, соберём вариант с ним.

## Проверка

1. На БС: `docker compose logs -f gateway-bridge` — нет ошибок TLS, есть `connected`.
2. На сервере: веб ChirpStack (`:8080`) → Gateways → создай шлюз с этим EUI → Last seen пошёл.
3. Конец-концов: устройство → Events.

## Если не работает

| симптом | причина |
|---|---|
| TLS handshake failed | на БС неверное время (`date`) или не тот ca.crt; сертификат не для этого EUI |
| connected, но пакетов нет | форвардер шлёт не на 127.0.0.1:1700, либо Gateway ID форвардера ≠ CN сертификата |
| connection refused | на сервере закрыт порт 8883/tcp или сервер недоступен |

Файлы: `.env` (GW_ID, SERVER_IP, UDP_PORT), `certs/` (ca.crt + клиентский сертификат),
`chirpstack-gateway-bridge.toml` (конфиг моста), `docker-compose.yml`, `install.sh`.
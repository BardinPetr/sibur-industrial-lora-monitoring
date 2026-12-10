# LoRaWAN-стенд

Репозиторий — три зоны ответственности:

| Папка | Зона | Что внутри |
| --- | --- | --- |
| [`emulator/`](emulator/README.md) | ChirpStack + стенд | docker compose инфраструктуры, конфиги, эмулятор шкафа, CLI (`sibur_chirpstack`), PKI, пакет для реальной БС (`bs-archive/`) |
| [`pult/`](pult/README.md) | Веб-пульт | React-фронт + FastAPI-бэк: шлюзы, устройства, живые данные (http://localhost:8081) |
| [`transform_service/`](transform_service/) | Команда данных | разбор кадров СИ-23, запись измерений в Timescale |

Быстрый обзор и точки входа — в [emulator/README.md](emulator/README.md).

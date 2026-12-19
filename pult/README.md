# Пульт ChirpStack

Веб-интерфейс управления LoRaWAN-сетью: шлюзы, устройства («три поля и кнопка» вместо
веба ChirpStack) и живой поток измерений из Timescale. Зона команды фронтенда и бэка;
ChirpStack и стенд — в `emulator/` (отдельная зона ответственности).

[Автономный макет конфигуратора](../docs/pult-prototype/README.md) можно посмотреть без установки. [План переноса](../docs/pult-prototype/INTEGRATION.md) связывает предложенные экраны с текущими API и схемой данных.

## Что нужно

Доступный ChirpStack v4 (локальный стенд `emulator/`, сервер компании — неважно):

| Переменная | Что это | По умолчанию |
|---|---|---|
| `CHIRPSTACK_API` | gRPC API Чирпа (тот же порт, что веб, :8080) | `chirpstack:8080` |
| `DATABASE_URL` | Postgres с базой Чирпа (оттуда читаем измерения) | `postgresql://telemetry:telemetry@postgres:5432/chirpstack` |
| `MQTT_HOST` / `MQTT_PORT` | брокер с событиями устройств | `mosquitto` / `1883` |
| `CHIRPSTACK_TOKEN` | API-ключ (галочка Is admin) | файл `research/api_token.txt` |

Без ChirpStack бэкенд тоже стартует — в шапке пульта будут красные бейджи,
а UI можно разрабатывать как обычно.

## Полный запуск (docker)

```sh
docker network create sibur-stand   # если сети ещё нет — её создаёт стенд в emulator/
docker compose up -d --build        # → http://localhost:8081
```

API-ключ: compose монтирует файл `../emulator/research/api_token.txt`. Если у тебя его нет —
создай рядом с compose файл `.env` со строкой `CHIRPSTACK_TOKEN=<ключ>` и перезапусти
`docker compose up -d`.

## Разработка фронтенда (без docker)

```sh
cd frontend
npm install
npm run dev        # http://localhost:5173 — прокси /api и /ws на localhost:8081
```

Нужен работающий бэк: либо полный запуск из предыдущего пункта, либо локальный uvicorn
из `backend/` с переменными окружения из таблицы выше.

## Структура

- `frontend/` — React (Vite + TypeScript): страницы Шлюзы / Устройства / Данные;
- `backend/` — FastAPI: REST + WebSocket, раздаёт собранную статику;
- `Dockerfile` — multi-stage: node (сборка фронта) → python (бэкенд);
- общий gRPC-клиент лежит в `emulator/sibur_chirpstack/` и копируется в образ при сборке.

## Карты регистров

На странице «Устройства» выбери устройство ChirpStack, загрузи YAML-карту и нажми
«Импортировать». Пульт проверяет карту безопасным YAML-парсером, создаёт в `telemetry`
параметры, шаблоны, места и привязки всех `settings[]` к DevEUI. Трансформер затем
разрешает `object.setting` по DevEUI из БД, без списка устройств в коде. Место выводится
из общего префикса имён регистров (например, `CC02`); если его нет — берётся имя диапазона.
Необязательное поле `word_order` принимает `high_first` или `low_first` и по умолчанию
равно `high_first`.
Повторная загрузка неизменённого файла идемпотентна; новая версия карты сохраняет интервал
действия прежних привязок для обработки запоздавших кадров.

Импорт относится к конфигурации трансформера. Поля `generator` и `poll_defaults` карты
не меняют конфигурацию эмулятора опросов в `emulator/configuration/polls.json`.

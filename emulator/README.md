# Стенд ChirpStack (СИБУР)

[Разработка и сборка](../README.md) · [Развёртывание и эксплуатация](../DEPLOY.md)

<details>
<summary>Архив материалов компонента. Прежние команды запуска устарели.</summary>

**Запуск с действующим пультом.** В «Шлюзах» выберите «Архив БС» → «Локальный симулятор», выберите загруженную карту помещения и архитектуру своего Linux. Скачайте архив. Из корня репозитория выполните `./scripts/run-local-bs.sh путь-к-архиву.tar.gz`. Остановка — Ctrl+C. Подготовка устройств, карты и сертификата выполняется при скачивании. Требуется Python с пакетом `cryptography`.

В одной установке все архивы симулятора используют одну пару тестовых устройств. При смене БС остановите прежний симулятор (Ctrl+C) и запустите архив новой БС. Удалять устройства или карту не нужно.

Если на этом компьютере уже работает БС другого стенда, для второго моста можно выбрать свободный локальный порт, например `SIBUR_SIM_UDP_PORT=31700 ./scripts/run-local-bs.sh путь-к-архиву.tar.gz`. Адрес MQTT и ключи по-прежнему берутся из архива.

**Проверка загруженной карты CR110.** Выберите `aghk.pir.4400.cr110` (20 опросов, 138 точек). Номера опросов и адреса регистров приходят в архиве. Скачайте его заново после изменения карты. Сверьте температуру `CC01` в пульте, на экране MasterSCADA и по тегу `aghk.pir.4400.cr110.cc01.temp` в Vertica. Загрузка в Vertica идёт раз в минуту.

**Отдельная тестовая карта.** Если выбрали её, данные попадут в отдельное помещение, когда CR110 уже занят. При свободном CR110 на мнемосхеме обновляются `ROOM`, `CC01`, `RC01`, `PC01` и `PC02`. В [тестовом наборе](../transform_service/service/fixtures.py) нет `CC02`, `CC03` и `RC02`, поэтому при работе только симулятора у них останется «Нет связи». Для `CC14` и `RC03` на экране нет карточек. Их показания можно проверить в пульте, MQTT и Vertica.

## Предыдущая схема с отдельным сервером для разработки

Далее приведены старые команды. Пропустите их при работе с установленной поставкой.

Шкаф с датчиками держит таблицу **Modbus RTU**. Конвертер **СИ-23-485** её опрашивает и шлёт LoRaWAN. **Вега БС-2.2** (Packet Forwarder) отдаёт UDP `:1700` на этот сервер. ChirpStack принимает, расшифровывает **OTAA** (ABP с фиксированными ключами на предприятии ИБ запретил), сам пишет сырьё в `chirpstack_as.event_up` и публикует события в MQTT. Дальше — зона команды: сервис tranform подписан на этот топик, разбирает кадры СИ-23 и по шаблонам пишет измерения в Timescale.

```
датчики ──Modbus RTU──► шкаф (edge) ──RS-485──► СИ-23-485
                                              │ LoRaWAN OTAA
                                         Вега БС-2.2  Packet Forwarder
                                              │ UDP :1700
                         Gateway Bridge (этот compose)
                                              │ MQTT/TLS
                                         ChirpStack  :8080
                                              ├─ DB  chirpstack_as.event_up   (сырьё, пишет сам ChirpStack)
                                              └─ MQTT application/…/event/up  (после JS-кодека)
                                                    │
                                              код команды : подписка на топик,
                                              разбор СИ-23 ──► преобразование по шаблонам
                                                    │ запись
                                              telemetry.measurement (Timescale)
```

Эмулятор (`research/sim.py`) подменяет шкаф+СИ-23+радио и бьёт в тот же UDP `:1700`. Compose тот же, что на тестовом стенде.

| Что | Зачем |
| --- | --- |
| DevEUI + AppKey СИ-23 | OTAA в ChirpStack (API или веб), из конфигуратора Вега |
| Сертификат `bridge.crt` | мост в compose → MQTT |
| Сертификат `gw-<id>.crt` | только если мост стоит **на** БС (`edge/`) |

---

## Общее: поднять сервер

Система — три независимые части, у каждой свой запуск:

| Часть | Запуск |
| --- | --- |
| 1. ChirpStack + Timescale + MQTT-брокер (инфраструктура) | `cd emulator && docker compose up -d` |
| 2. Transform: разбор СИ-23, запись измерений| `docker run -d --name sibur-transform-worker-v3 --restart unless-stopped --network sibur-stand -v sibur-transform-decoded:/data -e OUTPUT_DIR=/data -e MQTT_HOST=mosquitto -e MQTT_CLIENT_ID=sibur-transform-v3 -e TEMPLATE_BACKEND=postgres -e DATABASE_URL=postgresql://telemetry:telemetry@postgres:5432/chirpstack transform_service-worker python -m service consume` |
| 3. Эмулятор шкафа (сим) | `./emulator.sh start` · стоп: `./emulator.sh stop` · состояние: `./emulator.sh status` |
| 4. Пульт: веб-интерфейс управления (шлюзы/устройства/живые данные) | `cd ../pult && docker compose up -d --build` → http://localhost:8081 |

Зоны репозитория: `emulator/` — ChirpStack и стенд, `pult/` — веб-пульт (фронт + бэк),
`transform_service/` — сервис команды. Подробнее — README в каждой папке.

На чистой машине шаг 1 сам создаёт: сертификаты (шлюз по умолчанию `0102030405060708`), базу/роль `chirpstack_as`, схему `telemetry` с ролью. Одноразово после него: API-ключ ChirpStack в `research/api_token.txt` (веб `:8080` → Network Server → API keys → Add, галочка **Is admin**), `./emulator.sh provision` — регистрация устройств, и seed конфига — команда из раздела «Вход для команды и БД».

Сертификаты MQTT в `pki/` создаются сами при первом старте (шлюз по умолчанию `0102030405060708`).

Веб: http://localhost:8080 — `admin` / `admin`.

Проще — **веб-пульт**: http://localhost:8081 — шлюзы, устройства (три поля и кнопка вместо веба
ChirpStack) и живые распаршенные данные вместо DBeaver. Нужен тот же API-ключ
(`research/api_token.txt`). Пульт — отдельный сервис со своим compose в соседней папке `pult/`,
поднимается независимо от стенда: `cd ../pult && docker compose up -d --build`.

Порты:

| Порт | Зачем |
| --- | --- |
| `8080` | веб ChirpStack |
| `8081` | веб-пульт: http://localhost:8081 |
| `8090` | REST API |
| `1700/udp` | Packet Forwarder Вега БС / эмулятор → мост |
| `8883` | MQTT/TLS (мост в compose или мост на БС) |
| `1883` | MQTT без TLS, только localhost |
| `5433` | Timescale |

Стоп: `docker compose down`. ⚠️ `docker compose down -v` — полный сброс: удаляет устройства,
ключи, сессии и измерения. На стенде с реальным железом не использовать.

---

## Как в эмуляторе

Железа нет. `sim.py` — шкаф + СИ-23 + Packet Forwarder → UDP `1700`.

**Эмулятор:** `./emulator.sh start` (остановить: `./emulator.sh stop`, состояние и последние измерения: `./emulator.sh status`). ChirpStack и transform — отдельные части, их запуск в таблице из раздела «Общее: поднять сервер».

### 1. Сервер

```bash
docker compose up -d
```

### 2. Шлюз, профиль, устройства

Через веб: http://localhost:8080 — шлюз `0102030405060708`, профиль RU864 / Class C / кодек `configuration/codecs/si-23-485.js`, устройства `0011223344556601` и `0011223344556602` (как в `polls.json`). AppKey сохрани в `research/devices.json` — эмулятор читает те же ключи.

Без веба — [раздел API](#без-веба-api-chirpstack): `provision -n 2` сам создаст шлюз, профиль, приложение и два устройства и запишет `research/devices.json`.

### 3. Включить «шкаф»

Проще всего — `./emulator.sh start` (сам поднимает venv, читает `research/devices.json` и
`configuration/polls.json`, опрос раз в 15 с). Вручную то же самое:

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt   # если ещё нет
.venv/bin/python research/sim.py --devices-file research/devices.json \
    --polls configuration/polls.json --cabinet --interval 15
```

В логе: `JoinAccept OK`, `шкаф запущен`. ChirpStack раскладывает события в `chirpstack_as.event_up` и `application/…/event/up` — это вход для кода команды.

### Несколько эмулированных БС

Мост в корневом compose — **одна** БС (`0102030405060708`, UDP `1700`). Вторая и дальше — отдельные контейнеры `edge/`, как настоящие БС по MQTT/TLS.

```bash
docker compose run --rm pki 0a0b0c0d0e0f1011
(cd edge && GW_ID=0a0b0c0d0e0f1011 UDP_PORT=1701 docker compose up -d)
```

Шлюз `0a0b0c0d0e0f1011` — в веб или `provision --also-gw 0a0b0c0d0e0f1011`. Эмулятор шлёт один кадр в обе БС:

```bash
.venv/bin/python research/sim.py --devices-file research/devices.json \
    --polls configuration/polls.json --cabinet --interval 30 \
    --gw-eui 0102030405060708 --port 1700 \
    --also-gw 0a0b0c0d0e0f1011:1701
```

ChirpStack склеит копии в один uplink с несколькими `rxInfo`.

Стоп второй БС: `(cd edge && GW_ID=0a0b0c0d0e0f1011 docker compose down)`.

---

## Как на практике (тестовый стенд)

Как в ТЗ: сенсоры → edge с таблицей Modbus RTU → СИ-23-485 → Вега БС-2.2 с Packet Forwarder → **UDP 1700 этого сервера**. Эмулятор не запускаешь.

### 1. Сервер

```bash
cd emulator
docker compose up -d
```

Профиль и приложение — один раз, через [API](#без-веба-api-chirpstack) или веб (RU864, Class C, кодек `si-23-485.js`). В ChirpStack заведи Gateway ID с шильдика БС (в дампе предприятия был `785ee8fffe201bec`).

### 2. Базовая станция Вега БС-2.2

Packet Forwarder на БС: сервер = IP этой машины, порт **1700**. Несколько БС бьют в один мост в compose.

В ChirpStack — запись шлюза с **тем же** Gateway ID, что в Packet Forwarder. Без записи кадры до MQTT дойдут, ChirpStack их отбросит.

Если мост ставят **на саму БС** (MQTT/TLS на `:8883` вместо UDP наружу): сертификат `docker compose run --rm pki <GATEWAY_ID>`, файлы на БС, шаблон `edge/chirpstack-gateway-bridge.toml`. Есть готовый **пакет для БС** — мост + конфиг + сертификат + `install.sh` собираются одной командой:

```bash
./bs-archive/build-bs-archive.sh <GATEWAY_ID> [SERVER_IP]   # → ~/Downloads/bs-<ID>.tar.gz
```

Подробности — `bs-archive/README.md` (установка на БС, packet forwarder, грабли).

### 3. Каждое СИ-23-485

Быстрее всего — через пульт: **Устройства → Привязать** (имя, DevEUI, ключ — профиль СИ-23 создастся сам).

Вручную: в конфигураторе Вега снимаешь DevEUI и AppKey. В ChirpStack устройство и OTAA-ключ — через API (команда `add` или REST), не через SQL.

В `configuration/polls.json` добавь этот DevEUI и список опросов **в том же порядке**, что настройки в конфигураторе. Эту карту используют разбор СИ-23 и конфигурация в `telemetry` — держи синхронно с конфигуратором Вега.

На первом живом кадре: регион RU864, класс C, OTAA. FPort периодики на предприятии встречался **1** (эмулятор шлёт на 2; разбор на стороне команды должен слушать 1 и 2). Прозрачный Modbus — FPort 4.

`gateway/…/event/up` с `phyPayload` — это ещё шифр, **не** вход для БД. Вход нашей стороны — `application/…/event/up`: там `data` (кадр Вега) и `object` (разбор кодека).

---

## Вход для команды и БД

Вход для кода команды — топик `application/<app>/device/<devEui>/event/up`: `data` (расшифрованный кадр Вега), `object` (разбор JS-кодека), `deviceInfo`/`rxInfo`/`txInfo` (метаданные радио). Разбор СИ-23, очередь и преобразование по шаблонам — внутри сервиса команды; запись измерений — `telemetry.measurement`. Карта опросов стенда — `configuration/polls.json`.

Один Timescale. Init в `configuration/postgresql/initdb/` — только на **пустой** том (`docker compose down -v` сбрасывает данные). DDL команды не копируется: монтируется `transform_service/service/schema.sql`.

ChirpStack интеграции нужны **две database** на этом сервере (разные миграции Diesel). Схемы команды живут в `chirpstack`.

| database | схема | кто |
| --- | --- | --- |
| `chirpstack` | `public` | ChirpStack: устройства, БС |
| `chirpstack` | `telemetry` | transform_service: расшифрованные измерения |
| `chirpstack_as` | `public` | сырые пакеты `event_up` |

```bash
docker compose exec postgres psql -U telemetry -d chirpstack
# search_path=telemetry
```

С хоста: `localhost:5433`. Роли `postgres` / `chirpstack` / `telemetry` / `chirpstack_as` (пароль = имя роли, у postgres — `postgres`).

Transform на этом Postgres (emulator уже `up`) — образ собирается из соседней папки, worker подключается к сети стенда:

```bash
cd ../transform_service && docker compose -f compose.yaml build worker && cd -
docker run -d --name sibur-transform-worker-v3 --restart unless-stopped --network sibur-stand \
  -v sibur-transform-decoded:/data -e OUTPUT_DIR=/data \
  -e MQTT_HOST=mosquitto -e MQTT_CLIENT_ID=sibur-transform-v3 \
  -e TEMPLATE_BACKEND=postgres \
  -e DATABASE_URL=postgresql://telemetry:telemetry@postgres:5432/chirpstack \
  transform_service-worker python -m service consume
```

События ChirpStack публикуются с QoS 1 (`qos=1` в `chirpstack.toml`) — transform подтверждает их только после записи в БД, при падении брокер доставит заново (дедуп по `deduplicationId`).

Один раз наполнить конфигурацию (`poll_route`/шаблоны под `polls.json`):

```bash
docker run --rm --network sibur-stand \
  -e DATABASE_URL=postgresql://telemetry:telemetry@postgres:5432/chirpstack \
  transform_service-worker python -m service seed-demo
```

---

## Без веба: API ChirpStack

Устройства, AppKey и шлюзы в SQL ChirpStack не вставляй: ключи лежат отдельно, сессия в Redis. Пиши через API — тот же, что использует веб.

| Порт | Протокол |
| --- | --- |
| `8080` | gRPC (предпочтительный) |
| `8090` | REST-прокси, Swagger: http://localhost:8090 |

Один раз нужен API-ключ **сервера** (не тенанта): веб **Network Server → API keys → Add**, галочка **Is admin**,
либо после логина в UI. Сохрани в `research/api_token.txt` или в `CHIRPSTACK_TOKEN`. Дальше веб не нужен.

### CLI (gRPC)

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

# стенд целиком: шлюз 0102030405060708, профиль si-23-485-ru864,
# приложение sibur-sim, n устройств, ключи → research/devices.json
.venv/bin/python -m sibur_chirpstack provision -n 2
.venv/bin/python -m sibur_chirpstack provision -n 2 --also-gw 0a0b0c0d0e0f1011

# практика: живой Gateway ID и СИ-23 с Веги
.venv/bin/python -m sibur_chirpstack provision -n 0 --gw a1b2c3d4e5f60708
.venv/bin/python -m sibur_chirpstack add aabbccddeeff0011 \
    --app sibur-sim --profile si-23-485-ru864 \
    --app-key <AppKey_из_конфигуратора>
```

`add` без `--app-key` сгенерирует ключ и напечатает его.

```bash
.venv/bin/python -m sibur_chirpstack devices
.venv/bin/python -m sibur_chirpstack device aabbccddeeff0011
.venv/bin/python -m sibur_chirpstack listen
.venv/bin/python -m sibur_chirpstack send aabbccddeeff0011 00 --fport 10 --confirmed
.venv/bin/python -m sibur_chirpstack modbus-read aabbccddeeff0011 256 2
```

Из своего кода:

```python
from sibur_chirpstack import ChirpStackAPI, Settings

with ChirpStackAPI.from_env(Settings()) as cs:
    tenant = cs.default_tenant_id()
    cs.ensure_gateway("a1b2c3d4e5f60708", tenant)
    app = cs.ensure_application(tenant, "sibur-sim")
    profile = cs.find_device_profile(tenant, "si-23-485-ru864")
    cs.ensure_device("aabbccddeeff0011", app, profile, name="si-23-1")
    cs.set_otaa_keys("aabbccddeeff0011", "00112233445566778899aabbccddeeff")
```

Для LoRaWAN **1.0.x** (наш профиль) AppKey в ChirpStack v4 кладётся в поле `nwk_key`. Обёртка `set_otaa_keys` это делает сама.

### REST (curl)

Заголовок: `Authorization: Bearer <API_KEY>`. База: `http://localhost:8090`.

```bash
export TOKEN='...'   # из api_token.txt
export CS=http://localhost:8090
H=(-H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json")

# тенант (на стенде один)
curl -s "${H[@]}" "$CS/api/tenants?limit=1"
# запомни id → TENANT

# шлюз
curl -s -X POST "${H[@]}" "$CS/api/gateways" -d '{
  "gateway": {
    "gatewayId": "a1b2c3d4e5f60708",
    "name": "bs-1",
    "tenantId": "'"$TENANT"'",
    "statsInterval": 30
  }
}'

# приложение (если ещё нет)
curl -s -X POST "${H[@]}" "$CS/api/applications" -d '{
  "application": {"tenantId": "'"$TENANT"'", "name": "sibur-sim"}
}'
# запомни id → APP

# список профилей (профиль удобнее создать CLI provision — туда входит кодек)
curl -s "${H[@]}" "$CS/api/device-profiles?limit=20&tenantId=$TENANT"
# запомни id → PROFILE

# устройство
curl -s -X POST "${H[@]}" "$CS/api/devices" -d '{
  "device": {
    "devEui": "aabbccddeeff0011",
    "name": "si-23-1",
    "applicationId": "'"$APP"'",
    "deviceProfileId": "'"$PROFILE"'",
    "joinEui": "0000000000000000"
  }
}'

# OTAA AppKey (LoRaWAN 1.0.x — поле nwkKey, 32 hex-символа)
curl -s -X POST "${H[@]}" "$CS/api/devices/aabbccddeeff0011/keys" -d '{
  "deviceKeys": {
    "nwkKey": "00112233445566778899aabbccddeeff",
    "appKey": "00000000000000000000000000000000"
  }
}'
```

Профиль с кодеком проще один раз создать через `provision` (читает `configuration/codecs/si-23-485.js`). Повторять для каждого устройства не нужно.

</details>

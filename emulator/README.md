# Стенд ChirpStack

Маленький контур, чтобы понять ChirpStack и потом повторить это на заводе с живыми БС и СИ-23.

Три куска:

1. **ChirpStack** — сетевой сервер LoRaWAN (ключи, Join, расшифровка, очередь команд вниз).
2. **БС** — `edge/`: Gateway Bridge. Принимает радиокадры по UDP и отдаёт их ChirpStack по MQTT/TLS.
3. **Наш код** — `python -m sibur_chirpstack`: завести устройство, слушать пакеты, отправить команду.

Эмулятор `research/sim.py --cabinet` на время тестов играет шкаф + СИ-23 + радио. На заводе его нет.

```
шкаф / СИ-23 / радио     сейчас это sim.py
        │ UDP :1700 (:1701 … для второй БС)
       БС (edge) × N
        │ MQTT/TLS :8883 + клиентский сертификат
    ChirpStack
        │
        ├─ веб / gRPC :8080   ← завести устройство, послать команду
        ├─ REST :8090         ← тот же API через HTTP (опционально)
        ├─ MQTT :1883         ← «что-то пришло» (события приложений)
        └─ Timescale :5433
              ├─ DB chirpstack / schema public  ← device, gateway (ядро)
              ├─ DB chirpstack / schema sibur   ← производства / шкафы / измерения
              └─ DB chirpstack_as               ← event_up (пакеты; отдельная database)
              │
           adapter → MQTT sibur/registers/…  (+ Kafka → озеро, если нужно)
```

---

## Поднять у себя

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./pki/gen-certs.sh
# initdb только на пустом томе; после смены Postgres→Timescale:
docker compose down -v && docker compose up -d
```

Открой http://localhost:8080 (admin/admin) → **Network Server → API keys → Add**.  
Ключ сохрани в `research/api_token.txt`. Нужен ключ сервера, не тенанта.  
После `docker compose down -v` база пустая — ключ нужно создать заново.

```bash
(cd edge && GW_ID=0102030405060708 docker compose up -d)
.venv/bin/python -m sibur_chirpstack provision -n 2
```

Готово: шлюз, два тестовых устройства, приложение `sibur-sim`, профиль `si-23-485-ru864`.

Порты с хоста: веб/gRPC `8080`, REST `8090`, MQTT без TLS `1883`, MQTT/TLS для БС `8883`, Timescale `5433`, Kafka `9094`.

---

## Как пользоваться

Сначала включи «шкаф» (отдельный терминал):

```bash
python3 research/sim.py --region ru864 --devices-file research/devices.json \
    --polls configuration/adapter/polls.json --cabinet --interval 30
```

Должно появиться `JoinAccept OK` и `шкаф запущен`.

Дальше в другом терминале:

```bash
# кто в сети
.venv/bin/python -m sibur_chirpstack devices

# подробно об одном устройстве
.venv/bin/python -m sibur_chirpstack device 0011223344556601

# входящие пакеты (MQTT)
.venv/bin/python -m sibur_chirpstack listen

# команда вниз (gRPC кладёт в очередь, MQTT говорит, что БС взяла)
.venv/bin/python -m sibur_chirpstack send 0011223344556601 00 --fport 10 --confirmed

# очередь downlink'ов
.venv/bin/python -m sibur_chirpstack queue 0011223344556601
.venv/bin/python -m sibur_chirpstack queue 0011223344556601 --flush

# прочитать / записать регистры шкафа (прозрачный канал, FPort 4)
.venv/bin/python -m sibur_chirpstack modbus-read 0011223344556601 256 2
.venv/bin/python -m sibur_chirpstack modbus-write 0011223344556601 256 1000

# завести / перепривязать / удалить устройство
.venv/bin/python -m sibur_chirpstack add 00112233445566aa --app sibur-sim --profile si-23-485-ru864
.venv/bin/python -m sibur_chirpstack move 00112233445566aa --app sibur-sim
.venv/bin/python -m sibur_chirpstack rm 00112233445566aa
```

Это и есть вся обвязка:

- **входящие** — `listen` (MQTT);
- **исходящие** — `send` (gRPC + MQTT);
- **устройства** — `add` / `move` / `rm` (gRPC).

Токен: `research/api_token.txt` (или `CHIRPSTACK_TOKEN` / `CHIRPSTACK_TOKEN_FILE`).  
В коде то же самое: `ChirpStackAPI` = gRPC, `ChirpStackMQTT` = события.

```python
from sibur_chirpstack import ChirpStackAPI, ChirpStackMQTT, Settings

with ChirpStackAPI.from_env(Settings()) as cs:
    print(cs.list_devices(cs.find_application(cs.get_tenant()[0], "sibur-sim")))

with ChirpStackMQTT.from_env(Settings()) as mq:
    ev = mq.wait_for("up", "0011223344556601", timeout=60)
```

REST на `:8090` — тот же ChirpStack API через HTTP; наш CLI его не использует, но curl/Swagger удобны для отладки.

---

## Несколько БС

Каждая БС — отдельный `edge/` compose (своя сеть, свой UDP-порт, свой сертификат с CN = Gateway ID). ChirpStack склеивает копии одного кадра в один uplink с несколькими `rxInfo`.

```bash
# сертификат второй БС (если ещё нет)
./pki/gen-certs.sh 0a0b0c0d0e0f1011

# вторая БС на UDP 1701
(cd edge && GW_ID=0a0b0c0d0e0f1011 UDP_PORT=1701 docker compose up -d)

# зарегистрировать обе в ChirpStack
.venv/bin/python -m sibur_chirpstack provision -n 2 --also-gw 0a0b0c0d0e0f1011

# эмулятор шлёт один кадр в обе БС
python3 research/sim.py --region ru864 --devices-file research/devices.json \
    --polls configuration/adapter/polls.json --cabinet --interval 30 \
    --gw-eui 0102030405060708 --port 1700 \
    --also-gw 0a0b0c0d0e0f1011:1701
```

Проверка: `.venv/bin/pytest -v tests/test_multi_gw.py`.

---

## Общая Timescale

Один сервер Timescale, без ETL «ChirpStack записал → мы переписали».

| Куда | Кто пишет | Что |
| --- | --- | --- |
| DB `chirpstack`, schema `public` | ChirpStack | устройства, БС |
| DB `chirpstack`, schema `sibur` | Даниил | производства, шкафы, измерения |
| DB `chirpstack_as` | ChirpStack (интеграция) | `event_up` и др. пакеты |

`chirpstack_as` — отдельная **database**, не schema: у ядра и интеграции свои Diesel-миграции, в одну database нельзя. Это не копия по MQTT — ChirpStack сам пишет пакеты туда (`integration.enabled = mqtt + postgresql`). MQTT остаётся сигналом в реальном времени.

Роль `chirpstack` не имеет прав на schema `sibur`. JOIN устройств:

```sql
select i.name, encode(i.dev_eui,'hex'), d.last_seen_at
from sibur.instances i
join public.device d on d.dev_eui = i.dev_eui;
```

Проверка после `provision` и хотя бы одного uplink:

```bash
./research/check_shared_db.sh
```

Подключение с хоста: `localhost:5433`, пользователи `postgres` / `chirpstack` / `sibur` / `chirpstack_as` (пароль = имя роли, у postgres — `postgres`).

Init-скрипты: `configuration/postgresql/initdb/` (`001` расширения, `002` роли + schema `sibur` + сид, `003` database `chirpstack_as`). Накатываются **только** на пустой том — после правок нужен `docker compose down -v`.

### Как работать со schema `sibur`

Это **не** API ChirpStack и не то, куда пишет наш CLI. CLI ходит в ChirpStack по gRPC. Schema `sibur` — «наша» прикладная модель (производства → комнаты → шкафы → экземпляры СИ-23 → измерения). Её наполняет / читает код Даниила (или ты руками на стенде).

Подключись ролью `sibur` к database `chirpstack`:

```bash
# из контейнера
docker compose exec postgres psql -U sibur -d chirpstack

# с хоста (если есть клиент psql)
psql "postgres://sibur:sibur@127.0.0.1:5433/chirpstack"
```

В DBeaver / DataGrip: host `127.0.0.1`, port `5433`, database `chirpstack`, user/password `sibur`/`sibur`. Таблицы смотри в schema `sibur` (не `public`).

Иерархия (уже засеяна init-скриптом):

```
productions → rooms → cabinets
instances (dev_eui → public.device) ←→ parameters → instance_parameters → measurements
measurement_point связывает шкаф и instance
```

Мост к LoRaWAN — колонка `instances.dev_eui` (= `public.device.dev_eui` у ChirpStack). После `provision` JOIN сходится:

```sql
-- кто у нас и когда ChirpStack видел устройство
select i.name, encode(i.dev_eui, 'hex') as deveui, d.last_seen_at
from sibur.instances i
left join public.device d on d.dev_eui = i.dev_eui;

-- записать измерение (роль sibur)
insert into sibur.measurements
  (instance_parameter_id, value_float, received_at, measured_at)
values (1, 22.3, now(), now());

-- пакеты LoRa — в другой database
-- \c chirpstack_as   (роль chirpstack_as)
-- select trim(dev_eui), f_port, time from event_up order by time desc limit 10;
```

Роль `chirpstack` schema `sibur` **не пишет** (и не должна) — так и задумано. Писать/менять таблицы `sibur.*` только под `sibur` (или `postgres`).

---

## На заводе

Эмулятор не запускаешь. На каждой реальной БС ставишь Gateway Bridge как в `edge/` (свой сертификат, CN = Gateway ID). В ChirpStack:

```bash
.venv/bin/python -m sibur_chirpstack add <настоящий DevEUI> \
    --app sibur-sim --profile si-23-485-ru864 --app-key <AppKey из конфигуратора>
```

Регион RU864, класс C, FPort опроса 2 и команд 4 — так на стенде. На первом живом кадре сверь, что так и есть.

Подробнее: [docs/zhelezo.md](docs/zhelezo.md).

---

## Тесты

```bash
.venv/bin/pytest -v tests/test_offline.py          # без Docker
.venv/bin/pytest -v tests/test_stand.py             # нужен поднятый стенд + одна БС + токен
.venv/bin/pytest -v tests/test_multi_gw.py          # две БС (см. выше)
```

---

## Файлы

| | |
| --- | --- |
| `docker-compose.yml` | ChirpStack, MQTT, Timescale, адаптер, Kafka |
| `configuration/postgresql/initdb/` | Timescale, schema `sibur`, DB `chirpstack_as` |
| `research/check_shared_db.sh` | sibur цел + JOIN + event_up |
| `edge/` | одна «БС» (поднимай несколько раз с разными `GW_ID` / `UDP_PORT`) |
| `sibur_chirpstack/` | CLI и Python API (gRPC + MQTT) |
| `research/sim.py` | эмулятор шкафа |
| `adapter/` | кадр Вега → регистры в MQTT (+ Kafka) |
| `configuration/adapter/polls.json` | какие регистры у какого DevEUI |
| `pki/` | CA и сертификаты БС (`./pki/gen-certs.sh [GW_ID…]`) |

Стоп: `docker compose down && (cd edge && docker compose down)`  
(для второй БС — ещё раз с её `GW_ID`).

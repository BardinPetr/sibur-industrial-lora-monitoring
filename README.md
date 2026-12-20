# Телеметрия LoRaWAN. Разработка и сборка поставок

| Задача | Порядок выполнения |
|---|---|
| Выпуск поставки | [1. Подготовка ПК](#setup) → [5. Сборка](#build) |
| Проверка приёма измерений | [1. Подготовка ПК](#setup) → [2. Запуск проекта](#dev) → [3. Симулятор](#sim) |
| Разработка распознавания карт | [1. Подготовка ПК](#setup) → [4. Сервис LLM](#llm) |
| Установка и работа на предприятии | [Руководство по развёртыванию и эксплуатации](DEPLOY.md) |

<a id="setup"></a>

## 1. Настройка окружения для разработки

1. Подготовить ПК с Linux x86-64, предпочтительно Ubuntu или Debian. Установить Git, клиент SSH, Bash, GNU coreutils, findutils, tar, gzip, sed, grep, curl.
2. Установить Docker Engine с Buildx и Compose по инструкции для [Ubuntu](https://docs.docker.com/engine/install/ubuntu/) или [Debian](https://docs.docker.com/engine/install/debian/). Предоставить пользователю доступ к Docker.
3. Обеспечить доступ к репозиторию по SSH, к Docker Hub, npm, PyPI и `artifacts.chirpstack.io`. Для симулятора дополнительно установить Python 3 и пакет `cryptography` (в Ubuntu и Debian — `python3-cryptography`).
4. Проверить окружение и получить исходный код. Для другой версии заменить `fix/intg` на нужную ветку или метку.

```bash
docker info --format '{{.OSType}}/{{.Architecture}}'
docker compose version
docker buildx version
git clone --branch fix/intg git@github.com:BardinPetr/sibur-industrial-lora-monitoring.git
cd sibur-industrial-lora-monitoring
git status --short --branch
```

Команды ниже выполнять из корня репозитория. Сборка поставок не требует запуска проекта, симулятора или доступа к LLM.

<a id="dev"></a>

## 2. Запуск проекта из исходного кода

1. Освободить порты TCP `5433`, `8080`, `8081`, `8090`, `8883`. Если уже есть `.env`, перейти к п. 4. Для существующего `data/` использовать исходный `.env`.
2. Скопировать шаблон и ограничить доступ к паролям.

```bash
cp .env.example .env
chmod 600 .env
```

3. В `.env` заполнить четыре пароля. Выбрать разные значения из латинских букв и цифр. Для локальной проверки остальные строки оставить без изменений. Переменные оболочки имеют приоритет над `.env`.

| Переменная | Пользователь PostgreSQL |
|---|---|
| `POSTGRES_PASSWORD` | `postgres` — создание баз и ролей |
| `CHIRPSTACK_DB_PASSWORD` | `chirpstack` — сервер LoRaWAN |
| `EVENTS_DB_PASSWORD` | `chirpstack_as` — события устройств |
| `TELEMETRY_DB_PASSWORD` | `telemetry` — пульт и обработка измерений |

4. Собрать образы, запустить службы и проверить готовность.

```bash
docker compose up -d --build --wait
docker compose ps -a
curl -fsS http://127.0.0.1:8081/api/health
```

5. Сверить [ответ сервера](DEPLOY.md#start). Открыть [пульт](http://127.0.0.1:8081/). Проверить три зелёных индикатора. При первом запуске структура предприятия пуста.

### Состав проекта

[docker-compose.yml](docker-compose.yml) задаёт службы, сети, порты и каталоги. В репозитории Compose автоматически подключает [docker-compose.override.yml](docker-compose.override.yml) с параметрами сборки и адресом ПК для локальных брокеров. В поставке остаётся один файл Compose.

| Службы | Назначение | Откуда берётся образ |
|---|---|---|
| `pult`, `gateway-issuer` | Интерфейс, API, выпуск сертификатов БС | `sibur-pult:local` из [pult/Dockerfile](pult/Dockerfile), контекст — корень репозитория |
| `server-init`, `pult-init` | Подготовка каталогов, сертификатов и ключа ChirpStack. Завершаются после инициализации | Тот же образ пульта |
| `worker` | Преобразование кадров и запись измерений | `sibur-transform:local` из [transform_service/Dockerfile](transform_service/Dockerfile), контекст — `transform_service/` |
| `scada-publisher`, `vertica-publisher` | Отправка MQTT и Kafka по включённым профилям | Тот же образ обработчика |
| `postgres`, `redis`, `mosquitto` | База TimescaleDB, Redis, внутренний MQTT | Готовые образы из Docker Hub |
| `chirpstack`, `chirpstack-rest-api` | Сервер LoRaWAN и REST API | Готовые образы из Docker Hub |

### Настройка и отладка

- По умолчанию внешняя отправка отключена. Перед сменой `COMPOSE_PROFILES` выполнить `docker compose --profile '*' down`, иначе прежний отправитель может продолжить работу. Заполнить [параметры подключений](DEPLOY.md#receivers) в корневом `.env`. Для брокеров на ПК разработчика использовать `host.docker.internal` и порт, доступный из Docker.
- После изменения кода выполнить `docker compose up -d --build --wait`. После изменения настроек достаточно `docker compose up -d --wait`. Уровень журнала задаёт `LOG_LEVEL`.
- Проверка конфигурации — `docker compose config -q`. Список образов — `docker compose config --images`.
- Просмотр журнала — `docker compose logs --tail 50 -f pult worker`. Выход — Ctrl+C.
- Проверка скриптов без запуска служб — `python3 -m unittest discover -s scripts/tests` (Python 3.11 или новее).
- Остановка — `docker compose --profile '*' down`. Состояние остаётся в `data/`. Для чистого прогона использовать новый клон.

<a id="sim"></a>

## 3. Запуск симулятора

1. Запустить проект по разделу 2. Оставить `MQTT_TLS_BIND=127.0.0.1`, `MQTT_SERVER_NAME=localhost`, `WEB_BIND=127.0.0.1`. Освободить UDP `1700`.
2. Для проверки карты CR110 создать [структуру предприятия](DEPLOY.md#structure) с кодами `AGHK → PIR → 4400 → CR110`. [Импортировать](DEPLOY.md#import) файл `pult/tests/fixtures/cr110.yaml`. Для проверки без своей карты пропустить этот шаг.
3. В пульте открыть **Шлюзы**. Ввести тестовый Gateway ID `0102030405060708`, нажать **Добавить**. Для существующей станции нажать **Архив БС**.
4. Выбрать **Локальный симулятор** и архитектуру `x86_64`. Для загруженной карты выбрать `aghk.pir.4400.cr110` (20 опросов, 138 точек). Нажать **Скачать архив**.
5. Сохранить архив под именем `sim-test.tar.gz` в корне проекта. Запустить на том же ПК, оставив терминал открытым.

```bash
python3 -c 'import cryptography'
python3 -m emulator.run_bundle ./sim-test.tar.gz
```

6. Дождаться сообщения «MQTT подключён» и первого цикла опроса. Проверить [измерения](DEPLOY.md#diagnostics). Для CR110 найти `aghk.pir.4400.cr110.cc01.temp`.
7. Остановить симулятор сочетанием Ctrl+C. После изменения карты или БС скачать новый архив. Одновременно запускать только один симулятор этой пары СИ-23.

Адрес MQTT, сертификат и ключи входят в архив. При выборе помещения симулятор использует его карту и теги. Вариант «Отдельная тестовая карта» создаёт свои точки. При включённой отправке тестовые значения попадут к получателям. Использовать только тестовые подключения.

<a id="llm"></a>

## 4. Запуск и отладка сервиса LLM

1. На ПК с интернетом освободить TCP `18082`. Перейти в `map-service/`. Копировать шаблон только при отсутствии `.env`.

```bash
cd map-service
cp .env.example .env
chmod 600 .env
```

2. Заполнить [переменные провайдера](DEPLOY.md#provider). Для одной попытки задать `PULT_MAP_MAX_CALLS=1`.
3. В `map-service/` собрать и запустить службу `recognize`. Файл [compose.override.yaml](map-service/compose.override.yaml) задаёт сборку `sibur-map:local` по [Dockerfile](map-service/Dockerfile) из корня репозитория.

```bash
docker compose up -d --build --wait
curl -fsS http://127.0.0.1:18082/api/maps/status
```

4. Проверить `"enabled":true`, имя узла и модель. Выполнить [контрольный пример](DEPLOY.md#recognition).
5. Для отладки выполнить `docker compose logs --tail 50 recognize`. Ошибки ответа провайдера отображаются в браузере. После изменения кода повторить п. 3. После изменения `.env` выполнить `docker compose up -d --wait`.
6. Остановить сервис и вернуться в корень проекта.

```bash
docker compose down
cd ..
```

<a id="build"></a>

## 5. Сборка поставок

1. Выполнить `git status --short --branch` и `git rev-parse HEAD`. Зафиксировать версию. Скрипты используют файлы рабочего каталога, включая локальные изменения.
2. Выполнить команду для каждого требуемого комплекта.

| Комплект | Команда | Каталог результата |
|---|---|---|
| Сервер предприятия, семь образов | `./scripts/make-dist.sh` | `dist/sibur-core-ГГГГММДД-ЧЧММСС/` |
| Распознавание карт, один образ | `./scripts/make-map-dist.sh` | `dist/sibur-map-ГГГГММДД-ЧЧММСС/` |

3. В каждом полученном каталоге выполнить `sha256sum -c *.tar.gz.sha256`. Ожидается `OK`.
4. Передать каталог целиком. В каждом комплекте три файла — архив `.tar.gz`, контрольная сумма `.tar.gz.sha256` и `DEPLOY.md`. Копия руководства также находится в архиве.

Рабочие файлы `.env`, базы, ключи, симулятор и демостенды в поставку не входят.

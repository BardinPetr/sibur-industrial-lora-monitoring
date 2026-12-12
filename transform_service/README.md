# Преобразование Modbus в измерения PostgreSQL

Сервис принимает блок 16-битных слов по MQTT, выбирает версию шаблона по месту и времени опроса, запускает Starlark для каждого параметра и сохраняет измерения в PostgreSQL и JSON.

![Исходная схема команды](docs/database.jpg)

## Модель данных

DDL находится в `service/schema.sql`, схема PostgreSQL называется `telemetry`. Семь таблиц с изображения дополнены `device_setting`, которая связывает DevEUI и номер настройки с экземпляром шаблона. Их ORM-модели объявлены в `service/db_models.py`; чтение конфигурации, заполнение демонстрационными данными и запись измерений используют SQLAlchemy.

| Таблицы | Назначение |
|---|---|
| location | Физическое место, его иерархия, тип и описание. |
| unit | Справочник единиц измерения. |
| parameter | Версия параметра и его преобразования; parent_id хранит предыдущую версию. transform_config хранит Starlark в `source`, номер библиотеки, выходной ключ и код шаблона параметра. |
| template | Версия шаблона с self-ссылкой на предыдущую версию. |
| slot | Позиция параметра в версии шаблона и смещение Modbus. |
| instance | Привязка версии шаблона к месту на период действия с базовым адресом Modbus. |
| device_setting | Связь DevEUI/имени устройства и номера setting с экземпляром, размером блока, порядком слов и периодом действия. |
| measurement | Значение слота с временем получения и временем измерения. |

`location.type` поддерживает enterprise, plant, workshop, room и cabinet; `parameter.data_type` — double и boolean; `parameter.raw_data_type` — int16, uint16 и uint32. Выходной ключ и код шаблона параметра хранятся в JSONB `transform_config`, так как на диаграмме для них нет отдельных колонок.

Для режима PostgreSQL маршруты и привязки загружаются из YAML через вкладку «Устройства» пульта: выбери устройство ChirpStack и импортируй карту. Каждый setting получает шаблон, параметры, место и запись в `device_setting`; преобразователь находит настройку по DevEUI и её номеру. Режим `fixture` по-прежнему использует демонстрационные маршруты из `service/fixtures.py`. Идентификатор входного события отсутствует в схеме: повторы проверяются по файлам JSON, но восстановить атомарно результат при сбое между фиксацией измерений и записью файла без дополнительного поля или таблицы невозможно.

## Запуск демонстрации

Из каталога проекта запусти изолированный Compose-проект с пустым томом. Команды запускают PostgreSQL, загружают конфигурацию, включают обработчик и отправляют 24 события.

```bash
export COMPOSE_PROJECT_NAME=sibur-v3
export TEMPLATE_BACKEND=postgres
docker compose --profile postgres up -d --wait db
docker compose build worker
docker compose run --rm --no-deps worker python -m service seed-demo
docker compose up -d --wait worker
docker compose exec -T worker python -m service publish-demo
docker compose exec -T worker python -m tests.verify_demo /data --wait 30
docker compose exec -T db psql -U demo -d templates -c 'SELECT count(*) FROM telemetry.measurement'
docker compose cp worker:/data/decoded ./decoded
```

Ожидается 152 строки и 24 файла. Повторная отправка при наличии созданного JSON-файла не добавляет измерений. Для каждого события его измерения записываются одной ORM-транзакцией. Схема на изображении не содержит журнала событий, поэтому при аварии после коммита БД, но до записи JSON возможна повторная вставка измерений.

Для запуска только с массивами установи TEMPLATE_BACKEND=fixture и используй отдельный Compose-проект. В этом режиме обработчик пишет файлы локально и доступ к PostgreSQL не требуется.

## Пример чтения

```sql
SELECT l.code AS location_code, p.transform_config->>'output_key' AS output_key,
       m.value, u.code AS unit_code,
       m.measured_at, m.received_at
FROM telemetry.measurement m
JOIN telemetry.instance i ON i.id = m.instance_id
JOIN telemetry.location l ON l.id = i.location_id
JOIN telemetry.slot s ON s.template_id = i.template_id AND s.slot_number = m.slot_number
JOIN telemetry.parameter p ON p.id = s.parameter_id
LEFT JOIN telemetry.unit u ON u.id = p.unit_id
WHERE l.code = 'CC01' AND p.transform_config->>'output_key' = 'temperature_c'
ORDER BY m.measured_at;
```

Для первого тестового опроса CC01 слово 2350 даёт 23.5 °C. В `examples/revise_cc01.sql` приведён пример выпуска версии с поправкой +1 °C. Переключение назначено на 11 ноября 2026 года, 00:00 UTC. Запоздалое событие за 10 ноября использует старую версию.

## Переход с v2

Для миграции прежней конфигурации v2 используй `migrations/from_v2.sql` на копии базы. Схема на изображении не содержит таблиц маршрутов, поэтому пользовательские MQTT-маршруты после переноса нужно сверить с `service/fixtures.py`. Не запускай заполнение демоданными поверх существующей базы: сервис принимает только пустую схему или схему с семью таблицами диаграммы и `device_setting`.

## Файлы проекта

- service/mqtt_io.py и service/core.py — транспорт, проверка входа, обработка и запись JSON.
- service/db_models.py и service/templates.py — ORM-модели, чтение конфигурации, транзакционная запись измерений и заполнение демоданными.
- service/star_worker.py и service/stdlib/ — выполнение одного скрипта на параметр с общей библиотекой.
- examples/messages.json и examples/decoded.json — тестовый вход и выход.
- tests/ и examples/verification.md — проверки и сведения о прогоне.

Сервис принимает как нормализованный топик `sibur/modbus/<device_id>/<poll_id>`, так и ChirpStack uplink `application/<application_id>/device/<dev_eui>/event/up`. Vega-кадры разбираются по `reason`: `13` использует общий 7-байтовый заголовок, `4` — заголовок с адресом стартового регистра, `5` — временную метку и общий заголовок, `6` — временную метку и адрес стартового регистра. При наличии исходного Base64-поля `data` заголовок и chunk читаются из бинарного кадра; метаданные `object` сверяются с ним, включая совместимость со старым декодером, который применял общий заголовок к `reason = 6`. Фрагменты собираются по DevEUI и setting с проверкой индексов и итогового размера. Собранные байты разбираются как 16-битные регистры, Modbus read response без CRC или Modbus RTU read response с проверкой CRC. Неполные сообщения остаются в памяти до получения следующих частей или истечения тайм-аута. Для PostgreSQL `object.setting` ищется в `telemetry.device_setting` по DevEUI; нормализованный топик ищется по имени устройства и poll ID. В режиме `fixture` соответствия по-прежнему задаются в `service/fixtures.py`. Параметры подключения задаются через `DATABASE_URL`, `MQTT_HOST`, `MQTT_PORT`, `MQTT_USERNAME`, `MQTT_PASSWORD`, `MQTT_TLS` и `MQTT_CA_FILE`. При использовании отдельной роли обработчику нужны USAGE на схему, SELECT на location, unit, parameter, template, slot, instance и device_setting, INSERT на measurement и USAGE на его identity sequence. Запуск `seed-demo` дополнительно требует права создавать объекты схемы и записывать демонстрационные данные.

Подробные логи и исходные MQTT-payload выводятся в консоль; payload ограничен первыми 64 KiB с пометкой об обрезке. Отказы не сохраняются в `rejected/*.json`. Уровень по умолчанию — `DEBUG`, его можно изменить переменной `LOG_LEVEL`. Для просмотра логов Compose используй `docker compose logs -f worker`. Успешные результаты по-прежнему сохраняются как JSON в `decoded/`.

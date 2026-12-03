# Преобразование Modbus в измерения PostgreSQL

Сервис принимает блок 16-битных слов по MQTT, выбирает версию шаблона по месту и времени опроса, запускает Starlark для каждого параметра и сохраняет измерения в PostgreSQL и JSON.

![Исходная схема команды](docs/database.jpg)

## Модель данных

DDL находится в `service/schema.sql`, схема PostgreSQL называется `telemetry`. В ней все 11 таблиц диаграммы.

| Таблицы | Назначение |
|---|---|
| location | Физический объект с кодом, именем, типом и ссылкой на родителя. |
| unit, parameter | Единицы и семантические параметры с типом результата. |
| parameter_template, parameter_template_version | Семейство и версия преобразования одного параметра. JSONB transform_config содержит текст Starlark в source и номер стандартной библиотеки в library_version. |
| template, template_version | Семейство и версия раскладки объекта. parent_version_id сохраняет происхождение. |
| template_parameter | Поле раскладки с таблицей Modbus, смещением и ссылкой на версию преобразования. |
| template_instance | Назначение версии конкретному location на полуоткрытый интервал [valid_from, valid_to). Пустой конец означает открытый интервал. Пересечение интервалов для одного location запрещено. |
| instance_parameter | Ссылка на конкретное поле конкретного экземпляра. PostgreSQL создаёт строки при добавлении экземпляра. Составные внешние ключи проверяют принадлежность одной версии раскладки. |
| measurement | Одна строка на показание. received_at — время начала обработки сервисом, measured_at — observed_at из входа. Для логических показаний DOUBLE PRECISION содержит 0 или 1, JSON сохраняет boolean. |

### Дополнения к изображению

В отдельные таблицы вынесены маршрутизация MQTT (`poll_route`), диапазоны опросов (`poll_block`) и результаты обработанных событий для повторной доставки (`processed_event`). Технические поля сохраняют выходной ключ параметра, код блока, базовый адрес, порядок слов, причину изменения и признак публикации. После создания экземпляра маршрут ищется по паре device_id и poll_id, затем по observed_at выбирается экземпляр. Ошибка при отсутствии действующей конфигурации записывается в rejected/.

Списки enum на рисунке не раскрыты. В реализации location_kind включает enterprise, plant, workshop, room, cabinet. Результаты используют double и boolean. Сырые значения используют int16, uint16 и uint32, регистровые таблицы — holding и input. Демонстрационные блоки отнесены к holding. Конкретную таблицу на оборудовании определяет конфигурация опроса. Для запуска поверх существующей БД команды потребуется сверить физический DDL, имена схем и значения enum.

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

Ожидается 152 строки и 24 файла. После повторной отправки тех же событий количество сохраняется. В режиме postgres регистрация события и вставка всех его измерений происходят в одной транзакции. Затем подписчик записывает JSON и подтверждает доставку. Если процесс остановится между фиксацией БД и записью файла, повторная доставка восстановит файл из сохранённого результата. Каждому событию нужен стабильный event_id и одинаковые байты при повторе.

Для запуска только с массивами установи TEMPLATE_BACKEND=fixture и используй отдельный Compose-проект. В этом режиме обработчик пишет файлы локально и доступ к PostgreSQL не требуется.

## Пример чтения

```sql
SELECT l.code AS location_code, tp.output_key, m.value, u.code AS unit_code,
       m.measured_at, m.received_at
FROM telemetry.measurement m
JOIN telemetry.instance_parameter ip ON ip.id = m.instance_parameter_id
JOIN telemetry.template_instance i ON i.id = ip.template_instance_id
JOIN telemetry.location l ON l.id = i.location_id
JOIN telemetry.template_parameter tp ON tp.id = ip.template_parameter_id
JOIN telemetry.parameter_template_version pv ON pv.id = tp.parameter_template_version_id
JOIN telemetry.parameter p ON p.id = pv.parameter_id
LEFT JOIN telemetry.unit u ON u.id = p.unit_id
WHERE l.code = 'CC01' AND tp.output_key = 'temperature_c'
ORDER BY m.measured_at;
```

Для первого тестового опроса CC01 слово 2350 даёт 23.5 °C. В `examples/revise_cc01.sql` приведён пример выпуска версии с поправкой +1 °C. Переключение назначено на 11 ноября 2026 года, 00:00 UTC. Запоздалое событие за 10 ноября использует старую версию.

## Переход с v2

Для существующей конфигурации v2 выполни на копии базы `psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f migrations/from_v2.sql` из корня проекта. Выполняй перенос при остановленных изменениях конфигурации и до seed-demo. Скрипт создаёт telemetry и копирует конфигурацию transform_config в одной транзакции. Переносятся версии, родительские связи, места, поля и маршруты. В v2 отсутствовали даты назначения, поэтому перенесённые текущие привязки получают открытый интервал от минус бесконечности. Даты создания версий при переносе отражают время миграции. Сохранённые в v2 файлы остаются историческим архивом. Для v3 используй отдельный выходной том. История измерений наполняется при обработке событий v3.

## Файлы проекта

- service/mqtt_io.py и service/core.py — транспорт, проверка входа, обработка и запись JSON.
- service/templates.py — чтение конфигурации, транзакционная запись измерений и заполнение демоданными.
- service/star_worker.py и service/stdlib/ — выполнение одного скрипта на параметр с общей библиотекой.
- examples/messages.json и examples/decoded.json — тестовый вход и выход.
- tests/ и examples/verification.md — проверки и сведения о прогоне.

Сервис принимает как нормализованный топик `sibur/modbus/<device_id>/<poll_id>`, так и ChirpStack uplink `application/<application_id>/device/<dev_eui>/event/up`. Для ChirpStack он использует `deduplicationId`, `time`, `deviceInfo.deviceName` и `object.words`; нулевой сдвиг слов сопоставляется с началом блока выбранного шаблона. Настройка из `object.setting` (индекс с нуля) выбирает poll для данного `deviceName` по карте `DEVICE_SETTINGS` в `service/fixtures.py`; соответствие повторяет `emulator/configuration/adapter/polls.json`. Для многопакетного uplink требуется предварительная сборка полного `object.words`; неполные пакеты отклоняются. Параметры подключения задаются через `DATABASE_URL`, `MQTT_HOST`, `MQTT_PORT`, `MQTT_USERNAME`, `MQTT_PASSWORD`, `MQTT_TLS` и `MQTT_CA_FILE`. При использовании отдельной роли обработчику нужны USAGE на схему, SELECT на конфигурацию и журнал событий, INSERT на measurement и processed_event, а также доступ к последовательности measurement.

# Kafka → Vertica

Автономное демо для Docker Compose на Linux x86-64. Python каждые 5 секунд отправляет в Kafka по три измерения от 100 шкафов. Vertica раз в минуту забирает накопившиеся сообщения из топика `measurements`.

## Запуск и просмотр батчей

Выполните из этой папки

```bash
docker compose up --build -d --wait
./batches.sh
```

Каждая строка на экране — одна завершённая загрузка в Vertica. Обычно это **3 600 строк за минуту**. Первый батч может быть меньше. Экран обновляется каждые 5 секунд. `Ctrl+C` закрывает просмотр, генератор продолжает работать.

Чтобы увидеть сами измерения, выполните

```bash
docker compose exec vertica /opt/vertica/bin/vsql -U dbadmin -d demo -c 'SELECT * FROM measurements LIMIT 6'
```

Число шкафов и интервал задаются в [producer.py](producer.py). После изменения повторите команду запуска.

## Остановка

`docker compose stop` останавливает стенд и сохраняет данные. `docker compose down` удаляет контейнеры и данные демо.

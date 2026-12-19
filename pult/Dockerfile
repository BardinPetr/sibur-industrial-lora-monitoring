# Пульт ChirpStack: собираем React-фронт, раздаём через FastAPI-бэкенд.
# Контекст сборки — КОРЕНЬ репозитория (нужны emulator/sibur_chirpstack и codecs).
FROM node:20-alpine AS ui
WORKDIR /fe
COPY pult/frontend/package.json pult/frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY pult/frontend/ ./
RUN npm run build

FROM python:3.12-slim
WORKDIR /app
COPY pult/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
COPY emulator/sibur_chirpstack/ ./sibur_chirpstack/
COPY emulator/configuration/codecs/ ./configuration/codecs/
COPY pult/backend/ ./backend/
COPY transform_service/service/star_worker.py /transform_service/service/star_worker.py
COPY transform_service/service/stdlib/ /transform_service/service/stdlib/
COPY --from=ui /fe/dist/ ./static/
ENV STATIC_DIR=/app/static
# backend/main.py делает "import db / import live" — модули лежат рядом с ним
ENV PYTHONPATH=/app/backend
EXPOSE 8080
CMD ["python", "-m", "uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8080"]

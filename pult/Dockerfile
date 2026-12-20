# Пульт ChirpStack: собираем React-фронт, раздаём через FastAPI-бэкенд.
# Контекст сборки — КОРЕНЬ репозитория.
FROM node:20-alpine AS ui
WORKDIR /fe
COPY pult/frontend/package.json pult/frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY pult/frontend/ ./
RUN npm run build

FROM python:3.12-slim AS bridges
WORKDIR /build
COPY gateway/releases.py ./
RUN python releases.py /opt/bridges

FROM python:3.12-slim
WORKDIR /app
COPY pult/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
COPY pult/sibur_chirpstack/ ./sibur_chirpstack/
COPY pult/configuration/codecs/ ./configuration/codecs/
COPY pult/server_setup.py ./
COPY --from=bridges /opt/bridges/ /opt/bridges/
COPY gateway/ ./gateway/
COPY transform_service/service/stdlib/ ./transform_service/service/stdlib/
COPY transform_service/service/star_worker.py transform_service/service/addressing.py ./transform_service/service/
COPY transform_service/service/fixtures.py transform_service/service/templates.py transform_service/service/db_models.py transform_service/service/model.py ./transform_service/service/
COPY pult/backend/ ./backend/
COPY --from=ui /fe/dist/ ./static/
ENV STATIC_DIR=/app/static
# backend/main.py делает "import db / import live" — модули лежат рядом с ним
ENV PYTHONPATH=/app/backend
EXPOSE 8080
CMD ["python", "-m", "uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8080"]

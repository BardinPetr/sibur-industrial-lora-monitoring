FROM python:3.12-slim
WORKDIR /app
COPY pult/requirements-map.txt ./
RUN pip install --no-cache-dir -r requirements-map.txt
COPY pult/backend/map_documents.py pult/backend/map_schema.py pult/backend/map_web.py pult/backend/modbus_layout.py pult/backend/portable_map.py pult/backend/recognize_map.py ./backend/
COPY pult/frontend/map-web.html pult/frontend/map-web.js ./frontend/
COPY pult/frontend/src/styles.css ./frontend/src/
ENV PYTHONPATH=/app/backend PYTHONDONTWRITEBYTECODE=1
USER 65534:65534
CMD ["python", "-m", "uvicorn", "map_web:app", "--host", "0.0.0.0", "--port", "18082", "--no-proxy-headers", "--no-access-log"]

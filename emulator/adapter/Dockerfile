FROM python:3.12-slim
RUN pip install --no-cache-dir paho-mqtt==2.1.0 confluent-kafka==2.6.1
WORKDIR /app
COPY adapter/adapter.py ./adapter.py
COPY sibur_chirpstack/vega.py ./vega.py
USER nobody
CMD ["python", "-u", "adapter.py"]

FROM python:3.14-slim-bookworm
RUN pip install --no-cache-dir confluent-kafka==2.13.2
COPY producer.py /
CMD ["python", "/producer.py"]

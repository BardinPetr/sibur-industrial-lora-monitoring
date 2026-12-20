"""Настройки подключения к ChirpStack: из переменных окружения, со значениями по умолчанию для стенда.

    CHIRPSTACK_API         адрес gRPC API (тот же порт, что и веб-интерфейс), по умолчанию localhost:8080
    CHIRPSTACK_API_TLS     1 = gRPC поверх TLS (на стенде выключено)
    CHIRPSTACK_TOKEN       API-ключ (admin или ключ тенанта)
    CHIRPSTACK_TOKEN_FILE  файл с ключом, если CHIRPSTACK_TOKEN не задан; по умолчанию research/api_token.txt
    MQTT_HOST / MQTT_PORT  брокер, в который ChirpStack публикует события приложений (стенд: localhost:1883)
"""
import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _token() -> str:
    tok = os.getenv("CHIRPSTACK_TOKEN", "").strip()
    if tok:
        return tok
    path = Path(os.getenv("CHIRPSTACK_TOKEN_FILE", ROOT / "research" / "api_token.txt"))
    return path.read_text().strip() if path.exists() else ""


@dataclass
class Settings:
    api: str = field(default_factory=lambda: os.getenv("CHIRPSTACK_API", "localhost:8080"))
    api_tls: bool = field(default_factory=lambda: os.getenv("CHIRPSTACK_API_TLS", "0") == "1")
    token: str = field(default_factory=_token)
    mqtt_host: str = field(default_factory=lambda: os.getenv("MQTT_HOST", "localhost"))
    mqtt_port: int = field(default_factory=lambda: int(os.getenv("MQTT_PORT", "1883")))

"""SCADA receives one snapshot of fresh fields per changed cabinet."""
from ..latest import LatestRepository
from .serializer import topic_for


class ScadaRepository(LatestRepository):
    destination = "scada"
    full_snapshot = True

    def validate_routes(self, topic_template):
        """A fixed prefix must never merge two different cabinets on one topic."""
        topics = {}
        for path in self.metadata.paths:
            try:
                topic = topic_for(path, topic_template)
            except KeyError as exc:
                raise ValueError(f"Нет уровня {exc} для MQTT у {path}") from exc
            owner = topics.setdefault(topic, path)
            if owner != path:
                raise ValueError(f"Совпали темы MQTT у {path} и {owner}: {topic}. "
                                 "Проверьте SCADA_TOPIC_TEMPLATE.")

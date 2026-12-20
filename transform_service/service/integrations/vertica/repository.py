"""Latest measurements shaped for the Vertica Kafka loader (tag/value/unit rows)."""
from ..latest import LatestRepository


def legacy_tag(cabinet, key):
    return f"{cabinet}.{key}".lower()


def build_rows(cabinets, unit_for, tag_for=legacy_tag):
    """Keep the original position spelling for a configured enterprise path."""
    rows = []
    for cabinet, values in cabinets.items():
        for key, value in values.items():
            rows.append({
                "tag": tag_for(cabinet, key),
                "value": value,
                "unit": unit_for(cabinet, key) or "",
            })
    return rows


class VerticaRepository(LatestRepository):
    destination = "vertica"

    def tag_for(self, cabinet, key):
        pos = self.pending[cabinet, key]
        meta = self.metadata.get(pos["instance_id"], pos["slot_number"])
        return meta.tag or legacy_tag(cabinet, key)

    def rows(self, now):
        return build_rows(self.get_latest_by_cabinet(now), self.metadata.unit_for, self.tag_for)

"""Latest measurements shaped for the Vertica Kafka loader (tag/value/unit rows)."""
from ..scada.repository import ScadaRepository


def build_rows(cabinets, unit_for):
    """Flatten {cabinet: {key: value}} into Kafka rows; tag = cabinet.key (lowercase)."""
    rows = []
    for cabinet, values in cabinets.items():
        for key, value in values.items():
            rows.append({
                "tag": f"{cabinet}.{key}".lower(),
                "value": value,
                "unit": unit_for(cabinet, key) or "",
            })
    return rows


class VerticaRepository(ScadaRepository):
    """Reuses the SCADA latest-value reader and adds units for the Vertica tags."""

    def rows(self, now):
        return build_rows(self.get_latest_by_cabinet(now), self.metadata.unit_for)
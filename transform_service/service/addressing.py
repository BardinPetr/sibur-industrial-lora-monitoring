"""One source of addressing for the operator panel and both publishers."""

# Levels in existing databases: plant = производство, workshop = титул.
ROOM_LEVELS = ["enterprise", "plant", "workshop", "room"]
CABINET_LEVELS = [*ROOM_LEVELS, "cabinet"]

LOCATION_PATHS = """
WITH RECURSIVE paths AS (
    SELECT id, ARRAY[lower(code)] AS codes, ARRAY[CAST(type AS text)] AS kinds
    FROM telemetry.location WHERE parent_id IS NULL
    UNION ALL
    SELECT l.id, paths.codes || lower(l.code), paths.kinds || CAST(l.type AS text)
    FROM telemetry.location l JOIN paths ON l.parent_id = paths.id
)
"""


def object_path(codes, kinds):
    if kinds in (ROOM_LEVELS, CABINET_LEVELS):
        return ".".join(codes)
    return None


def topic_for(path, topic_template):
    parts = path.lower().split(".")
    if len(parts) in (4, 5):
        enterprise, plant, title, room = parts[:4]
        cabinet = parts[4] if len(parts) == 5 else "room"
        return topic_template.format(enterprise=enterprise, plant=plant, title=title,
                                     room=room, cabinet=cabinet)
    # Previously configured single-room installations and simulator fixtures.
    return topic_template.format(cabinet=path.lower())

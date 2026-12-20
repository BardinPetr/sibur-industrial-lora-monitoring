"""Set ROOMS_TEST_DATABASE_URL only for a dedicated local test database."""
import os
from pathlib import Path
import sys
import unittest

import psycopg
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pult/backend"))
import rooms
import structure as st


class RoomTests(unittest.TestCase):
    def test_hierarchy(self):
        for parent, kind in [(None, "enterprise"), ("enterprise", "plant"),
                             ("plant", "workshop"), ("workshop", "room"), ("room", "cabinet")]:
            rooms._check_level(parent, kind)
        for parent, kind in [(None, "cabinet"), ("enterprise", "room"), ("plant", "room"), ("plant", "cabinet"),
                             ("room", "room"), ("cabinet", "enterprise")]:
            with self.assertRaises(st.StructureError):
                rooms._check_level(parent, kind)

    def test_series_checks_complete_intervals(self):
        def row(name, base):
            return rooms.CabinetIn(name=name, base_address=base)

        rooms._validate_series([row("A", 0), row("B", 2), row("C", 65534)], 2, [])
        for group in [[row("A", 0), row("B", 1)], [row("A", 0), row("a", 16)],
                      [row("A", 65535)], [row("A", -1)], [row("A", 31)]]:
            with self.subTest(group=group), self.assertRaises(st.StructureError):
                rooms._validate_series(group, 2, [dict(location_id=1, location_name="Датчики", base_address=32, words=2)])


DSN = os.getenv("ROOMS_TEST_DATABASE_URL")


@unittest.skipUnless(DSN, "requires dedicated ROOMS_TEST_DATABASE_URL")
class RoomsPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT / "transform_service"))
        from service.templates import seed_demo
        seed_demo(DSN)

    def test_create_series_copy_and_replace(self):
        url = patch.object(rooms.db, "DATABASE_URL", DSN)
        url.start()
        self.addCleanup(url.stop)

        def create(name, kind, parent=None):
            return rooms.structure_add(rooms.LocationIn(name=name, code=uuid4().hex[:8], type=kind, parent_id=parent))

        def children(parent):
            nodes = rooms.structure_get()
            while nodes:
                for n in nodes:
                    if n["id"] == parent:
                        return n["children"]
                nodes = [c for n in nodes for c in n["children"]]
            self.fail("parent not found")

        enterprise = create("Завод " + uuid4().hex[:8], "enterprise")["id"]
        plant = create("Производство", "plant", enterprise)
        title = create("Титул", "workshop", plant["id"])["id"]
        room = create("Аппаратная", "room", title)
        self.assertEqual(room["children"], [])
        self.assertEqual(room["instances"], [])
        with self.assertRaises(HTTPException):
            create("Шкаф", "cabinet", enterprise)
        with psycopg.connect(DSN) as conn:
            templates = {t["code"]: t for t in st.read_templates(conn)}
        template_id = templates["cc_environment"]["id"]
        st.assign_template(DSN, room["id"], templates["room_environment"]["id"], 0)

        def series(*cabinets):
            return rooms.create_series(room["id"], rooms.SeriesIn(
                template_id=template_id, cabinets=[
                    rooms.CabinetIn(name=name, base_address=base) for name, base in cabinets
                ]
            ))

        series(("CC01", 256), ("CC02", 320))
        original = children(title)[0]
        self.assertEqual(len(original["children"]), 2)
        cabinet = next(c for c in original["children"] if c["name"] == "CC01")
        instance = cabinet["instances"][0]["id"]
        st.bind_device(DSN, uuid4().hex[:16], "СИ-23", 2, instance, "low_first", 4, None)
        with self.assertRaises(HTTPException):
            series(("CC03", 258))  # Reserved by the poll
        with self.assertRaises(HTTPException):
            series(("CC03", 2))  # Occupied by room sensors
        with self.assertRaises(HTTPException):
            series(("CC03", 400), ("CC02", 500))
        original = children(title)[0]
        self.assertEqual(len(original["children"]), 2)  # No partial insert
        old = next(c for c in original["children"] if c["name"] == "CC01")["instances"][0]
        replacement = rooms.ReplacementIn(template_id=template_id, base_address=512, expected_setting_ids=[])
        with self.assertRaises(HTTPException) as exc:
            rooms.replace_assignment(instance, replacement)
        self.assertEqual(exc.exception.status_code, 409)
        replacement.expected_setting_ids = [old["settings"][0]["id"]]
        rooms.replace_assignment(instance, replacement)
        new_id = rooms.copy_room(room["id"], rooms.CopyIn(parent_id=title, name="Копия", code="CR111"))["id"]
        nodes = {n["id"]: n for n in children(title)}
        source = next(c for c in nodes[room["id"]]["children"] if c["name"] == "CC01")
        self.assertEqual(source["instances"][0]["settings"][0]["word_order"], "low_first")
        copy = nodes[new_id]
        self.assertEqual(len(copy["children"]), 2)
        self.assertEqual(copy["instances"][0]["template_id"], templates["room_environment"]["id"])
        copied = next(c for c in copy["children"] if c["name"] == "CC01")
        self.assertEqual(copied["code"], source["code"])
        self.assertEqual(copy["code"], "CR111")
        self.assertEqual(len(copied["instances"]), 1)
        self.assertEqual(copied["instances"][0]["base_address"], 512)
        self.assertEqual(copied["instances"][0]["settings"], [])

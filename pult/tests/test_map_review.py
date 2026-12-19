"""Integration tests need a separate MAP_TEST_DATABASE_URL."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "pult/backend"), str(ROOT / "transform_service")]
from map_documents import Group
import map_review as review
import rooms
import structure as st


def series(count=2, start=256):
    return Group(prefix="CC", first=1, count=count, start=start, step=16, fields=[
        dict(offset=0, key="temp", type="int16", unit="°C", scale=.01),
        dict(offset=1, key="door", type="bit", bit=0),
        dict(offset=1, key="leak", type="bit", bit=1),
    ])


class DocumentTests(unittest.TestCase):
    def test_check_offsets_and_bits(self):
        self.assertEqual(list(review.expand([series()])), ["CC01", "CC02"])
        for attr, value in (("step", 1), ("start", 65535)):
            with self.assertRaises(st.StructureError):
                review.expand([series().model_copy(update={attr: value})])
        group = series()
        group.fields[2].bit = 0
        with self.assertRaises(st.StructureError):
            review.expand([group])


DSN = os.getenv("MAP_TEST_DATABASE_URL")


@unittest.skipUnless(DSN, "dedicated map test database required")
class ReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from service.templates import seed_demo
        seed_demo(DSN)

    def test_diff_cutover_noop_and_stale_selection(self):
        with patch.object(rooms.db, "DATABASE_URL", DSN):
            root = rooms.structure_add(rooms.LocationIn(name=uuid4().hex, type="enterprise"))
            room = rooms.structure_add(rooms.LocationIn(name="CR110", type="room", parent_id=root["id"]))
            rid = room["id"]

            def cabinets():
                tree = st.structure_tree(DSN)
                return next(n for n in tree if n["id"] == root["id"])["children"][0]["children"]

            draft = review.Draft(room_id=rid, groups=[series()])
            token = review.preview(draft)["token"]
            self.assertEqual(cabinets(), [])
            first = review.Selection(**draft.model_dump(), selected=["CC01", "CC02"], token=token)
            review.apply(first)
            with self.assertRaises(HTTPException) as stale:
                review.apply(first)
            self.assertEqual(stale.exception.status_code, 409)
            self.assertEqual([r["status"] for r in review.preview(draft)["rows"]], ["same", "same"])
            by_name = {c["name"]: c for c in cabinets()}
            a = by_name["CC01"]["instances"][0]
            b = by_name["CC02"]["instances"][0]
            self.assertEqual(a["template_id"], b["template_id"])
            changed = review.Draft(room_id=rid, groups=[series(count=1, start=320)])
            old = review.preview(changed)
            eui = uuid4().hex[:16]
            st.bind_device(DSN, eui, "demo", 1, a["id"], "low_first", 4)
            selected = review.Selection(**changed.model_dump(), token=old["token"], selected=["CC01"])
            with self.assertRaises(HTTPException):
                review.apply(selected)
            current = review.preview(changed)
            self.assertEqual([r["status"] for r in current["rows"]], ["changed", "absent"])
            self.assertEqual(current["rows"][0]["settings"], 1)
            selected.token = current["token"]
            review.apply(selected)
            saved = {c["name"]: c["instances"][0] for c in cabinets()}
            self.assertEqual(saved["CC02"], b)
            self.assertNotEqual(saved["CC01"]["id"], a["id"])
            self.assertEqual(saved["CC01"]["base_address"], 320)
            self.assertEqual(saved["CC01"]["settings"][0]["device_eui"], eui)
            self.assertEqual(saved["CC01"]["settings"][0]["word_order"], "low_first")
            changed.groups[0].fields.pop()
            self.assertEqual(review.preview(changed)["rows"][0]["status"], "conflict")

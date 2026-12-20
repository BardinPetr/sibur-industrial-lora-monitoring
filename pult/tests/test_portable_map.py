"""Offline tests for transferring a map into a new review draft."""
import io
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "pult/backend"), str(ROOT / "transform_service")]

from map_documents import Group
from map_review import Draft, router
from portable_map import dump_map, load_map, MAX_YAML_SIZE, PortableMapError
import recognize_map


def example():
    return {
        "groups": [{
            "prefix": "CC", "first": 1, "count": 2, "start": 256, "step": 16,
            "fields": [
                {"offset": 0, "key": "temp", "type": "int16", "scale": 0.01, "unit": "°C"},
                {"offset": 1, "key": "door", "type": "bit", "bit": 0},
            ],
        }],
        "warnings": ["Проверить масштаб"],
    }


class PortableMapTests(unittest.TestCase):
    def test_roundtrip_into_existing_draft(self):
        source = example()
        content = dump_map(source)
        self.assertTrue(content.startswith(b"version: 1\n"))
        self.assertIn("Проверить масштаб".encode(), content)
        result = load_map(content)
        preview = Draft(room_id=10, groups=result.groups)
        self.assertEqual(preview.groups, [Group.model_validate(source["groups"][0])])
        self.assertEqual(result.warnings, source["warnings"])
        self.assertEqual(dump_map(result.model_dump()), content)

    def test_unsafe_or_overcomplicated_yaml(self):
        content = dump_map(example())
        cases = {
            "duplicate key": b"version: 1\n" + content,
            "duplicate nested key": content.replace(b"  first: 1\n", b"  first: 1\n  first: 2\n"),
            "anchor": content.replace(b"groups:\n", b"groups: &group\n"),
            "alias": b"groups: *group\n",
            "tag": b"version: !!int 1\n",
            "merge": b"version: 1\n<<: {warnings: []}\n",
            "nested sequence": b"version: 1\ngroups: [[[[[[[]]]]]]]\n",
            "huge scalar": b"version: 1\nwarnings: [" + b"x" * 301 + b"]\n",
            "oversize": b" " * (MAX_YAML_SIZE + 1),
            "bad syntax": b"version: [\n",
            "several documents": content + b"---\n" + content,
            "bad encoding": b"\xff",
            "several versions": content.replace(b"version: 1\n", b"version: 2\n"),
            "boolean version": content.replace(b"version: 1\n", b"version: true\n"),
            "string version": content.replace(b"version: 1\n", b"version: '1'\n"),
            "no warnings": content.split(b"warnings:")[0],
        }
        for key, invalid in cases.items():
            with self.subTest(key=key), self.assertRaises(PortableMapError):
                load_map(invalid)

    def test_rejects_nonportable_and_invalid_register_data(self):
        for path, additions in [
            ((), {"device_eui": "example"}),
            (("groups", 0), {"room_id": 1}),
            (("groups", 0, "fields", 0), {"source": "return 1"}),
            (("groups", 0, "fields", 0), {"scale": "1"}),
            (("groups", 0, "fields", 0), {"scale": True}),
            (("groups", 0, "fields", 0), {"scale": float("inf")}),
            (("groups", 0, "fields", 0), {"unit": "bad\x00unit"}),
            (("groups", 0, "fields", 1), {"bit": None}),
            (("groups", 0, "fields", 1), {"offset": 0}),
            (("groups", 0, "fields", 1), {"key": "temp"}),
            (("groups", 0), {"step": 1}),
            (("groups", 0), {"start": 65535}),
            ((), {"warnings": ["x"] * 21}),
        ]:
            with self.subTest(path=path, additions=additions):
                doc = example()
                target = doc
                for part in path:
                    target = target[part]
                target.update(additions)
                with self.assertRaises(PortableMapError):
                    dump_map(doc)

    def test_cli_writes_only_draft_fields_after_recognition(self):
        source = example()
        report = {"groups": [Group.model_validate(source["groups"][0])],
                  "warnings": source["warnings"], "model": "demo", "cost": 123}
        with TemporaryDirectory() as directory:
            document = Path(directory) / "map.txt"
            document.write_text("0x0102 датчик", encoding="utf-8")
            output = Path(directory) / "map.yaml"
            with patch("recognize_map.recognize", return_value=report) as recognize:
                with patch("sys.stdout", new=io.StringIO()):
                    self.assertEqual(recognize_map.main([str(document), "-o", str(output)]), 0)
                recognize.assert_called_once_with("0x0102 датчик")
            self.assertEqual(load_map(output.read_bytes()).warnings, source["warnings"])
            self.assertNotIn(b"model:", output.read_bytes())
            self.assertNotIn(b"cost:", output.read_bytes())

            output = Path(directory) / "failure.yaml"
            with patch("recognize_map.recognize", side_effect=HTTPException(503, "Тест")):
                with patch("sys.stderr", new=io.StringIO()):
                    self.assertEqual(recognize_map.main([str(document), "-o", str(output)]), 1)
            self.assertFalse(output.exists())


class PortableMapAPITests(unittest.IsolatedAsyncioTestCase):
    async def test_roundtrip_without_db_or_llm(self):
        app = FastAPI()
        app.include_router(router)
        with patch("psycopg.connect") as connect, patch("httpx.post") as post:
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
                self.assertEqual((await client.post("/api/maps/recognize")).status_code, 404)
                original = example()
                attachment = await client.post("/api/maps/export", json=original)
                self.assertEqual(attachment.status_code, 200, attachment.text)
                self.assertIn("application/yaml", attachment.headers["content-type"])
                self.assertIn("attachment", attachment.headers["content-disposition"])
                imported = await client.post("/api/maps/import", files={"file": ("map.yaml", attachment.content)})
                self.assertEqual(imported.status_code, 200, imported.text)
                self.assertEqual(imported.json(), load_map(attachment.content).model_dump())

                for name, content, status in [
                    ("map.pdf", attachment.content, 400),
                    ("map.yaml", b"broken: [", 400),
                    ("map.yaml", b"version: 99", 422),
                    ("map.yaml", b" " * (MAX_YAML_SIZE + 1), 413),
                ]:
                    failure = await client.post("/api/maps/import", files={"file": (name, content)})
                    self.assertEqual(failure.status_code, status, failure.text)
                    self.assertIsInstance(failure.json()["detail"], str)
        connect.assert_not_called()
        post.assert_not_called()

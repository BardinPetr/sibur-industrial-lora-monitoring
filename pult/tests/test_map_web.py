"""Exercise the standalone web app with a fake provider and no database."""
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import httpx
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pult/backend"))

import map_documents
from map_web import app
from portable_map import load_map

LOCAL_URL = "http://127.0.0.1:18082"
REQUEST_HEADER = {"X-Map-Request": "1"}
DOCUMENT = "0x0100  Температура; 0x0101  Дверь"
WARNING = "Сверить множитель температуры"
MODEL = "test/model"
URL = "https://provider.invalid/custom/chat/completions?version=private-test"


def recognized_groups():
    return [
        {"prefix": "CC", "first": 1, "count": 2, "start": 256, "step": 16,
         "fields": [[0, "temp", "int16", None, 0.01, "°C"],
                    [1, "door", "bit", 0, 1, None]]},
        {"prefix": "", "first": 1, "count": 1, "start": 0, "step": 0,
         "fields": [[0, "humidity", "uint16", None, 0.1, "%"]]},
    ]


class MapWebTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.dict(os.environ, {
            "LLM_API_KEY": "test-placeholder",
            "LLM_API_URL": URL,
            "LLM_MODEL": MODEL,
            "LLM_MAX_TOKENS": "711",
            "LLM_TIMEOUT_SECONDS": "17",
        }))
        self.enterContext(patch.object(map_documents, "_remaining", None))
        self.provider_post = self.enterContext(patch("httpx.post"))
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=LOCAL_URL)
        )

    def set_reply(self, groups):
        result = json.dumps({"groups": groups, "warnings": [WARNING]})
        self.provider_post.return_value = httpx.Response(
            200,
            request=httpx.Request("POST", URL),
            json={"choices": [{"finish_reason": "stop", "message": {"content": result}}],
                  "usage": {"cost": 123}},
        )

    async def upload(self, name="map.txt", content=DOCUMENT.encode(), headers=REQUEST_HEADER):
        return await self.client.post("/api/maps/yaml", files={"file": (name, content)}, headers=headers)

    def check_error(self, response, status):
        self.assertEqual(response.status_code, status, response.text)
        self.assertTrue(response.json()["detail"])

    async def test_only_standalone_routes_are_registered(self):
        self.assertEqual({route.path for route in app.routes},
                         {"/", "/styles.css", "/map-web.js", "/api/maps/status", "/api/maps/yaml"})
        page = await self.client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("text/html", page.headers["content-type"])
        self.assertIn("Распознать и скачать YAML", page.text)
        status = await self.client.get("/api/maps/status")
        self.assertEqual(status.json(), {"enabled": True, "model": MODEL, "provider": "provider.invalid"})
        self.assertNotIn("test-placeholder", repr(map_documents.settings()))
        self.provider_post.assert_not_called()

    async def test_recognizes_document_and_exports_portable_yaml(self):
        self.set_reply(recognized_groups())
        response = await self.upload(headers={**REQUEST_HEADER, "Origin": LOCAL_URL})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(set(result), {"yaml", "points", "warnings", "cost"})
        self.assertEqual(result["cost"], 123)
        self.assertEqual(result["points"], 5)
        self.assertEqual(result["warnings"], [WARNING])

        payload = yaml.safe_load(result["yaml"])
        self.assertEqual(set(payload), {"version", "groups", "warnings"})
        self.assertEqual(payload["version"], 1)
        draft = load_map(result["yaml"].encode())
        self.assertEqual([group.prefix for group in draft.groups], ["CC", ""])
        self.assertEqual(draft.groups[0].fields[0].scale, 0.01)
        self.assertEqual(draft.warnings, [WARNING])
        self.assertEqual(result["points"], sum(group.count * len(group.fields) for group in draft.groups))

        self.provider_post.assert_called_once()
        args, kwargs = self.provider_post.call_args
        self.assertEqual(str(args[0]), URL)
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer test-placeholder")
        self.assertEqual(kwargs["timeout"], 17)
        self.assertFalse(kwargs["follow_redirects"])
        self.assertEqual(kwargs["json"]["model"], MODEL)
        self.assertEqual(kwargs["json"]["max_tokens"], 711)
        self.assertNotIn("provider", kwargs["json"])
        messages = kwargs["json"]["messages"]
        self.assertEqual(messages[-1], {"role": "user", "content": "0x0100 Температура; 0x0101 Дверь"})

    async def test_full_cabinet_name_is_not_numbered_twice(self):
        groups = recognized_groups()
        groups[0].update(prefix="XX01", count=1)
        self.set_reply(groups)
        result = (await self.upload()).json()
        self.assertEqual(load_map(result["yaml"].encode()).groups[0].prefix, "XX")
        self.assertIn("XX01", result["warnings"][0])

    async def test_requires_request_header(self):
        for headers in ({}, {"X-Map-Request": "0"}):
            with self.subTest(headers=headers):
                self.check_error(await self.upload(headers=headers), 403)
        self.provider_post.assert_not_called()

    async def test_rejects_external_host_and_origin(self):
        host = await self.upload(headers={**REQUEST_HEADER, "Host": "example.invalid"})
        self.assertIn(host.status_code, {400, 403}, host.text)
        origin = await self.upload(headers={**REQUEST_HEADER, "Origin": "https://example.invalid"})
        self.check_error(origin, 403)
        self.provider_post.assert_not_called()

    async def test_rejects_invalid_request_size(self):
        for length, status in (("bad", 400), (str(2 * map_documents.MAX_SIZE), 413)):
            with self.subTest(length=length):
                response = await self.client.post(
                    "/api/maps/yaml", headers={**REQUEST_HEADER, "Content-Length": length}
                )
                self.check_error(response, status)
        self.provider_post.assert_not_called()

    async def test_rejects_invalid_source_before_recognition(self):
        response = await self.client.post("/api/maps/yaml", headers=REQUEST_HEADER)
        self.check_error(response, 422)
        for name, content, status in (
            ("map.yaml", b"version: 99\ngroups: []\nwarnings: []\n", 400),
            ("map.txt", b"\xff", 400),
            ("empty.txt", b" \n", 400),
            ("broken.pdf", b"invalid pdf", 400),
            ("large.txt", b"a" * (map_documents.MAX_SIZE + 1), 413),
            ("long.txt", b"a" * (map_documents.MAX_TEXT + 1), 413),
        ):
            with self.subTest(name=name):
                self.check_error(await self.upload(name, content), status)
        self.provider_post.assert_not_called()

    async def test_rejects_recognized_layout_conflict(self):
        groups = recognized_groups()
        groups[0]["step"] = 1
        self.set_reply(groups)
        response = await self.upload()
        self.check_error(response, 422)
        self.assertNotIn("yaml", response.json())
        self.provider_post.assert_called_once()

    async def test_provider_errors_explain_what_to_check_without_exposing_secrets(self):
        for status, hint in ((401, "LLM_API_KEY"), (403, "права"), (404, "LLM_MODEL"), (429, "квоту")):
            with self.subTest(status=status):
                self.provider_post.return_value = httpx.Response(
                    status, request=httpx.Request("POST", URL), text="private provider response")
                response = await self.upload()
                self.check_error(response, 502)
                self.assertIn(f"HTTP {status}", response.text)
                self.assertIn(hint, response.text)
                self.assertNotIn("private", response.text)
                self.assertNotIn("test-placeholder", response.text)
        self.assertEqual(self.provider_post.call_count, 4)

    async def test_configured_call_limit_rejects_second_recognition(self):
        self.set_reply(recognized_groups())
        with patch.object(map_documents, "_remaining", 1):
            first = await self.upload()
            self.assertEqual(first.status_code, 200, first.text)
            self.check_error(await self.upload(), 429)
        self.provider_post.assert_called_once()

    async def test_no_fallback_for_missing_or_invalid_provider_values(self):
        for key, value in (("LLM_API_KEY", ""), ("LLM_API_URL", " "), ("LLM_MODEL", ""),
                           ("LLM_API_URL", "file:///tmp/api"), ("LLM_API_URL", "https://x:y@provider.invalid"),
                           ("LLM_API_KEY", "bad\nheader"), ("LLM_MAX_TOKENS", "-1"), ("LLM_TIMEOUT_SECONDS", "0")):
            with self.subTest(key=key), patch.dict(os.environ, {key: value}):
                status = (await self.client.get("/api/maps/status")).json()
                self.assertFalse(status["enabled"])
                self.assertIn(key, status["detail"])
                self.assertNotIn("test-placeholder", status["detail"])
                self.check_error(await self.upload(), 503)
        self.provider_post.assert_not_called()

    async def test_switch_endpoint_model_and_credentials(self):
        self.set_reply(recognized_groups())
        with patch.dict(os.environ, LLM_API_URL="http://internal.example:9000/text",
                        LLM_MODEL="other", LLM_API_KEY="another-key", LLM_MAX_TOKENS=""):
            self.assertEqual((await self.upload()).status_code, 200)
        args, kwargs = self.provider_post.call_args
        self.assertEqual(str(args[0]), "http://internal.example:9000/text")
        self.assertEqual(kwargs["json"]["model"], "other")
        self.assertNotIn("max_tokens", kwargs["json"])
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer another-key")

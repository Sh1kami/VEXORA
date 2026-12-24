"""Regression tests for NEXORA's authenticated loopback child-session protocol."""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from fastapi.testclient import TestClient

from vexora.app import create_app
from vexora.config import Config


ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "http://tauri.localhost"
OPENER = build_opener(ProxyHandler({}))


class EmbeddedLifecycle(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(prefix="vexora-embed-test-")
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        self.session = self.path / "session"
        self.session.mkdir()
        self.ui = self.path / "ui"
        self.ui.mkdir()
        # Windows CI runs Python tests before building the production UI.
        (self.ui / "index.html").write_text("<!doctype html><title>VEXORA</title>", encoding="utf-8")
        (self.ui / "module.js").write_text("export const ready = true;", encoding="utf-8")
        (self.ui / "style.css").write_text("body { color: white; }", encoding="utf-8")
        self.ready = self.session / "ready.json"
        self.stop = self.session / "stop"
        self.token = secrets.token_urlsafe(32)
        self.env = dict(os.environ)
        for key in ("VEXORA_DEMO", "VEXORA_DB_PATH", "VEXORA_API_TOKEN",
                    "VEXORA_EMBED_PARENT_ORIGIN", "VEXORA_EMBED_PARENT_PID"):
            self.env.pop(key, None)
        self.env.update(VEXORA_DATA_DIR=str(self.path / "data"),
                        VEXORA_UI_DIR=str(self.ui),
                        VEXORA_API_TOKEN=self.token,
                        VEXORA_EMBED_PARENT_ORIGIN=ORIGIN,
                        VEXORA_EMBED_PARENT_PID=str(os.getpid()))

    def launch(self, **changes):
        env = dict(self.env, **changes)
        child = subprocess.Popen(
            [sys.executable, str(ROOT / "desktop" / "launcher.py"), "--embedded-core",
             "--ready-file", str(self.ready), "--stop-file", str(self.stop)],
            env=env, cwd=self.path, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        def cleanup():
            if child.poll() is None:
                self.stop.touch(exist_ok=True)
                try:
                    child.wait(8)
                except subprocess.TimeoutExpired:
                    child.kill()
            child.communicate(timeout=10)
        self.addCleanup(cleanup)
        return child

    def wait_ready(self, child):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if self.ready.is_file():
                # A reader never sees half a JSON document.
                return self.ready.read_bytes(), json.loads(self.ready.read_bytes())
            if child.poll() is not None:
                output = child.communicate()[0].decode(errors="replace")
                self.fail(f"Embedded process exited before readiness: {output}")
            time.sleep(0.05)
        self.fail("Embedded readiness timed out")

    def request(self, path, *, auth=None, **extra):
        headers = dict(extra)
        if auth is not None:
            headers["Authorization"] = "Bearer " + auth
        return OPENER.open(Request(self.url + path, headers=headers), timeout=5)

    def assert_rejected(self, code, path, **headers):
        with self.assertRaises(HTTPError) as cm:
            self.request(path, **headers)
        cm.exception.close()
        self.assertEqual(cm.exception.code, code)

    def test_authenticated_child_readiness_and_clean_stop(self):
        child = self.launch()
        raw, metadata = self.wait_ready(child)
        self.assertEqual(set(metadata), {"protocol", "url", "pid"})
        self.assertEqual(metadata["protocol"], 1)
        self.assertEqual(metadata["pid"], child.pid)
        self.assertNotIn(self.token.encode(), raw)
        endpoint = urlsplit(metadata["url"])
        self.assertEqual(endpoint.scheme, "http")
        self.assertEqual(endpoint.hostname, "127.0.0.1")
        self.assertGreater(endpoint.port, 0)
        self.assertEqual(endpoint.path, "/")
        self.assertFalse(endpoint.query)
        self.assertFalse(endpoint.fragment)
        self.url = metadata["url"]
        with self.request("") as page:
            self.assertIn("frame-ancestors " + ORIGIN, page.headers["Content-Security-Policy"])
            self.assertIn("connect-src 'self'", page.headers["Content-Security-Policy"])
            self.assertIsNone(page.headers.get("X-Frame-Options"))
            self.assertNotIn(self.token.encode(), page.read())
        for asset, mime in (("module.js", "text/javascript"), ("style.css", "text/css")):
            with self.request(asset) as response:
                self.assertEqual(response.headers.get_content_type(), mime)
                self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        with self.request("__vexora_embed") as response:
            self.assertEqual(json.load(response), {"protocol": 1, "parent_origin": ORIGIN})
            self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assert_rejected(401, "api/status")
        self.assert_rejected(401, "api/status", auth="not-the-session-token")
        self.assert_rejected(400, "api/status", auth=self.token, Host="evil.example")
        self.assert_rejected(403, "api/status", auth=self.token, Origin="https://evil.example")
        with self.request("api/status", auth=self.token) as response:
            raw_status = response.read()
            self.assertNotIn(self.token.encode(), raw_status)
            self.assertEqual(json.loads(raw_status)["mode"], "production")
            self.assertEqual(response.headers["X-Frame-Options"], "DENY")
        self.stop.touch()
        output, _ = child.communicate(timeout=15)
        self.assertEqual(child.returncode, 0, output.decode(errors="replace"))
        self.assertFalse(self.ready.exists())
        self.assertNotIn(self.token.encode(), output)
        with self.assertRaises(OSError):
            with socket.create_connection(("127.0.0.1", endpoint.port), timeout=2):
                pass
        database = self.path / "data" / "vexora.sqlite3"
        self.assertTrue(database.is_file())
        self.assertNotIn(self.token.encode(), database.read_bytes())
        self.assertFalse(list(self.path.glob("**/vexora-demo.sqlite3")))

    def test_reject_invalid_configuration_without_opening_database(self):
        for changes in ({"VEXORA_API_TOKEN": "weak"},
                        {"VEXORA_EMBED_PARENT_ORIGIN": "https://example.com"},
                        {"VEXORA_DEMO": "1"}):
            with self.subTest(changes=changes):
                child = self.launch(**changes)
                output, _ = child.communicate(timeout=12)
                self.assertEqual(child.returncode, 3)
                self.assertFalse(self.ready.exists())
                self.assertFalse((self.path / "data").exists())
                self.assertNotIn(self.token.encode(), output)

    def test_parent_exit_without_stop_marker_closes_core(self):
        parent = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(60)"])
        def close_parent():
            if parent.poll() is None:
                parent.terminate()
            parent.wait(timeout=8)
        self.addCleanup(close_parent)
        child = self.launch(VEXORA_EMBED_PARENT_PID=str(parent.pid))
        self.wait_ready(child)
        close_parent()
        output, _ = child.communicate(timeout=15)
        self.assertEqual(child.returncode, 0, output.decode(errors="replace"))
        self.assertFalse(self.ready.exists())

    def test_direct_non_loopback_client_is_rejected_despite_valid_token(self):
        config = Config(self.path / "remote.sqlite3", api_token=self.token,
                        allowed_hosts=("127.0.0.1",), embedded_parent_origin=ORIGIN,
                        start_monitor=False)
        with TestClient(create_app(config), base_url="http://127.0.0.1:8765",
                        client=("192.0.2.7", 12345)) as remote:
            result = remote.get("/api/status", headers={"Authorization": "Bearer " + self.token})
            self.assertEqual(result.status_code, 403)

    def test_standalone_keeps_deny_and_no_embed_config(self):
        with TestClient(create_app(Config(self.path / "ordinary.sqlite3", start_monitor=False)),
                        base_url="http://localhost", client=("127.0.0.1", 12345)) as ordinary:
            self.assertEqual(ordinary.get("/").headers["X-Frame-Options"], "DENY")
            self.assertEqual(ordinary.get("/__vexora_embed").status_code, 404)
            self.assertEqual(ordinary.get("/api/status").status_code, 200)


if __name__ == "__main__":
    unittest.main()

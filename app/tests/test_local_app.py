"""MiniVerificări local runtime: loopback-only server, single instance, TN settings API."""
from __future__ import annotations

import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
import unittest
import urllib.request
from urllib.error import HTTPError

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
sys.path.insert(0, str(APP.parent / "analysis" / "tools" / "vendor"))
import server  # noqa: E402

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class LocalAppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.saved = (server.DATA, server.UPLOADS, server.BACKUPS, server.STATE, server.WORKING_DATABASE, server.NETWORK_RUNTIME)
        server.use_data_dir(cls.folder.name)
        server.NETWORK_RUNTIME = server.LocalRuntime(Path(cls.folder.name) / "conexiune-tn.json")
        server.NETWORK_RUNTIME.auto_import_attempted = True  # never touch a real Tn.ini in tests
        server.initialize(create_working_copy=False)
        cls.port = free_port()
        cls.httpd = server.LocalHTTPServer(("127.0.0.1", cls.port), server.Handler)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        (server.DATA, server.UPLOADS, server.BACKUPS, server.STATE, server.WORKING_DATABASE, server.NETWORK_RUNTIME) = cls.saved
        cls.folder.cleanup()

    def get(self, path, host=None):
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}")
        if host:
            request.add_header("Host", host)
        with OPENER.open(request, timeout=10) as response:
            return json.loads(response.read().decode("utf-8"))

    def post(self, path, body, token):
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json", "X-CSRF-Token": token})
        try:
            with OPENER.open(request, timeout=30) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            return error.code, json.loads(error.read().decode("utf-8"))

    def test_health_names_the_application(self):
        self.assertEqual(self.get("/api/health"), {"ok": True, "application": "MiniVerificari"})

    def test_foreign_host_header_is_rejected(self):
        with self.assertRaises(HTTPError) as caught:
            self.get("/api/health", host="10.0.0.5:8770")
        self.assertEqual(caught.exception.code, 403)

    def test_second_instance_cannot_bind_the_same_port(self):
        with self.assertRaises(OSError):
            server.LocalHTTPServer(("127.0.0.1", self.port), server.Handler)

    def test_unconfigured_connection_is_reported_without_password(self):
        data = self.get("/api/tn-connection")
        self.assertTrue(data["available"])
        self.assertFalse(data["configured"])
        self.assertNotIn("password", data["tn"])
        self.assertEqual(server.settings()["database"]["label"], "TN neconfigurat")

    def test_bootstrap_without_tn_explains_how_to_configure(self):
        token = self.get("/api/session")["csrf_token"]
        with self.assertRaises(HTTPError) as caught:
            self.get("/api/bootstrap")
        body = json.loads(caught.exception.read().decode("utf-8"))
        self.assertIn("Setări TN", body["error"])
        status, _ = self.post("/api/tn-connection/test", {"tn": {"folder": self.folder.name}}, "wrong-token")
        self.assertEqual(status, 403)
        status, result = self.post("/api/tn-connection/test", {"tn": {"folder": self.folder.name}}, token)
        self.assertEqual(status, 200)
        self.assertFalse(result["ok"])

    def test_failed_manual_save_keeps_previous_settings(self):
        token = self.get("/api/session")["csrf_token"]
        before = server.NETWORK_RUNTIME.connections._read()["tn"]
        status, result = self.post("/api/settings", {"tn": {"folder": self.folder.name, "username": "x", "password": "y"}}, token)
        self.assertEqual(status, 400)
        self.assertNotIn('"y"', json.dumps(result))
        self.assertEqual(server.NETWORK_RUNTIME.connections._read()["tn"]["username"], before["username"])

    def test_removed_modules_are_not_served(self):
        for path in ("/api/efactura/bootstrap", "/efactura.js", "/inventory.js", "/network-client.js"):
            with self.assertRaises(HTTPError) as caught:
                self.get(path)
            self.assertEqual(caught.exception.code, 404)


if __name__ == "__main__":
    unittest.main()

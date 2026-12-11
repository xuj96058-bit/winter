"""Offline contracts for the optional read-only workbench."""
import json
from contextlib import closing
from http.client import HTTPConnection
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from winter_agents import vibe_bridge as bridge


class VibeLauncher(unittest.TestCase):
    def test_native_frontend_is_optional_for_winter_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            pkg = base / "Lib" / "site-packages"
            (pkg / "src/factors/zoo").mkdir(parents=True)
            (pkg / "src/factors/registry.py").touch()
            (pkg / "vibe_trading_ai-0.1.20.dist-info").mkdir()
            python = base / "python"
            python.touch()
            with patch.object(bridge, "package_path", return_value=pkg), patch.object(bridge, "PY", python):
                info = bridge.status()
                self.assertTrue(info["installed"])
                self.assertFalse(info["web_installed"])

    def test_environment_excludes_caller_credentials(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(bridge, "STATE", Path(tmp)):
            with patch.dict("os.environ", {"OPENAI_API_KEY": "sentinel", "BROKER_TOKEN": "sentinel"}):
                env = bridge.environment()
            self.assertTrue({"OPENAI_API_KEY", "BROKER_TOKEN"}.isdisjoint(env))
            self.assertEqual(env["HOME"], tmp)

    @unittest.skipUnless(bridge.status()["web_installed"], "Vibe 0.1.20 frontend is optional")
    def test_start_filter_detail_deny_mutations_and_stop(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(bridge, "STATE", Path(tmp)):
            url = bridge.start()
            try:
                self.assertEqual(url, bridge.start())
                addr = urlsplit(url)

                def request(method, path, headers=None):
                    with closing(HTTPConnection(addr.hostname, addr.port, timeout=5)) as c:
                        c.request(method, path, headers=headers or {})
                        r = c.getresponse()
                        return r.status, dict(r.getheaders()), r.read()

                code, headers, html = request("GET", "/alpha-zoo")
                self.assertEqual(code, 200)
                self.assertIn(b"winter-mode", html)
                self.assertIn("connect-src 'self'", headers["Content-Security-Policy"])
                result = json.loads(request("GET", "/alpha/list?zoo=academic&limit=2")[2])
                self.assertEqual(result["total"], 12)
                self.assertEqual(len(result["alphas"]), 2)
                listing = json.loads(request("GET", "/alpha/list?limit=1000")[2])
                self.assertEqual(listing["total"], 478)
                factor = json.loads(request("GET", "/alpha/alpha101_101")[2])
                self.assertIn("close", factor["alpha"]["meta"]["columns_required"])
                self.assertIn("def compute", factor["source_code"])
                self.assertEqual(request("GET", "/alpha-zoo/alpha101_101")[0], 200)
                for path in ("/agent", "/settings", "/portfolio", "/paper-trading",
                             "/alpha-zoo/bench", "/alpha/bench", "/.env", "/api_server.py"):
                    self.assertEqual(request("GET", path)[0], 404, path)
                for method in ("POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
                    self.assertEqual(request(method, "/alpha/list")[0], 405)
                self.assertEqual(request("GET", "/alpha/list", {"Host": "example.invalid"})[0], 403)
                self.assertEqual(request("GET", "/alpha/list", {"Origin": "https://example.invalid"})[0], 403)
            finally:
                bridge.stop()
            self.assertFalse(bridge.status()["running"])


if __name__ == "__main__":
    unittest.main()

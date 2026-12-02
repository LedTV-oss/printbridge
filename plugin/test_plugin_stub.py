"""Stub-harness verification for plugin/printbridge.py (no OrcaSlicer needed)."""
import base64
import io
import json
import sys
import types
import unittest
import urllib.request

sys.path.insert(0, "/home/alexey/project/forgebridge-clone/plugin")

# ---- fake `orca` module matching the wiki API surface we use ----
orca = types.ModuleType("orca")
caps = []
perms = {}


def _request_permissions(**kw):
    perms.update(kw)


class _PagesBase:
    def post_message(self, data):
        self._posted.append(data)


orca.pages = types.SimpleNamespace(PagesPluginCapabilityBase=_PagesBase)
orca.base = object


def _plugin(cls):
    cls._is_plugin = True
    return cls


orca.plugin = _plugin
orca.register_capability = caps.append
orca.request_permissions = _request_permissions
sys.modules["orca"] = orca

import printbridge as pb  # noqa: E402


class FakePage(pb.PrintBridgePage):
    def __init__(self):
        self._posted = []


CANNED = {"ok": True, "token": "x", "download": "/api/download/x",
          "filename": "m__ad5x.3mf",
          "notices": [{"code": "machine_replaced", "text": "done"}]}


class FakeResp:
    def __init__(self, data: bytes):
        self._d = data

    def read(self):
        return self._d

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class TestPlugin(unittest.TestCase):
    def test_registers_pages_capability(self):
        pkg = pb.PrintBridgePlugin()
        pkg.register_capabilities()
        self.assertEqual(len(caps), 1)
        self.assertTrue(issubclass(caps[0], _PagesBase))
        self.assertIn("http://127.0.0.1:8099", perms.get("network_http", []))

    def test_page_ui(self):
        p = FakePage()
        self.assertEqual(p.get_name(), "PrintBridge")
        ui = p.get_ui()
        self.assertIn("orca.postMessage", ui)
        self.assertIn("ad5x", ui)

    def test_convert_roundtrip(self):
        real = urllib.request.urlopen
        seen = {}

        def fake(req, timeout=None):
            url = req.full_url if hasattr(req, "full_url") else req
            seen["url"] = url
            seen["token"] = (req.headers.get("X-token") or req.headers.get("X-Token")) if hasattr(req, "headers") else None
            if url.endswith("?printer=ad5x"):
                return FakeResp(json.dumps(CANNED).encode())
            return FakeResp(b"PK fake-3mf-bytes")

        urllib.request.urlopen = fake
        posted = []
        try:
            pb.handle_message(
                {"type": "convert", "server": "http://127.0.0.1:8099",
                 "token": "tok123", "printer": "ad5x", "name": "m.3mf",
                 "b64": base64.b64encode(b"PK fake-upload").decode()},
                posted.append, download_folder="/tmp/pb-plug-test")
        finally:
            urllib.request.urlopen = real
        self.assertEqual(len(posted), 1)
        self.assertTrue(posted[0]["ok"], posted)
        self.assertTrue(posted[0]["saved"].endswith("m__ad5x.3mf"))
        with open(posted[0]["saved"], "rb") as f:
            self.assertEqual(f.read(), b"PK fake-3mf-bytes")

    def test_bad_message(self):
        posted = []
        pb.handle_message({"type": "nope"}, posted.append)
        self.assertFalse(posted[0]["ok"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

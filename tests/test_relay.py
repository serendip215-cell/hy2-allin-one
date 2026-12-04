import base64
import json
import struct
import tempfile
import unittest
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_backend_namespace():
    source = (ROOT / "app" / "server.py").read_text(encoding="utf-8")
    namespace = {"__name__": "hy2_aio_relay_test"}
    exec(compile(source, "server.py", "exec"), namespace)
    namespace["RELAYS_FILE"] = Path(tempfile.mkdtemp()) / "relays.json"
    return namespace


BASE_YAML = """mixed-port: 7890
proxies:
  - name: "VPS"
    type: vless
proxy-groups:
  - name: PROXY
    type: select
    proxies:
      - "VPS"
      - DIRECT
"""

ENV = {
    "PUBLIC_IP": "203.0.113.10",
    "DOMAIN": "panel.example.com",
    "PANEL_PORT": "443",
    "HY2_PORT": "8443",
    "XRAY_PORT": "2081",
    "REALITY_PUBLIC_KEY": "public-key-fixture",
    "REALITY_SHORT_ID": "short-fixture",
    "REALITY_DEST": "www.apple.com:443",
    "COUNTRY_CODE": "US",
    "OBFS_ENABLED": "false",
}

INFO = {"vless_id": "11111111-1111-4111-8111-111111111111"}


class RelayFeatureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ns = load_backend_namespace()

    def relay(self, **overrides):
        relay = {
            "id": "r_test",
            "name": "home",
            "token": "relay-token",
            "created_at": self.ns["iso_now"](),
            "last_seen": self.ns["iso_now"](),
            "ipv6": "2606:4700:4700::1111",
            "listen_port": 443,
            "target": "203.0.113.10:8443",
            "version": "0.1.0",
            "connections": 2,
        }
        relay.update(overrides)
        return relay

    def test_save_and_load_relays(self):
        relay = self.relay()
        self.ns["save_relays"]([relay])
        loaded = self.ns["load_relays"]()
        self.assertEqual(1, len(loaded))
        self.assertEqual("home", loaded[0]["name"])
        self.assertEqual("relay-token", loaded[0]["token"])

    def test_relay_online_and_public(self):
        relay = self.relay(users=["user1"])
        self.assertTrue(self.ns["relay_is_online"](relay))
        public = self.ns["relay_public"](relay)
        self.assertTrue(public["online"])
        self.assertEqual("online", public["status"])
        self.assertEqual("🏠 home", public["node_name"])
        self.assertEqual(["user1"], public["users"])
        self.assertNotIn("token", public)

        old = self.relay(last_seen="2000-01-01T00:00:00+00:00")
        self.assertFalse(self.ns["relay_is_online"](old))
        self.assertEqual("offline", self.ns["relay_status"](old))
        self.assertEqual("pending", self.ns["relay_status"](self.relay(last_seen="")))

    def test_normalize_relay_users(self):
        known = {"user1", "user2"}
        self.assertEqual([], self.ns["normalize_relay_users"](None, known))
        self.assertEqual([], self.ns["normalize_relay_users"](["ghost"], known))
        self.assertEqual(
            ["user1", "user2"],
            self.ns["normalize_relay_users"](["user1", "user2", "user1"], known),
        )

    def test_by_token(self):
        self.ns["save_relays"]([self.relay()])
        _, found = self.ns["relay_by_token"]("relay-token")
        self.assertIsNotNone(found)
        _, missing = self.ns["relay_by_token"]("wrong-token")
        self.assertIsNone(missing)

    def test_inject_online_relay(self):
        self.ns["save_relays"]([self.relay()])
        body = self.ns["inject_relay_nodes"](BASE_YAML.encode("utf-8"), ENV, INFO, "user1")
        text = body.decode("utf-8")
        self.assertIn('  - name: "🏠 home"', text)
        self.assertIn('    server: "2606:4700:4700::1111"', text)
        self.assertIn('    port: 443', text)
        self.assertIn('    uuid: "11111111-1111-4111-8111-111111111111"', text)
        self.assertIn('      - "🏠 home"', text)

    def test_inject_only_for_selected_users(self):
        self.ns["save_relays"]([self.relay(users=["user1"])])
        own = self.ns["inject_relay_nodes"](BASE_YAML.encode("utf-8"), ENV, INFO, "user1")
        other = self.ns["inject_relay_nodes"](BASE_YAML.encode("utf-8"), ENV, INFO, "user2")
        self.assertIn("🏠 home", own.decode("utf-8"))
        self.assertEqual(BASE_YAML, other.decode("utf-8"))

    def test_inject_skips_offline_and_bad_address(self):
        old = self.relay(last_seen="2000-01-01T00:00:00+00:00")
        self.ns["save_relays"]([old])
        body = self.ns["inject_relay_nodes"](BASE_YAML.encode("utf-8"), ENV, INFO, "user1")
        self.assertEqual(BASE_YAML, body.decode("utf-8"))

        link_local = self.relay(ipv6="fe80::1")
        self.ns["save_relays"]([link_local])
        body = self.ns["inject_relay_nodes"](BASE_YAML.encode("utf-8"), ENV, INFO, "user1")
        self.assertEqual(BASE_YAML, body.decode("utf-8"))

    def test_agent_config(self):
        config = self.ns["relay_agent_config"](ENV, self.relay())
        self.assertEqual("https://panel.example.com", config["panel_url"])
        self.assertEqual("relay-token", config["relay_token"])
        self.assertEqual("home", config["relay_name"])

    def test_installer_config(self):
        config = self.ns["relay_installer_config"](ENV, self.relay())
        self.assertEqual(":443", config["listen"])
        self.assertEqual("203.0.113.10:2081", config["target"])
        self.assertEqual("https://panel.example.com", config["panel_url"])
        self.assertEqual("relay-token", config["relay_token"])
        self.assertEqual("home", config["relay_name"])
        self.assertEqual("30s", config["report_interval"])

    def test_relay_vless_link(self):
        link = self.ns["relay_vless_link"](self.relay(), ENV, INFO)
        self.assertTrue(
            link.startswith(
                "vless://11111111-1111-4111-8111-111111111111@[2606:4700:4700::1111]:443?"
            )
        )
        self.assertIn("security=reality", link)
        self.assertIn("pbk=public-key-fixture", link)
        self.assertIn("sid=short-fixture", link)
        self.assertIn("flow=xtls-rprx-vision", link)
        self.assertIn("sni=www.apple.com", link)
        self.assertTrue(link.endswith("%F0%9F%8F%A0%20home"))

    def test_inject_relay_links(self):
        self.ns["save_relays"]([self.relay(users=["user1"])])
        base = base64.b64encode(b"vless://base@1.2.3.4:443#base\n")
        out = self.ns["inject_relay_links"](base, ENV, INFO, "user1")
        text = base64.b64decode(out).decode("utf-8")
        self.assertIn("vless://base@1.2.3.4:443#base", text)
        self.assertIn("@[2606:4700:4700::1111]:443?", text)
        self.assertIn("home", text)

        other = self.ns["inject_relay_links"](base, ENV, INFO, "user2")
        self.assertEqual(base, other)

        old = self.relay(last_seen="2000-01-01T00:00:00+00:00")
        self.ns["save_relays"]([old])
        self.assertEqual(base, self.ns["inject_relay_links"](base, ENV, INFO, "user1"))

    def test_inject_relay_links_keeps_bad_body(self):
        self.ns["save_relays"]([self.relay()])
        body = b"not base64!!"
        self.assertEqual(body, self.ns["inject_relay_links"](body, ENV, INFO, "user1"))

    def test_build_installer_embeds_config(self):
        assets = Path(tempfile.mkdtemp())
        base = b"FAKE-WINDOWS-BINARY"
        (assets / "home-relay-windows-amd64.exe").write_bytes(base)
        self.ns["RELAY_ASSETS_DIR"] = assets
        config = self.ns["relay_installer_config"](ENV, self.relay())
        body = self.ns["build_relay_installer"]("windows", config)

        header = self.ns["RELAY_EMBED_HEADER"]
        footer = self.ns["RELAY_EMBED_FOOTER"]
        self.assertTrue(body.startswith(base + header))
        self.assertTrue(body.endswith(footer))
        size = struct.unpack("<I", body[-len(footer) - 4:-len(footer)])[0]
        payload = body[-len(footer) - 4 - size:-len(footer) - 4]
        self.assertEqual(config, json.loads(payload.decode("utf-8")))

    def test_build_installer_missing_asset(self):
        self.ns["RELAY_ASSETS_DIR"] = Path(tempfile.mkdtemp())
        with self.assertRaises(FileNotFoundError):
            self.ns["build_relay_installer"]("windows", {})

    def test_download_url_signature(self):
        relay = self.relay()
        url = self.ns["relay_download_url"](ENV, relay, "windows")
        parsed = urllib.parse.urlparse(url)
        query = urllib.parse.parse_qs(parsed.query)
        expires = int(query["exp"][0])
        signature = query["sig"][0]
        expected = self.ns["relay_download_signature"](ENV, "r_test", "windows", expires)
        self.assertEqual(expected, signature)
        self.assertTrue(url.startswith("https://panel.example.com/s/relay/download/r_test?"))


if __name__ == "__main__":
    unittest.main()

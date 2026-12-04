"""Tests for Web panel client rate mode (BBR / Brutal) configuration."""

import json
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def load_backend_namespace():
    source = (ROOT / "app" / "server.py").read_text(encoding="utf-8")
    namespace = {"__name__": "hy2_aio_mode_test"}
    exec(compile(source, "server.py", "exec"), namespace)
    return namespace


class PanelRateModeBackendTests(unittest.TestCase):
    def setUp(self):
        self.ns = load_backend_namespace()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.users_file = self.root / "users.json"
        self.mode_file = self.root / "client-mode.json"
        self.data_file = self.root / "data.json"
        self.lock_file = self.root / "user-mutation.lock"
        self.hy2_off_flag = self.root / "hy2-off"
        self.xray_off_flag = self.root / "xray-off"

        self.users_file.write_text(
            json.dumps(
                {
                    "alice": {"password": "pw1", "token": "a" * 32, "note": ""},
                    "bob": {"password": "pw2", "token": "b" * 32, "note": ""},
                }
            ),
            encoding="utf-8",
        )
        self.data_file.write_text(json.dumps({"users": [], "server": {}, "summary": {}}), encoding="utf-8")

        self.ns["USERS_FILE"] = self.users_file
        self.ns["MODE_FILE"] = self.mode_file
        self.ns["DATA_FILE"] = self.data_file
        self.ns["USER_MUTATION_LOCK"] = self.lock_file
        self.ns["HY2_OFF_FLAG"] = self.hy2_off_flag
        self.ns["XRAY_OFF_FLAG"] = self.xray_off_flag
        self.ns["apply_web_permissions"] = lambda: None
        self.ns["subscription_clients_for_user"] = lambda u: []

    def tearDown(self):
        self.tmp.cleanup()

    def test_default_and_per_user_mode_roundtrip_and_publish(self):
        initial = self.ns["get_client_mode"]()
        self.assertEqual("default", initial["scope"])
        self.assertEqual("bbr", initial["default"]["mode"])
        self.assertEqual("BBR 自动估速", initial["default_label"])

        saved_default = self.ns["save_client_mode"](
            {"scope": "default", "mode": "brutal", "up_mbps": 20, "down_mbps": 80}
        )
        self.assertEqual("brutal", saved_default["default"]["mode"])
        self.assertEqual("Brutal ↑20 / ↓80 Mbps", saved_default["default_label"])

        data = json.loads(self.data_file.read_text(encoding="utf-8"))
        self.assertEqual("Brutal ↑20 / ↓80 Mbps", data["client_mode_default"])
        by_user = {item["username"]: item for item in data["users"]}
        self.assertEqual("Brutal ↑20 / ↓80 Mbps", by_user["alice"]["mode"])
        self.assertEqual("Brutal ↑20 / ↓80 Mbps", by_user["bob"]["mode"])

        saved_alice = self.ns["save_client_mode"](
            {"scope": "user", "username": "alice", "mode": "brutal", "up_mbps": 35.5, "down_mbps": 150}
        )
        self.assertTrue(saved_alice["overridden"])
        self.assertEqual("Brutal ↑35.5 / ↓150 Mbps", saved_alice["effective_label"])

        fetched_alice = self.ns["get_client_mode"]("alice")
        self.assertTrue(fetched_alice["overridden"])
        self.assertEqual(35.5, fetched_alice["user_mode"]["up_mbps"])
        self.assertEqual(150.0, fetched_alice["user_mode"]["down_mbps"])

        data2 = json.loads(self.data_file.read_text(encoding="utf-8"))
        by_user2 = {item["username"]: item for item in data2["users"]}
        self.assertEqual("Brutal ↑35.5 / ↓150 Mbps", by_user2["alice"]["mode"])
        self.assertEqual("Brutal ↑20 / ↓80 Mbps", by_user2["bob"]["mode"])

        # Switch alice back to inherit global default
        reset_alice = self.ns["save_client_mode"]({"scope": "user", "username": "alice", "mode": "inherit"})
        self.assertFalse(reset_alice["overridden"])
        self.assertEqual("Brutal ↑20 / ↓80 Mbps", reset_alice["effective_label"])

        # Switch global default back to BBR
        back_bbr = self.ns["save_client_mode"]({"scope": "default", "mode": "bbr"})
        self.assertEqual("bbr", back_bbr["default"]["mode"])
        data3 = json.loads(self.data_file.read_text(encoding="utf-8"))
        self.assertEqual("BBR 自动估速", data3["client_mode_default"])
        for u in data3["users"]:
            self.assertEqual("BBR 自动估速", u["mode"])

    def test_validation_rejects_bad_inputs(self):
        with self.assertRaises(ValueError):
            self.ns["save_client_mode"]({"scope": "global", "mode": "bbr"})
        with self.assertRaises(ValueError):
            self.ns["save_client_mode"]({"scope": "user", "username": "nobody", "mode": "bbr"})
        with self.assertRaises(ValueError):
            self.ns["save_client_mode"]({"scope": "default", "mode": "invalid"})
        with self.assertRaises(ValueError):
            self.ns["save_client_mode"]({"scope": "default", "mode": "brutal", "up_mbps": 0, "down_mbps": 50})
        with self.assertRaises(ValueError):
            self.ns["save_client_mode"]({"scope": "default", "mode": "brutal", "up_mbps": 10, "down_mbps": 2001})
        with self.assertRaises(ValueError):
            self.ns["save_client_mode"]({"scope": "default", "mode": "brutal", "up_mbps": "abc", "down_mbps": 50})
        with self.assertRaises(ValueError):
            self.ns["get_client_mode"]("unknown_user")

    def test_clash_yaml_reflects_saved_brutal_mode(self):
        self.ns["save_client_mode"](
            {"scope": "user", "username": "alice", "mode": "brutal", "up_mbps": 25, "down_mbps": 120}
        )
        env = {
            "PUBLIC_IP": "203.0.113.10",
            "DOMAIN": "example.test",
            "HY2_PORT": "8443",
            "OBFS_ENABLED": "false",
        }
        yaml_text = self.ns["subscription_yaml"](env, "alice", "pw1", {}).decode("utf-8")
        self.assertIn('up: "25 Mbps"', yaml_text)
        self.assertIn('down: "120 Mbps"', yaml_text)


class PanelRateModeUiTests(unittest.TestCase):
    def test_frontend_and_routes_wired(self):
        panel = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        backend = (ROOT / "app" / "server.py").read_text(encoding="utf-8")

        self.assertIn('path == "/mode/get"', backend)
        self.assertIn('path == "/mode/save"', backend)

        for marker in (
            'id="defaultModeBtn"',
            'id="defaultModeHint"',
            'id="modeModal"',
            'id="modeOptInherit"',
            'id="modeOptBbr"',
            'id="modeOptBrutal"',
            'id="modePresets"',
            'id="modeUpInput"',
            'id="modeDownInput"',
            'id="modeCancel"',
            'id="modeSave"',
            "api/mode/get",
            "api/mode/save",
            'menuItem("速率模式"',
            ".modal .mode-bw-grid{grid-template-columns:1fr}",
        ):
            self.assertIn(marker, panel)


if __name__ == "__main__":
    unittest.main()

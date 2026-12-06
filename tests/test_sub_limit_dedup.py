"""Regression tests for subscription device recognition & anti-spam alert cooldown."""

import io
import json
import tempfile
import threading
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def load_backend_namespace():
    source = (ROOT / "app" / "server.py").read_text(encoding="utf-8")
    namespace = {"__name__": "hy2_aio_sub_limit_test"}
    exec(compile(source, "server.py", "exec"), namespace)
    return namespace


class StubSubHandler:
    command = "GET"

    def __init__(self, path: str, ua: str, ip: str):
        self.path = path
        self.headers = {"User-Agent": ua}
        self.client_address = (ip, 50000)
        self.status = None
        self.sent_headers: dict[str, str] = {}
        self.wfile = io.BytesIO()

    def require_rate_limit(self, *_args):
        return True

    def send_response(self, status, *_args):
        self.status = status

    def send_header(self, k, v):
        self.sent_headers[str(k).lower()] = str(v)

    def end_headers(self):
        pass

    def send_error(self, status, *_args):
        self.status = status

    def send_json(self, status, _payload):
        self.status = status


class SubLimitRecognitionAndCooldownTests(unittest.TestCase):
    def setUp(self):
        self.ns = load_backend_namespace()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.sub_file = self.root / "sub-clients.json"
        self.data_file = self.root / "data.json"
        self.notify_file = self.root / "notify.json"
        self.data_file.write_text(json.dumps({"server": {"traffic": {"rx": 0, "tx": 0, "limit": 0}}}), encoding="utf-8")
        self.notify_file.write_text(
            json.dumps(
                {
                    "enabled": True,
                    "bark_url": "https://api.day.app/testkey/",
                    "events": {"device_limit": True, "traffic_quota": True, "backup_error": True},
                }
            ),
            encoding="utf-8",
        )

        self.ns["SUB_CLIENTS_FILE"] = self.sub_file
        self.ns["DATA_FILE"] = self.data_file
        self.ns["NOTIFY_FILE"] = self.notify_file
        self.ns["hy2_is_off"] = lambda: True
        self.ns["xray_is_off"] = lambda: True
        self.ns["load_env"] = lambda: {
            "PUBLIC_IP": "52.65.13.88",
            "HY2_PORT": "443",
            "DOMAIN": "example.test",
            "COUNTRY_CODE": "JP",
            "OBFS_ENABLED": "false",
        }
        self.users = {
            "zhao": {
                "password": "pw-zhao",
                "token": "tok-zhao-1234",
                "disabled": False,
                "max_sub_devices": 2,
                "max_online_devices": 2,
            }
        }
        self.ns["load_users"] = lambda: self.users
        self.ns["_NOTIFY_LAST_SENT"].clear()

    def tearDown(self):
        self.tmp.cleanup()

    def test_iphone_model_ua_across_wifi_and_cellular_keeps_single_slot(self):
        iphone_ua = "clash.meta/1.19.34 Clash/v1.0.19.232 Darwin/27.2.0 iPhone18,3"
        verge_ua = "clash-verge/v2.5.10"

        # 1. Desktop Clash Verge + iPhone18,3 on home Wi-Fi fill the 2-device limit
        h1 = StubSubHandler("/s/tok-zhao-1234", verge_ua, "36.113.181.237")
        self.ns["Handler"].send_subscription(h1, "tok-zhao-1234")
        self.assertEqual(200, h1.status)

        h2 = StubSubHandler("/s/tok-zhao-1234", iphone_ua, "36.113.181.237")
        self.ns["Handler"].send_subscription(h2, "tok-zhao-1234")
        self.assertEqual(200, h2.status)

        # 2. Same iPhone18,3 hops to cellular / another subnet -> still recognized as same device!
        h3 = StubSubHandler("/s/tok-zhao-1234", iphone_ua, "36.45.4.41")
        self.ns["Handler"].send_subscription(h3, "tok-zhao-1234")
        self.assertEqual(200, h3.status)

        h4 = StubSubHandler("/s/tok-zhao-1234", iphone_ua, "117.61.7.127")
        self.ns["Handler"].send_subscription(h4, "tok-zhao-1234")
        self.assertEqual(200, h4.status)

        # 3. Clash Verge refreshing through the VPS's own proxy IP -> allowed & doesn't overwrite real IP
        h5 = StubSubHandler("/s/tok-zhao-1234", verge_ua, "52.65.13.88")
        self.ns["Handler"].send_subscription(h5, "tok-zhao-1234")
        self.assertEqual(200, h5.status)

        ok_rows = self.ns["subscription_clients_for_user"]("zhao")
        self.assertEqual(2, len(ok_rows))
        verge_rows = [r for r in ok_rows if r["client"] == "Clash Verge"]
        self.assertEqual("36.113.181.237", verge_rows[0]["ip"])

        # 4. Different iPhone model or generic 3rd device on external IP -> still blocked!
        other_iphone = StubSubHandler(
            "/s/tok-zhao-1234",
            "clash.meta/1.19.34 Clash/v1.0.19.232 Darwin/27.2.0 iPhone17,1",
            "117.61.7.127",
        )
        sent: list[tuple] = []
        self.ns["dispatch_notification"] = lambda cfg, title, body: sent.append((title, body)) or ["Bark"]
        self.ns["Handler"].send_subscription(other_iphone, "tok-zhao-1234")
        for t in threading.enumerate():
            if t.name == "hy2-aio-notify":
                t.join(timeout=2)
        self.assertEqual(403, other_iphone.status)
        self.assertEqual(1, len(sent))

        # 5. Same rejected device retrying from another subnet within 30m cooldown -> deduplicated (no alert spam)
        other_iphone_hop = StubSubHandler(
            "/s/tok-zhao-1234",
            "clash.meta/1.19.34 Clash/v1.0.19.232 Darwin/27.2.0 iPhone17,1",
            "223.104.5.99",
        )
        self.ns["Handler"].send_subscription(other_iphone_hop, "tok-zhao-1234")
        for t in threading.enumerate():
            if t.name == "hy2-aio-notify":
                t.join(timeout=2)
        self.assertEqual(403, other_iphone_hop.status)
        self.assertEqual(1, len(sent))

    def test_loopback_blocked_request_never_alerts(self):
        self.users["zhao"]["max_sub_devices"] = 1
        h1 = StubSubHandler("/s/tok-zhao-1234", "clash-verge/v2.5.10", "36.113.181.237")
        self.ns["Handler"].send_subscription(h1, "tok-zhao-1234")
        self.assertEqual(200, h1.status)

        sent: list[tuple] = []
        self.ns["dispatch_notification"] = lambda cfg, title, body: sent.append((title, body)) or ["Bark"]
        local_curl = StubSubHandler("/s/tok-zhao-1234", "curl/8.18.0", "127.0.0.1")
        self.ns["Handler"].send_subscription(local_curl, "tok-zhao-1234")
        for t in threading.enumerate():
            if t.name == "hy2-aio-notify":
                t.join(timeout=2)
        self.assertEqual(403, local_curl.status)
        self.assertEqual([], sent)


if __name__ == "__main__":
    unittest.main()

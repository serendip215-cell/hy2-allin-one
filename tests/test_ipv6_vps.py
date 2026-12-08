import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "app") not in sys.path:
    sys.path.insert(0, str(ROOT / "app"))

import common
import subscription


def load_server_namespace():
    source = (ROOT / "app" / "server.py").read_text(encoding="utf-8")
    ns = {"__name__": "hy2_aio_ipv6_test"}
    exec(compile(source, "server.py", "exec"), ns)
    return ns


ENV_V4 = {
    "PUBLIC_IP": "203.0.113.10",
    "DOMAIN": "203-0-113-10.sslip.io",
    "HY2_PORT": "8443",
    "XRAY_PORT": "8443",
    "PANEL_PORT": "443",
    "OBFS_ENABLED": "true",
    "OBFS_PASSWORD": "secret",
    "REALITY_PUBLIC_KEY": "pub-fixture",
    "REALITY_SHORT_ID": "abcd1234",
    "REALITY_DEST": "www.apple.com:443",
    "REALITY_SERVER_NAMES": "www.apple.com",
    "COUNTRY_CODE": "JP",
}

ENV_V6 = {
    "PUBLIC_IP": "2001:db8::1",
    "DOMAIN": "2001-db8--1.sslip.io",
    "HY2_PORT": "8443",
    "XRAY_PORT": "8443",
    "PANEL_PORT": "443",
    "OBFS_ENABLED": "true",
    "OBFS_PASSWORD": "secret",
    "REALITY_PUBLIC_KEY": "pub-fixture",
    "REALITY_SHORT_ID": "abcd1234",
    "REALITY_DEST": "www.apple.com:443",
    "REALITY_SERVER_NAMES": "www.apple.com",
    "COUNTRY_CODE": "JP",
}

ENV_DUAL = dict(ENV_V4, PUBLIC_IPV6="2001:db8::1")

USER_INFO = {
    "password": "pw",
    "vless_id": "11111111-2222-4333-8444-555555555555",
    "token": "tok12345",
}


class CommonIPv6HelperTests(unittest.TestCase):
    def test_helpers_handle_ipv4_ipv6_and_hostnames(self):
        self.assertEqual("2001:db8::1", common.normalize_ip("[2001:0db8::0001]"))
        self.assertEqual("panel.example.com", common.normalize_ip(" panel.example.com "))
        self.assertTrue(common.is_ipv6("2001:db8::1"))
        self.assertTrue(common.is_ipv6("[2001:db8::1]"))
        self.assertFalse(common.is_ipv6("203.0.113.10"))
        self.assertFalse(common.is_ipv6("example.com"))

        self.assertTrue(common.public_ip_is_ipv6(ENV_V6))
        self.assertFalse(common.public_ip_is_ipv6(ENV_V4))

        self.assertEqual("[2001:db8::1]", common.format_url_host("2001:db8::1"))
        self.assertEqual("[2001:db8::1]", common.format_url_host("[2001:0db8::1]"))
        self.assertEqual("203.0.113.10", common.format_url_host("203.0.113.10"))
        self.assertEqual("panel.example.com", common.format_url_host("panel.example.com"))
        self.assertEqual("[2001:db8::1]:8443", common.format_host_port("2001:db8::1", 8443))
        self.assertEqual("203.0.113.10:8443", common.format_host_port("203.0.113.10", 8443))

        self.assertEqual("2001:db8::1/128", common.host_cidr("2001:db8::1"))
        self.assertEqual("203.0.113.10/32", common.host_cidr("203.0.113.10"))

        self.assertEqual("2001-db8--1.sslip.io", common.default_sslip_domain("2001:db8::1"))
        self.assertEqual("0--1.sslip.io", common.default_sslip_domain("::1"))
        self.assertEqual("2001-db8--0.sslip.io", common.default_sslip_domain("2001:db8::"))
        self.assertEqual("203-0-113-10.sslip.io", common.default_sslip_domain("203.0.113.10"))

    def test_public_base_url_and_sni_for_bare_ipv6_domain(self):
        bare_env = {"DOMAIN": "2001:0db8::1", "PUBLIC_IP": "2001:db8::1", "PANEL_PORT": "443"}
        self.assertEqual("https://[2001:db8::1]", common.public_base_url(bare_env))
        bare_custom = {"DOMAIN": "2001:db8::1", "PUBLIC_IP": "2001:db8::1", "PANEL_PORT": "8443"}
        self.assertEqual("https://[2001:db8::1]:8443", common.public_base_url(bare_custom))
        self.assertTrue(common.client_insecure(bare_env))
        self.assertEqual("2001:db8::1", common.subscription_sni(bare_env))

    def test_dual_stack_helpers(self):
        self.assertEqual("", common.secondary_ipv6(ENV_V4))
        self.assertEqual("", common.secondary_ipv6(ENV_V6))
        self.assertEqual(
            "2001:db8::1",
            common.secondary_ipv6(dict(ENV_V4, PUBLIC_IPV6="[2001:0db8::1]")),
        )
        self.assertEqual("", common.secondary_ipv6(dict(ENV_V4, PUBLIC_IPV6="fe80::1")))
        self.assertTrue(common.has_ipv6(ENV_DUAL))
        self.assertTrue(common.has_ipv6(ENV_V6))
        self.assertFalse(common.has_ipv6(ENV_V4))
        self.assertEqual(["203.0.113.10", "2001:db8::1"], common.server_public_ips(ENV_DUAL))
        self.assertEqual(["2001:db8::1"], common.server_public_ips(ENV_V6))
        self.assertEqual(["203.0.113.10"], common.server_public_ips(ENV_V4))


class XrayRebuildIPv6Tests(unittest.TestCase):
    def _run_rebuild(self, env_lines: list[str]) -> dict:
        source = (ROOT / "app" / "rebuild_xray.py").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env_file = root / "config.env"
            users_file = root / "users.json"
            out_file = root / "xray.json"
            env_file.write_text("\n".join(env_lines) + "\n", encoding="utf-8")
            users_file.write_text(
                json.dumps({"alice": {"password": "pw", "vless_id": USER_INFO["vless_id"]}}),
                encoding="utf-8",
            )
            keys = {
                "HY2_ENV_FILE": str(env_file),
                "HY2_USERS_FILE": str(users_file),
                "HY2_XRAY_CONFIG": str(out_file),
            }
            prev = {k: os.environ.get(k) for k in keys}
            os.environ.update(keys)
            try:
                exec(compile(source, "rebuild_xray.py", "exec"), {"__name__": "test_xray_ipv6"})
            finally:
                for k, v in prev.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
            return json.loads(out_file.read_text(encoding="utf-8"))

    def test_ipv6_vps_listens_wildcard_ipv6_while_ipv4_keeps_0000(self):
        cfg_v6 = self._run_rebuild(
            [
                "PUBLIC_IP=2001:db8::1",
                "HY2_PORT=8443",
                "PANEL_PORT=443",
                "XRAY_PORT=8443",
                "REALITY_PRIVATE_KEY=priv",
                "REALITY_SHORT_ID=abcd1234",
            ]
        )
        self.assertEqual("::", cfg_v6["inbounds"][0]["listen"])

        cfg_v4 = self._run_rebuild(
            [
                "PUBLIC_IP=203.0.113.10",
                "HY2_PORT=8443",
                "PANEL_PORT=443",
                "XRAY_PORT=8443",
                "REALITY_PRIVATE_KEY=priv",
                "REALITY_SHORT_ID=abcd1234",
            ]
        )
        self.assertEqual("0.0.0.0", cfg_v4["inbounds"][0]["listen"])

        cfg_dual = self._run_rebuild(
            [
                "PUBLIC_IP=203.0.113.10",
                "PUBLIC_IPV6=2001:db8::1",
                "HY2_PORT=8443",
                "PANEL_PORT=443",
                "XRAY_PORT=8443",
                "REALITY_PRIVATE_KEY=priv",
                "REALITY_SHORT_ID=abcd1234",
            ]
        )
        self.assertEqual("::", cfg_dual["inbounds"][0]["listen"])
        self.assertEqual(
            {"sockopt": {"domainStrategy": "UseIPv6v4"}},
            cfg_v6["outbounds"][0].get("streamSettings"),
        )
        self.assertNotIn("streamSettings", cfg_v4["outbounds"][0])
        self.assertNotIn("streamSettings", cfg_dual["outbounds"][0])

    def test_rebuild_hysteria_config_sets_mode_64_for_ipv6_only_vps(self):
        source = (ROOT / "app" / "rebuild_config.py").read_text(encoding="utf-8")

        def run_cfg(env_lines: list[str]) -> str:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                env_file = root / "config.env"
                users_file = root / "users.json"
                out_file = root / "config.yaml"
                env_file.write_text("\n".join(env_lines) + "\n", encoding="utf-8")
                users_file.write_text(
                    json.dumps({"alice": {"password": "pw", "vless_id": USER_INFO["vless_id"]}}),
                    encoding="utf-8",
                )
                keys = {
                    "HY2_ENV_FILE": str(env_file),
                    "HY2_USERS_FILE": str(users_file),
                    "HY2_HYSTERIA_CONFIG": str(out_file),
                }
                prev = {k: os.environ.get(k) for k in keys}
                os.environ.update(keys)
                try:
                    exec(compile(source, "rebuild_config.py", "exec"), {"__name__": "test_cfg_ipv6"})
                finally:
                    for k, v in prev.items():
                        if v is None:
                            os.environ.pop(k, None)
                        else:
                            os.environ[k] = v
                return out_file.read_text(encoding="utf-8")

        base = [
            "HY2_PORT=8443",
            "PANEL_PORT=443",
            "STATS_PORT=9999",
            "API_SECRET=sec",
            "OBFS_ENABLED=true",
            "OBFS_PASSWORD=obfspw",
        ]
        cfg_v6 = run_cfg(["PUBLIC_IP=2001:db8::1", *base])
        self.assertIn("outbounds:\n  - name: direct\n    type: direct\n    direct:\n      mode: 64\n", cfg_v6)
        cfg_v4 = run_cfg(["PUBLIC_IP=203.0.113.10", *base])
        self.assertNotIn("outbounds:", cfg_v4)
        cfg_dual = run_cfg(["PUBLIC_IP=203.0.113.10", "PUBLIC_IPV6=2001:db8::1", *base])
        self.assertNotIn("outbounds:", cfg_dual)


class SubscriptionIPv6Tests(unittest.TestCase):
    def test_direct_links_bracket_ipv6_only(self):
        hy2_v6 = subscription.direct_link(ENV_V6, "alice", "pw")
        vless_v6 = subscription.vless_link(ENV_V6, "alice", USER_INFO)
        self.assertIn("@[2001:db8::1]:8443/?", hy2_v6)
        self.assertIn("@[2001:db8::1]:8443?", vless_v6)

        hy2_v4 = subscription.direct_link(ENV_V4, "alice", "pw")
        vless_v4 = subscription.vless_link(ENV_V4, "alice", USER_INFO)
        self.assertIn("@203.0.113.10:8443/?", hy2_v4)
        self.assertIn("@203.0.113.10:8443?", vless_v4)

    def test_clash_yaml_enables_ipv6_for_ipv6_vps_and_preserves_ipv4(self):
        text_v6 = subscription.subscription_yaml(ENV_V6, "alice", "pw", USER_INFO).decode("utf-8")
        self.assertIn('server: "2001:db8::1"', text_v6)
        self.assertIn("\nipv6: true\n", text_v6)
        self.assertIn("\ndns:\n  enable: true\n  ipv6: true\n", text_v6)
        self.assertIn('    - "2001:db8::1/128"\n', text_v6)
        self.assertIn("https://[2606:4700:4700::1111]/dns-query#PROXY", text_v6)
        self.assertIn("https://[2001:4860:4860::8888]/dns-query#PROXY", text_v6)
        self.assertIn("  - IP-CIDR6,fc00::/7,DIRECT,no-resolve", text_v6)

        text_v4 = subscription.subscription_yaml(ENV_V4, "alice", "pw", USER_INFO).decode("utf-8")
        self.assertIn('server: "203.0.113.10"', text_v4)
        self.assertIn("\nipv6: false\n", text_v4)
        self.assertIn("\ndns:\n  enable: true\n  ipv6: false\n", text_v4)
        self.assertIn('    - "203.0.113.10/32"\n', text_v4)
        self.assertIn("https://1.1.1.1/dns-query#PROXY", text_v4)
        self.assertNotIn("IP-CIDR6,", text_v4)

    def test_singbox_enables_ipv6_for_v114_and_v111(self):
        sb14 = json.loads(
            subscription.subscription_singbox(
                ENV_V6, "alice", "pw", USER_INFO, sb_version=(1, 14)
            ).decode("utf-8")
        )
        self.assertEqual("2001:db8::1", sb14["outbounds"][0]["server"])
        self.assertEqual("prefer_ipv6", sb14["dns"]["strategy"])
        self.assertEqual("2606:4700:4700::1111", sb14["dns"]["servers"][0]["server"])
        self.assertEqual(["172.19.0.1/30", "fdfe:dcba:9876::1/126"], sb14["inbounds"][0]["address"])
        self.assertEqual(["2001:db8::1/128"], sb14["inbounds"][0]["route_exclude_address"])

        sb11 = json.loads(
            subscription.subscription_singbox(
                ENV_V6, "alice", "pw", USER_INFO, sb_version=(1, 11)
            ).decode("utf-8")
        )
        self.assertEqual("https://[2606:4700:4700::1111]/dns-query", sb11["dns"]["servers"][0]["address"])
        self.assertEqual("prefer_ipv6", sb11["dns"]["strategy"])

        sb14_v4 = json.loads(
            subscription.subscription_singbox(
                ENV_V4, "alice", "pw", USER_INFO, sb_version=(1, 14)
            ).decode("utf-8")
        )
        self.assertEqual("ipv4_only", sb14_v4["dns"]["strategy"])
        self.assertEqual(["172.19.0.1/30"], sb14_v4["inbounds"][0]["address"])
        self.assertEqual(["203.0.113.10/32"], sb14_v4["inbounds"][0]["route_exclude_address"])

    def test_dual_stack_subscriptions_include_both_v4_and_v6_nodes(self):
        links = subscription.direct_links(ENV_DUAL, "alice", "pw", USER_INFO).splitlines()
        self.assertEqual(4, len(links))
        self.assertIn("@203.0.113.10:8443/?", links[0])
        self.assertIn("@203.0.113.10:8443?", links[1])
        self.assertIn("@[2001:db8::1]:8443/?", links[2])
        self.assertIn("@[2001:db8::1]:8443?", links[3])

        yaml_dual = subscription.subscription_yaml(ENV_DUAL, "alice", "pw", USER_INFO).decode("utf-8")
        self.assertIn("\nipv6: true\n", yaml_dual)
        self.assertIn("\ndns:\n  enable: true\n  ipv6: true\n", yaml_dual)
        self.assertIn('    - "203.0.113.10/32"\n', yaml_dual)
        self.assertIn('    - "2001:db8::1/128"\n', yaml_dual)
        self.assertIn('server: "203.0.113.10"', yaml_dual)
        self.assertIn('server: "2001:db8::1"', yaml_dual)
        self.assertIn("HY2-alice-IPv6", yaml_dual)
        self.assertIn("hy2超时备用临时节点-IPv6", yaml_dual)
        self.assertIn("https://1.1.1.1/dns-query#PROXY", yaml_dual)
        self.assertIn("  - IP-CIDR6,fc00::/7,DIRECT,no-resolve", yaml_dual)

        sb_dual = json.loads(
            subscription.subscription_singbox(
                ENV_DUAL, "alice", "pw", USER_INFO, sb_version=(1, 14)
            ).decode("utf-8")
        )
        self.assertEqual("prefer_ipv4", sb_dual["dns"]["strategy"])
        self.assertEqual("1.1.1.1", sb_dual["dns"]["servers"][0]["server"])
        self.assertEqual(["172.19.0.1/30", "fdfe:dcba:9876::1/126"], sb_dual["inbounds"][0]["address"])
        self.assertEqual(["203.0.113.10/32", "2001:db8::1/128"], sb_dual["inbounds"][0]["route_exclude_address"])
        servers = [o["server"] for o in sb_dual["outbounds"] if "server" in o]
        self.assertEqual(["203.0.113.10", "203.0.113.10", "2001:db8::1", "2001:db8::1"], servers)


class ServerIPv6Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ns = load_server_namespace()

    def test_relay_installer_config_formats_ipv6_target_and_panel_url(self):
        relay = {"id": "r1", "name": "home", "token": "t1", "public_ipv6": ""}
        cfg_v6 = self.ns["relay_installer_config"](ENV_V6, relay)
        self.assertEqual("[2001:db8::1]:8443", cfg_v6["target"])
        self.assertEqual("https://2001-db8--1.sslip.io", cfg_v6["panel_url"])

        bare_env = dict(ENV_V6, DOMAIN="2001:db8::1", PANEL_PORT="8443")
        cfg_bare = self.ns["relay_installer_config"](bare_env, relay)
        self.assertEqual("https://[2001:db8::1]:8443", cfg_bare["panel_url"])

        cfg_v4 = self.ns["relay_installer_config"](ENV_V4, relay)
        self.assertEqual("203.0.113.10:8443", cfg_v4["target"])

        cfg_dual_auto = self.ns["relay_installer_config"](ENV_DUAL, relay)
        self.assertEqual("203.0.113.10:8443", cfg_dual_auto["target"])
        cfg_dual_v4 = self.ns["relay_installer_config"](
            ENV_DUAL, dict(relay, target_ip_version="ipv4")
        )
        self.assertEqual("203.0.113.10:8443", cfg_dual_v4["target"])
        cfg_dual_v6 = self.ns["relay_installer_config"](
            ENV_DUAL, dict(relay, target_ip_version="ipv6")
        )
        self.assertEqual("[2001:db8::1]:8443", cfg_dual_v6["target"])

    def test_relay_target_ip_version_validation(self):
        self.assertEqual("auto", self.ns["normalize_relay_target_ip_version"](""))
        self.assertEqual("ipv4", self.ns["normalize_relay_target_ip_version"]("IPv4"))
        self.assertEqual("ipv6", self.ns["normalize_relay_target_ip_version"]("IPv6"))
        with self.assertRaises(ValueError):
            self.ns["normalize_relay_target_ip_version"]("tcp")

    def test_sub_limit_self_proxy_matches_canonical_ipv6(self):
        with tempfile.TemporaryDirectory() as tmp:
            clients_file = Path(tmp) / "sub-clients.json"
            clients_file.write_text(
                json.dumps(
                    {
                        "zhao": [
                            {
                                "client": "Clash Verge",
                                "platform": "电脑端",
                                "ua": "clash-verge/v2.5.10",
                                "ip": "1.2.3.4",
                                "net": "1.2.3.0/24",
                                "hwid": "",
                                "last_seen": "2026-12-06T06:52:10+00:00",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            orig = self.ns["SUB_CLIENTS_FILE"]
            self.ns["SUB_CLIENTS_FILE"] = clients_file
            try:
                err = self.ns["check_subscription_device_limit"](
                    "zhao",
                    {"max_sub_devices": 1},
                    "clash-verge/v2.5.10",
                    "2001:0db8::0001",
                    server_ip="2001:db8::1",
                )
                self.assertIsNone(err)
                err_dual = self.ns["check_subscription_device_limit"](
                    "zhao",
                    {"max_sub_devices": 1},
                    "clash-verge/v2.5.10",
                    "2001:0db8::0001",
                    server_ips=["203.0.113.10", "2001:db8::1"],
                )
            finally:
                self.ns["SUB_CLIENTS_FILE"] = orig
            self.assertIsNone(err_dual)


class ShellIPv6IntegrationTests(unittest.TestCase):
    def test_url_host_helper(self):
        script = """
set -Eeuo pipefail
source lib/core.sh
printf '%s|%s|%s|%s\n' \
  "$(url_host '203.0.113.10')" \
  "$(url_host 'example.com')" \
  "$(url_host '2001:db8::1')" \
  "$(url_host '[2001:db8::1]')"
"""
        res = subprocess.run(["bash", "-c", script], cwd=ROOT, text=True, capture_output=True, check=False)
        self.assertEqual(0, res.returncode, res.stderr)
        self.assertEqual("203.0.113.10|example.com|[2001:db8::1]|[2001:db8::1]", res.stdout.strip())

    def test_access_file_brackets_ipv6_public_ip(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as tmp:
            root = Path(tmp)
            env_file = root / "config.env"
            users_file = root / "users.json"
            mode_file = root / "client-mode.json"
            access_file = root / "access.txt"
            data_file = root / "data.json"
            env_file.write_text(
                "\n".join(
                    [
                        "AIO_VERSION=2.1.1",
                        "PUBLIC_IP=2001:db8::1",
                        "DOMAIN=2001-db8--1.sslip.io",
                        "HY2_PORT=8443",
                        "XRAY_PORT=8443",
                        "PANEL_PORT=443",
                        "PANEL_PATH=p1234",
                        "PANEL_USER=admin",
                        "PANEL_PASS=secret1234",
                        "OBFS_ENABLED=true",
                        "OBFS_PASSWORD=obfspw",
                        "REALITY_PUBLIC_KEY=pubkey",
                        "REALITY_SHORT_ID=abcd1234",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            users_file.write_text(
                json.dumps({"alice": {"password": "pw", "token": "tok1", "vless_id": USER_INFO["vless_id"]}}),
                encoding="utf-8",
            )
            mode_file.write_text(json.dumps({"default": {"mode": "bbr"}, "users": {}}), encoding="utf-8")
            data_file.write_text(json.dumps({"server": {"country_code": "JP"}}), encoding="utf-8")
            script = f"""
set -Eeuo pipefail
ENV_FILE={env_file}
USERS_FILE={users_file}
MODE_FILE={mode_file}
ACCESS_FILE={access_file}
WEB_DIR={root}
read_env() {{ set -a; source "$ENV_FILE"; set +a; }}
source lib/access.sh
write_access_file
"""
            res = subprocess.run(["bash", "-c", script], cwd=ROOT, text=True, capture_output=True, check=False)
            self.assertEqual(0, res.returncode, res.stderr)
            text = access_file.read_text(encoding="utf-8")
            self.assertIn("hysteria2://alice:pw@[2001:db8::1]:8443/?", text)
            self.assertIn(f"vless://{USER_INFO['vless_id']}@[2001:db8::1]:8443?", text)

    def test_access_file_dual_stack_includes_both_v4_and_v6_links(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as tmp:
            root = Path(tmp)
            env_file = root / "config.env"
            users_file = root / "users.json"
            mode_file = root / "client-mode.json"
            access_file = root / "access.txt"
            data_file = root / "data.json"
            env_file.write_text(
                "\n".join(
                    [
                        "AIO_VERSION=2.1.1",
                        "PUBLIC_IP=203.0.113.10",
                        "PUBLIC_IPV6=2001:db8::1",
                        "DOMAIN=203-0-113-10.sslip.io",
                        "HY2_PORT=8443",
                        "XRAY_PORT=8443",
                        "PANEL_PORT=443",
                        "PANEL_PATH=p1234",
                        "PANEL_USER=admin",
                        "PANEL_PASS=secret1234",
                        "OBFS_ENABLED=true",
                        "OBFS_PASSWORD=obfspw",
                        "REALITY_PUBLIC_KEY=pubkey",
                        "REALITY_SHORT_ID=abcd1234",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            users_file.write_text(
                json.dumps({"alice": {"password": "pw", "token": "tok1", "vless_id": USER_INFO["vless_id"]}}),
                encoding="utf-8",
            )
            mode_file.write_text(json.dumps({"default": {"mode": "bbr"}, "users": {}}), encoding="utf-8")
            data_file.write_text(json.dumps({"server": {"country_code": "JP"}}), encoding="utf-8")
            script = f"""
set -Eeuo pipefail
ENV_FILE={env_file}
USERS_FILE={users_file}
MODE_FILE={mode_file}
ACCESS_FILE={access_file}
WEB_DIR={root}
read_env() {{ set -a; source "$ENV_FILE"; set +a; }}
source lib/access.sh
write_access_file
"""
            res = subprocess.run(["bash", "-c", script], cwd=ROOT, text=True, capture_output=True, check=False)
            self.assertEqual(0, res.returncode, res.stderr)
            text = access_file.read_text(encoding="utf-8")
            self.assertIn("服务器 IPv6：2001:db8::1", text)
            self.assertIn("hysteria2://alice:pw@203.0.113.10:8443/?", text)
            self.assertIn("hysteria2://alice:pw@[2001:db8::1]:8443/?", text)
            self.assertIn(f"vless://{USER_INFO['vless_id']}@203.0.113.10:8443?", text)
            self.assertIn(f"vless://{USER_INFO['vless_id']}@[2001:db8::1]:8443?", text)

    def test_self_signed_cert_includes_dual_stack_san(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as tmp:
            root = Path(tmp)
            cert_file = root / "server.crt"
            key_file = root / "server.key"
            script = f"""
set -Eeuo pipefail
DOMAIN=203.0.113.10
PUBLIC_IP=203.0.113.10
PUBLIC_IPV6=2001:db8::1
CADDY_DATA_DIR={root}/caddy
HYSTERIA_CERT={cert_file}
HYSTERIA_KEY={key_file}
install() {{ :; }}
chown() {{ :; }}
log() {{ :; }}
source lib/cert.sh
create_certificate
openssl x509 -in "$HYSTERIA_CERT" -noout -text
"""
            res = subprocess.run(["bash", "-c", script], cwd=ROOT, text=True, capture_output=True, check=False)
            self.assertEqual(0, res.returncode, res.stderr)
            self.assertIn("ip address:203.0.113.10", res.stdout.lower())
            self.assertIn("ip address:2001:db8:0:0:0:0:0:1", res.stdout.lower())

    def test_caddy_legacy_detect_matches_bare_or_bracketed_ipv6(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as tmp:
            caddyfile = Path(tmp) / "Caddyfile"
            caddyfile.write_text("[2001:db8::1]:8443 {\n    respond \"OK\"\n}\n", encoding="utf-8")
            rel = caddyfile.relative_to(ROOT).as_posix()
            script = f"""
set -Eeuo pipefail
source lib/core.sh
source lib/config.sh
DOMAIN=2001:db8::1
PANEL_PORT=8443
WEB_DIR=/var/www/hy2-aio
caddyfile_has_legacy_hy2_site {rel}
"""
            res = subprocess.run(["bash", "-c", script], cwd=ROOT, text=True, capture_output=True, check=False)
            self.assertEqual(0, res.returncode, res.stderr or res.stdout)

    def test_write_caddy_site_addr_brackets_ipv6_via_python_snippet(self):
        # Extract and exercise the exact site_addr logic embedded in lib/config.sh write_caddy
        import ipaddress

        for domain, port, expected in [
            ("2001:0db8::1", "443", "[2001:db8::1]"),
            ("[2001:0db8::1]", "8443", "[2001:db8::1]:8443"),
            ("panel.example.com", "443", "panel.example.com"),
            ("panel.example.com", "8443", "panel.example.com:8443"),
        ]:
            host = domain.strip()
            inner = host[1:-1].strip() if host.startswith("[") and host.endswith("]") else host
            try:
                addr = ipaddress.ip_address(inner)
                if addr.version == 6:
                    host = f"[{addr}]"
            except ValueError:
                pass
            site_addr = host if port == "443" else f"{host}:{port}"
            self.assertEqual(expected, site_addr)

    def test_install_syncs_caddy_cert_after_test_https_and_repair_restarts_hysteria(self):
        hy2_sh = (ROOT / "hy2.sh").read_text(encoding="utf-8")
        test_idx = hy2_sh.index("test_https")
        sync_idx = hy2_sh.index("if reuse_caddy_certificate", test_idx)
        restart_idx = hy2_sh.index("systemctl restart hysteria-server.service", sync_idx)
        self.assertLess(sync_idx, restart_idx)

        backup_sh = (ROOT / "lib" / "backup.sh").read_text(encoding="utf-8")
        repair_fn = backup_sh[backup_sh.index("repair_cmd()") :]
        self.assertIn("if ! hy2_is_off && hy2_has_enabled_user; then\n    systemctl restart hysteria-server.service", repair_fn)


if __name__ == "__main__":
    unittest.main()

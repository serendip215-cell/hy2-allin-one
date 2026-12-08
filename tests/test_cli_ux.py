import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def run_bash(script: str, stdin: str = "") -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "-c", script],
        cwd=ROOT,
        input=stdin,
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
    )


class InstallFlagsAndShorthandTests(unittest.TestCase):
    def test_parse_traffic_shorthand(self):
        script = """
set -Eeuo pipefail
source lib/core.sh
source ./hy2.sh
parse_traffic_shorthand 500mb
prompt_traffic_plan
printf '%s|%s\n' "$TOTAL_BYTES" "$TRAFFIC_PLAN_LABEL"
parse_traffic_shorthand 1.5tb
prompt_traffic_plan
printf '%s|%s\n' "$TOTAL_BYTES" "$TRAFFIC_PLAN_LABEL"
parse_traffic_shorthand unlimited
prompt_traffic_plan
printf '%s|%s\n' "$TOTAL_BYTES" "$TRAFFIC_PLAN_LABEL"
parse_traffic_shorthand 0
prompt_traffic_plan
printf '%s|%s\n' "$TOTAL_BYTES" "$TRAFFIC_PLAN_LABEL"
"""
        res = run_bash(script)
        self.assertEqual(0, res.returncode, res.stderr or res.stdout)
        lines = [line for line in res.stdout.splitlines() if "|" in line]
        self.assertEqual(
            [
                "500000000|500 MB",
                "1500000000000|1.5 TB",
                "0|无限流量",
                "0|无限流量",
            ],
            lines,
        )

    def test_parse_traffic_shorthand_rejects_invalid(self):
        res = run_bash(
            "set -Eeuo pipefail\nsource ./hy2.sh\nparse_traffic_shorthand abc\n"
        )
        self.assertNotEqual(0, res.returncode)

    def test_parse_install_args_sets_all_flags(self):
        script = """
set -Eeuo pipefail
source lib/core.sh
source ./hy2.sh
parse_install_args -y --ip=203.0.113.10 --ipv6 2001:db8::1 --domain panel.example.com --port 9443 --panel-port=8443 --users 8 --traffic 2TB --no-obfs --hop --repo alice/hy2 --ref main
printf '%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s\n' \
  "$HY2_NONINTERACTIVE" "$HY2_PUBLIC_IP" "$HY2_PUBLIC_IPV6" "$HY2_DOMAIN" \
  "$HY2_PORT" "$HY2_PANEL_PORT" "$HY2_USERS" "$HY2_TOTAL_UNIT" "$HY2_TOTAL_VALUE" \
  "$HY2_OBFS" "$HY2_PORT_HOP" "$HY2_REPO" "$HY2_REPO_REF"
"""
        res = run_bash(script)
        self.assertEqual(0, res.returncode, res.stderr or res.stdout)
        self.assertEqual(
            "1|203.0.113.10|2001:db8::1|panel.example.com|9443|8443|8|tb|2|0|1|alice/hy2|main",
            res.stdout.strip(),
        )

    def test_default_repo_and_api_rate_limit_fallback(self):
        script = """
set -Eeuo pipefail
source ./hy2.sh
printf '%s|%s\n' "$REPO_SLUG" "$REPO_REF"
_bootstrap_curl() { return 22; }
pin_github_raw_to_commit
printf 'URL=%s\n' "$REPO_URL"
"""
        res = run_bash(script)
        self.assertEqual(0, res.returncode, res.stderr or res.stdout)
        self.assertIn("serendip215-cell/hy2-allin-one|main", res.stdout)
        self.assertIn(
            "URL=https://raw.githubusercontent.com/serendip215-cell/hy2-allin-one/main",
            res.stdout,
        )


class InteractiveMenuUxTests(unittest.TestCase):
    def test_show_menu_has_grouped_sequential_items_and_live_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / "config.env"
            env_file.write_text(
                "PUBLIC_IP=203.0.113.10\nPUBLIC_IPV6=2001:db8::1\nDOMAIN=panel.example.com\nPANEL_PORT=443\nPANEL_PATH=p1234\n",
                encoding="utf-8",
            )
            script = f"""
set -Eeuo pipefail
HY2_ENV_FILE={env_file}
AIO_VERSION=2.1.1
source lib/core.sh
source lib/cli.sh
show_menu
"""
            res = run_bash(script)
            self.assertEqual(0, res.returncode, res.stderr or res.stdout)
            out = res.stdout
            self.assertIn("管理控制台", out)
            self.assertIn("IPv4 + IPv6 双栈（203.0.113.10 / 2001:db8::1）", out)
            self.assertIn("https://panel.example.com/p1234/", out)
            for idx in range(0, 17):
                self.assertIn(f"{idx})", out)
            self.assertNotIn("24)", out)
            self.assertNotIn("27)", out)

    def test_menu_interactive_exits_cleanly_on_zero_and_q(self):
        for key in ("0\n", "q\n", "\n0\n"):
            script = """
set -Eeuo pipefail
AIO_VERSION=2.1.1
source lib/core.sh
source lib/cli.sh
refresh_update_hint() { UPDATE_HINT=""; }
menu_interactive
"""
            res = run_bash(script, stdin=key)
            self.assertEqual(0, res.returncode, res.stderr or res.stdout)


if __name__ == "__main__":
    unittest.main()

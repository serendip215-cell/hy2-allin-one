import csv
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]

HISTORY_HEADER = [
    "时间",
    "整机接收",
    "整机发送",
    "整机合计",
    "CPU",
    "内存百分比",
    "用户",
    "在线设备",
    "用户上传",
    "用户下载",
    "用户合计",
]


def load_backend_namespace():
    source = (ROOT / "app" / "server.py").read_text(encoding="utf-8")
    namespace = {"__name__": "hy2_aio_user_traffic_test"}
    exec(compile(source, "server.py", "exec"), namespace)
    return namespace


def write_history(path: Path, rows: list[list[object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(HISTORY_HEADER)
        writer.writerows(rows)


def history_row(stamp: str, username: str, upload: int, download: int) -> list[object]:
    return [
        stamp,
        0,
        0,
        0,
        0,
        0,
        username,
        0,
        upload,
        download,
        upload + download,
    ]


class UserTrafficAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.namespace = load_backend_namespace()
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.users_file = self.root / "users.json"
        self.data_file = self.root / "data.json"
        self.history = self.root / "history.csv"
        self.users_file.write_text(
            json.dumps(
                {
                    "alice": {"password": "x", "token": "t", "disabled": False},
                    "bob": {"password": "y", "token": "u", "disabled": False},
                }
            )
            + "\n",
            encoding="utf-8",
        )
        self.data_file.write_text(
            json.dumps(
                {
                    "server": {"traffic": {"used": 2000}, "ip": "203.0.113.9"},
                    "users": [
                        {
                            "username": "alice",
                            "upload": 400,
                            "download": 1600,
                            "total": 2000,
                            "lifetime_total": 5000,
                        }
                    ],
                }
            )
            + "\n",
            encoding="utf-8",
        )
        self.namespace.update(
            {
                "USERS_FILE": self.users_file,
                "DATA_FILE": self.data_file,
                "HISTORY_CSV": self.history,
            }
        )

    def tearDown(self):
        self.temporary.cleanup()

    def analyze(self, username: str = "alice"):
        return self.namespace["user_traffic_analysis"](username)

    def test_rejects_invalid_username(self):
        with self.assertRaisesRegex(ValueError, "用户名"):
            self.analyze("bad name")

    def test_rejects_unknown_user(self):
        with self.assertRaisesRegex(ValueError, "用户不存在"):
            self.analyze("carol")

    def test_month_snapshot_without_history(self):
        payload = self.analyze()
        self.assertEqual(payload["username"], "alice")
        self.assertEqual(payload["month"]["upload"], 400)
        self.assertEqual(payload["month"]["download"], 1600)
        self.assertEqual(payload["month"]["total"], 2000)
        self.assertEqual(payload["month"]["lifetime_total"], 5000)
        self.assertEqual(payload["month"]["share_percent"], 100.0)
        self.assertEqual(payload["egress_ip"], "203.0.113.9")
        self.assertEqual(payload["series"], [])
        self.assertEqual(payload["live"], [])
        self.assertEqual(payload["sites"], [])
        self.assertEqual(payload["online"], 0)
        self.assertFalse(payload["has_history"])
        self.assertIsNone(payload["peak"])

    def test_series_uses_cumulative_deltas_and_skips_other_users(self):
        now = datetime.now(timezone.utc)
        t0 = (now - timedelta(minutes=15)).isoformat(timespec="seconds")
        t1 = (now - timedelta(minutes=10)).isoformat(timespec="seconds")
        t2 = (now - timedelta(minutes=5)).isoformat(timespec="seconds")
        write_history(
            self.history,
            [
                history_row(t0, "alice", 100, 200),
                history_row(t0, "bob", 900, 900),
                history_row(t1, "alice", 150, 500),
                history_row(t2, "alice", 180, 800),
            ],
        )
        payload = self.analyze()
        self.assertTrue(payload["has_history"])
        self.assertEqual(
            [(item["up"], item["down"]) for item in payload["series"]],
            [(50, 300), (30, 300)],
        )
        self.assertEqual(payload["series"][0]["t"], t1)
        self.assertEqual(payload["peak"]["t"], t1)
        self.assertEqual(payload["peak"]["total"], 350)

    def test_month_reset_does_not_create_negative_delta(self):
        now = datetime.now(timezone.utc)
        t0 = (now - timedelta(minutes=10)).isoformat(timespec="seconds")
        t1 = (now - timedelta(minutes=5)).isoformat(timespec="seconds")
        write_history(
            self.history,
            [
                history_row(t0, "alice", 1000, 2000),
                history_row(t1, "alice", 40, 80),
            ],
        )
        payload = self.analyze()
        self.assertEqual(payload["series"][0]["up"], 40)
        self.assertEqual(payload["series"][0]["down"], 80)

    def test_drops_samples_older_than_seven_days(self):
        now = datetime.now(timezone.utc)
        old = (now - timedelta(days=8)).isoformat(timespec="seconds")
        recent0 = (now - timedelta(hours=3)).isoformat(timespec="seconds")
        recent1 = (now - timedelta(hours=2)).isoformat(timespec="seconds")
        write_history(
            self.history,
            [
                history_row(old, "alice", 10, 10),
                history_row(recent0, "alice", 20, 30),
                history_row(recent1, "alice", 25, 40),
            ],
        )
        payload = self.analyze()
        self.assertEqual(len(payload["series"]), 1)
        self.assertEqual(payload["series"][0]["t"], recent1)
        self.assertEqual(payload["series"][0]["up"], 5)
        self.assertEqual(payload["series"][0]["down"], 10)

    def test_reads_rotated_history_before_current_file(self):
        now = datetime.now(timezone.utc)
        t0 = (now - timedelta(minutes=20)).isoformat(timespec="seconds")
        t1 = (now - timedelta(minutes=10)).isoformat(timespec="seconds")
        rotated = self.history.with_name("history.csv.1")
        write_history(rotated, [history_row(t0, "alice", 10, 20)])
        write_history(self.history, [history_row(t1, "alice", 40, 70)])
        payload = self.analyze()
        self.assertEqual(payload["series"][0]["up"], 30)
        self.assertEqual(payload["series"][0]["down"], 50)

    def test_zero_machine_usage_has_zero_share(self):
        self.data_file.write_text(
            json.dumps(
                {
                    "server": {"traffic": {"used": 0}},
                    "users": [
                        {
                            "username": "alice",
                            "upload": 0,
                            "download": 0,
                            "total": 0,
                            "lifetime_total": 0,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        payload = self.analyze()
        self.assertEqual(payload["month"]["share_percent"], 0.0)

    def test_handler_exposes_user_traffic_route(self):
        backend = (ROOT / "app" / "server.py").read_text(encoding="utf-8")
        self.assertIn('path == "/user/traffic"', backend)
        self.assertIn("user_traffic_analysis", backend)

    def test_stream_target_prefers_sniffed_hostname_and_request_ip(self):
        target = self.namespace["stream_target"](
            {
                "req_addr": "192.0.2.1:443",
                "hooked_req_addr": "www.example.com:443",
            }
        )
        self.assertEqual(target["host"], "www.example.com")
        self.assertEqual(target["ip"], "192.0.2.1")
        self.assertEqual(target["port"], "443")

    def test_stream_target_parses_ipv6(self):
        target = self.namespace["stream_target"](
            {"req_addr": "[2001:db8::1]:443", "hooked_req_addr": ""}
        )
        self.assertEqual(target["host"], "2001:db8::1")
        self.assertEqual(target["ip"], "2001:db8::1")
        self.assertEqual(target["port"], "443")

    def test_remember_user_streams_counts_deltas_and_unique_hits(self):
        state: dict = {}
        now = datetime.now(timezone.utc)
        t0 = (now - timedelta(minutes=2)).isoformat(timespec="seconds")
        t1 = now.isoformat(timespec="seconds")
        first = {
            "auth": "alice",
            "connection": 1,
            "stream": 4,
            "req_addr": "192.0.2.8:443",
            "hooked_req_addr": "cdn.example.com:443",
            "tx": 100,
            "rx": 400,
        }
        self.namespace["remember_user_streams"](state, [first], t0)
        first["tx"] = 150
        first["rx"] = 900
        self.namespace["remember_user_streams"](state, [first], t1)
        site = state["destinations"]["alice"]["cdn.example.com"]
        self.assertEqual(site["ip"], "192.0.2.8")
        self.assertEqual(site["upload"], 150)
        self.assertEqual(site["download"], 900)
        self.assertEqual(site["hits"], 1)
        self.assertEqual(site["first_seen"], t0)
        self.assertEqual(site["last_seen"], t1)

    def test_root_host_uses_registrable_domain(self):
        root = self.namespace["root_host"]
        self.assertEqual(root("bag.itunes.apple.com"), "apple.com")
        self.assertEqual(root("edge.microsoft.com"), "microsoft.com")
        self.assertEqual(root("192.0.2.8"), "192.0.2.8")
        self.assertEqual(root("foo.co.uk"), "foo.co.uk")

    def test_session_stats_pair_connect_and_disconnect(self):
        stats = self.namespace["session_stats_from_logs"](
            [
                '2026-09-16T10:00:00Z INFO client connected {"addr":"198.51.100.40:1234","id":"alice"}',
                '2026-09-16T10:05:00Z INFO client disconnected {"addr":"198.51.100.40:1234","id":"alice"}',
                '2026-09-16T10:00:00Z INFO client connected {"addr":"203.0.113.9:1","id":"bob"}',
            ],
            "alice",
        )
        self.assertEqual(stats["finished"], 1)
        self.assertEqual(stats["last_seconds"], 300)
        self.assertEqual(stats["by_ip"]["198.51.100.40"], 300)

    def test_sites_and_live_are_scoped_to_the_requested_user(self):
        self.namespace.update(
            {
                "STATE_FILE": self.root / "state.json",
                "hy2_is_off": lambda: False,
                "load_env": lambda: {"API_SECRET": "secret", "PUBLIC_IP": "203.0.113.9"},
                "hysteria_api": lambda path, secret, **kwargs: {
                    "streams": [
                        {
                            "auth": "alice",
                            "req_addr": "192.0.2.1:443",
                            "hooked_req_addr": "a.example:443",
                            "tx": 10,
                            "rx": 20,
                            "state": "estab",
                            "last_active_at": "now",
                        },
                        {
                            "auth": "bob",
                            "req_addr": "192.0.2.2:443",
                            "hooked_req_addr": "b.example:443",
                            "tx": 99,
                            "rx": 99,
                            "state": "estab",
                            "last_active_at": "now",
                        },
                    ]
                },
            }
        )
        (self.root / "state.json").write_text(
            json.dumps(
                {
                    "destinations": {
                        "alice": {
                            "a.example": {
                                "ip": "192.0.2.1",
                                "port": "443",
                                "upload": 10,
                                "download": 20,
                                "hits": 1,
                                "last_seen": datetime.now(timezone.utc).isoformat(
                                    timespec="seconds"
                                ),
                            }
                        },
                        "bob": {
                            "b.example": {
                                "ip": "192.0.2.2",
                                "port": "443",
                                "upload": 99,
                                "download": 99,
                                "hits": 3,
                                "last_seen": datetime.now(timezone.utc).isoformat(
                                    timespec="seconds"
                                ),
                            }
                        },
                    }
                }
            ),
            encoding="utf-8",
        )
        payload = self.analyze("alice")
        self.assertEqual(payload["live"][0]["host"], "a.example")
        self.assertEqual(len(payload["live"]), 1)
        self.assertEqual(payload["sites"][0]["host"], "a.example")
        self.assertEqual(len(payload["sites"]), 1)

    def test_forget_user_clears_destination_samples(self):
        state_file = self.root / "state.json"
        self.namespace["STATE_FILE"] = state_file
        state_file.write_text(
            json.dumps(
                {
                    "users": {"alice": {}, "bob": {}},
                    "destinations": {"alice": {"x": {}}, "bob": {"y": {}}},
                    "stream_bytes": {"alice:1:2": {"tx": 1, "rx": 1}, "bob:3:4": {"tx": 2, "rx": 2}},
                }
            ),
            encoding="utf-8",
        )
        self.namespace["forget_user_side_state"]("bob")
        state = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertNotIn("bob", state["destinations"])
        self.assertNotIn("bob:3:4", state["stream_bytes"])
        self.assertIn("alice", state["destinations"])
        self.assertIn("alice:1:2", state["stream_bytes"])

    def test_hysteria_config_enables_sniff_for_hostnames(self):
        config = (ROOT / "app" / "rebuild_config.py").read_text(encoding="utf-8")
        self.assertIn("sniff:", config)
        self.assertIn("enable: true", config)
        backend = (ROOT / "app" / "server.py").read_text(encoding="utf-8")
        self.assertIn("/dump/streams", backend)


class UserTrafficPanelTests(unittest.TestCase):
    def test_user_menu_opens_traffic_analysis_modal(self):
        panel = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("流量分析", panel)
        self.assertIn("api/user/traffic", panel)
        self.assertIn('id="trafficModal"', panel)
        self.assertIn("openTraffic(user.username)", panel)
        self.assertIn("#2a78d6", panel)
        self.assertIn("#d9463f", panel)
        self.assertIn('data-theme="light"', panel)
        self.assertIn('id="themeBtn"', panel)
        self.assertIn('id="i-sun"', panel)
        self.assertIn('<svg xmlns="http://www.w3.org/2000/svg"', panel)
        self.assertNotIn(".svg xmlns=", panel)
        self.assertIn('id="i-moon"', panel)
        self.assertIn('id="i-x"', panel)
        self.assertIn('href="#i-refresh"', panel)
        self.assertIn("function iconSvg", panel)
        self.assertNotIn("◐", panel)
        self.assertIn('id="users"', panel)
        self.assertIn("max-width:1440px", panel)
        self.assertIn("chart-grid", panel)
        self.assertIn("时段热力", panel)
        self.assertIn("增量趋势", panel)
        self.assertIn("按日用量", panel)
        self.assertIn("上下行结构", panel)
        self.assertIn("出口 IP", panel)
        self.assertIn("当前连接", panel)
        self.assertIn("访问站点", panel)
        self.assertIn("客户端 IP", panel)
        self.assertIn("#trafficSiteTable th:nth-child(n+4),#trafficSiteTable td:nth-child(n+4){text-align:right}", panel)
        self.assertIn("max-height:calc(100vh - 16px);overflow:auto", panel)
        self.assertIn('let liveSort={key:"total",dir:-1}', panel)
        self.assertIn('class="sortable"', panel)
        self.assertIn("bindSortHeaders", panel)
        self.assertIn('id="trafficSummary"', panel)
        self.assertIn("function relTime", panel)
        self.assertIn("weekdayName", panel)
        self.assertIn("site-bar-row", panel)
        self.assertIn("day-cols", panel)
        self.assertIn("buildTrafficSummary", panel)
        self.assertIn(".modal.traffic-modal{width:100%;height:100%", panel)
        self.assertIn("min-width:0;min-height:0", panel)
        self.assertNotIn("width:98vw", panel)
        self.assertNotIn("96vh", panel)
        self.assertIn("traffic-board", panel)
        self.assertIn("traffic-insights", panel)
        self.assertIn("trafficSessionAvg", panel)
        self.assertIn("function renderDayNight", panel)
        self.assertIn("trafficMonthExtra", panel)
        self.assertIn("function svgNode", panel)
        self.assertIn("stack-bar", panel)
        self.assertIn('data-sort="port"', panel)
        self.assertIn("首次访问", panel)
        self.assertIn("最近访问", panel)
        self.assertIn("function formatClock", panel)
        self.assertIn("function visitCell", panel)
        self.assertIn('data-sort="first_seen"', panel)
        self.assertIn('data-sort="last_active"', panel)
        self.assertIn("client-cards", panel)
        self.assertIn("function portLabel", panel)
        self.assertIn("function streamState", panel)
        self.assertIn("trafficLiveCount", panel)
        self.assertIn('data-sort="share"', panel)
        self.assertIn("作息曲线", panel)
        self.assertIn("trafficHours", panel)
        self.assertIn("站点构成", panel)
        self.assertIn("trafficMix", panel)
        self.assertIn("function renderSiteMix", panel)
        self.assertIn("工作日 / 周末", panel)
        self.assertIn("def root_host", (ROOT / "app" / "activity.py").read_text(encoding="utf-8"))
        self.assertIn("session_stats_from_logs", (ROOT / "app" / "server.py").read_text(encoding="utf-8"))
        self.assertIn("groupSitesByRoot", panel)
        self.assertIn("formatDuration", panel)
        self.assertIn(".mix-legend span{display:flex;align-items:center;gap:8px;width:100%;min-width:0}", panel)
        self.assertIn("function applyTheme", panel)
        self.assertIn('themeColor("--surface","#ffffff")', panel)
        self.assertNotIn('themeColor("--bg","#ffffff")', panel)
        self.assertIn("let mutateBusy=false", panel)
        self.assertIn("async function runMutate", panel)
        self.assertIn("if(event.repeat||mutateBusy)return", panel)
        self.assertIn('id="busyScrim"', panel)
        self.assertIn("function setBusyOverlay", panel)
        self.assertIn(".busy-scrim.open{display:flex}", panel)
        self.assertIn("正在添加用户…", panel)
        self.assertIn("function userInList", panel)
        self.assertIn("async function syncUsersQuiet", panel)
        self.assertIn("if(!userInList(username))", panel)
        self.assertIn("if(userInList(username))", panel)
        backend = (ROOT / "app" / "server.py").read_text(encoding="utf-8")
        self.assertIn("apply_hysteria=False", backend)
        self.assertIn("def schedule_apply_and_collect", backend)
        self.assertIn("BrokenPipeError, ConnectionResetError, ConnectionAbortedError", backend)
        handler = backend[
            backend.index("def handle_user_change") : backend.index("def handle_user_credentials")
        ]
        self.assertLess(
            handler.index("self.send_json(200, response)"),
            handler.index("schedule_apply_and_collect("),
        )

    def test_empty_hour_and_week_charts_keep_placeholder_without_series(self):
        panel = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("function chartEmpty", panel)
        self.assertIn('hourRoot.classList.add("empty")', panel)
        self.assertIn('root.classList.add("empty")', panel)
        hours = panel[panel.index("const hourRoot=$(\"trafficHours\")"):panel.index("function renderDayNight")]
        self.assertIn("if(!hasSeries)", hours)
        week = panel[panel.index("function renderWeekSplit"):panel.index("function renderClientCards")]
        self.assertIn("if(!hasSeries)", week)
        self.assertLess(week.index("if(!hasSeries)"), week.index("week-card"))

    def test_user_table_numeric_headers_align_right(self):
        panel = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn(".table-wrap th:nth-child(4),.table-wrap td:nth-child(4)", panel)
        self.assertIn("nth-child(7),.table-wrap td:nth-child(7){text-align:right}", panel)

    def test_tablet_collapses_traffic_insights(self):
        panel = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        block = panel[panel.index("@media(max-width:1100px)"):panel.index("@media(max-width:900px)")]
        self.assertIn(".traffic-board,.traffic-tables,.traffic-insights{grid-template-columns:1fr}", block)

    def test_narrow_user_table_keeps_monthly_total(self):
        panel = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        idx720 = panel.index("@media(max-width:720px)")
        idx560 = panel.index("@media(max-width:560px)")
        block720 = panel[idx720:idx560].split("#trafficLiveTable")[0]
        block560 = panel[idx560:panel.index("</style>")].split("#trafficLiveTable")[0]
        self.assertIn("nth-child(3)", block720)
        self.assertIn("nth-child(7)", block720)
        self.assertNotIn("nth-child(6)", block720)
        self.assertIn("nth-child(4)", block560)
        self.assertIn("nth-child(5)", block560)
        self.assertNotIn("nth-child(6)", block560)

    def test_narrow_dest_tables_hide_matching_columns(self):
        panel = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        idx720 = panel.index("@media(max-width:720px)")
        idx560 = panel.index("@media(max-width:560px)")
        block720 = panel[idx720:idx560]
        block560 = panel[idx560:panel.index("</style>")]
        self.assertIn("#trafficLiveTable th:nth-child(3)", block720)
        self.assertIn("#trafficLiveTable th:nth-child(4)", block720)
        self.assertNotIn("#trafficLiveTable th:nth-child(5)", block720)
        self.assertIn("#trafficSiteTable th:nth-child(4)", block720)
        self.assertIn("#trafficSiteTable th:nth-child(5)", block720)
        self.assertIn("#trafficLiveTable th:nth-child(5)", block560)
        self.assertIn("#trafficSiteTable th:nth-child(2)", block560)
        self.assertNotIn("#trafficSiteTable th:nth-child(6)", block560)

    def test_topbar_omits_missing_version(self):
        panel = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertNotIn('"v"+data.version', panel)
        self.assertIn("data.version", panel)
        self.assertIn("unknown", panel[panel.index("$(\"time\")"):panel.index("$(\"traffic\")")])


class ClientIpAndSortTests(unittest.TestCase):
    def setUp(self):
        self.namespace = load_backend_namespace()
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.users_file = self.root / "users.json"
        self.data_file = self.root / "data.json"
        self.state_file = self.root / "state.json"
        self.users_file.write_text(
            json.dumps({"alice": {"password": "x", "token": "t", "disabled": False}}) + "\n",
            encoding="utf-8",
        )
        self.data_file.write_text(
            json.dumps({"server": {"traffic": {"used": 1}, "ip": "203.0.113.9"}, "users": []})
            + "\n",
            encoding="utf-8",
        )
        self.namespace.update(
            {
                "USERS_FILE": self.users_file,
                "DATA_FILE": self.data_file,
                "STATE_FILE": self.state_file,
                "HISTORY_CSV": self.root / "history.csv",
            }
        )

    def tearDown(self):
        self.temporary.cleanup()

    def test_parse_hysteria_connect_json_and_console(self):
        parse = self.namespace["parse_hysteria_connect_line"]
        self.assertEqual(
            parse(
                '{"level":"info","msg":"client connected","addr":"198.51.100.10:44321","id":"alice"}'
            ),
            ("alice", "198.51.100.10:44321"),
        )
        self.assertEqual(
            parse(
                'INFO\tclient connected\t{"addr": "198.51.100.11:1000", "id": "alice", "tx": 1}'
            ),
            ("alice", "198.51.100.11:1000"),
        )
        self.assertEqual(
            parse(
                'Sep 15 11:11:27 host hysteria[5105]: 2026-09-15T11:11:27Z        INFO        client connected        {"addr": "219.144.6.152:40540", "id": "user2", "tx": 0}'
            ),
            ("user2", "219.144.6.152:40540"),
        )
        self.assertEqual(
            parse(
                'Sep 15 11:08:47 host hysteria[5105]: 2026-09-15T11:08:47Z        WARN        TCP error        {"addr": "111.21.214.117:60252", "id": "user1", "reqAddr": "edge.microsoft.com:443", "error": "read tcp4 185.255.95.88:56606->150.171.30.11:443: read: connection reset by peer"}'
            ),
            ("user1", "111.21.214.117:60252"),
        )
        self.assertEqual(
            parse(
                'INFO        client disconnected        {"addr": "219.144.6.152:40548", "id": "user2", "error": "timeout"}'
            ),
            ("user2", "219.144.6.152:40548"),
        )
        self.assertIsNone(parse("client disconnected id=alice"))

    def test_stream_client_addr_reads_addr_fields(self):
        addr = self.namespace["stream_client_addr"]
        self.assertEqual(
            addr({"addr": "198.51.100.20:5555", "req_addr": "192.0.2.1:443"}),
            "198.51.100.20:5555",
        )
        self.assertEqual(addr({"client_addr": "198.51.100.21"}), "198.51.100.21")
        self.assertEqual(addr({"req_addr": "192.0.2.1:443"}), "")

    def test_remember_client_ips_from_streams_and_logs(self):
        state: dict = {}
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.namespace["remember_client_ips"](
            state,
            [
                {
                    "auth": "alice",
                    "addr": "198.51.100.30:6000",
                    "req_addr": "192.0.2.1:443",
                }
            ],
            [
                '{"msg":"client connected","addr":"198.51.100.31:7000","id":"alice"}',
                'INFO client connected {"addr": "203.0.113.9:1", "id": "bob"}',
            ],
            now,
        )
        alice = state["client_ips"]["alice"]
        self.assertIn("198.51.100.30", alice)
        self.assertIn("198.51.100.31", alice)
        self.assertIn("203.0.113.9", state["client_ips"]["bob"])
        self.assertEqual(alice["198.51.100.30"]["port"], "6000")

    def test_remember_log_destinations_from_tcp_error_once_per_host(self):
        state: dict = {}
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        lines = [
            'Sep 15 11:08:47 host hysteria[5105]: 2026-09-15T11:08:47Z        WARN        TCP error        {"addr": "111.21.214.117:61252", "id": "alice", "reqAddr": "edge.microsoft.com:443", "error": "x"}',
            'Sep 15 11:08:47 host hysteria[5105]: 2026-09-15T11:08:47Z        WARN        TCP error        {"addr": "111.21.214.117:61252", "id": "alice", "reqAddr": "edge.microsoft.com:443", "error": "y"}',
            'WARN        TCP error        {"addr": "111.21.214.117:61252", "id": "alice", "reqAddr": "aweme.snssdk.com%28null%29:443", "error": "z"}',
            '2026-09-15T11:09:10Z        WARN        TCP error        {"addr": "219.144.6.152:40540", "id": "bob", "reqAddr": "bag.itunes.apple.com:443", "error": "t"}',
        ]
        self.namespace["remember_log_destinations"](state, lines, now)
        alice = state["destinations"]["alice"]
        self.assertEqual(alice["edge.microsoft.com"]["hits"], 1)
        self.assertEqual(alice["edge.microsoft.com"]["port"], "443")
        self.assertTrue(alice["edge.microsoft.com"]["first_seen"].startswith("2026-09-15T11:08:47"))
        self.assertTrue(alice["edge.microsoft.com"]["last_seen"].startswith("2026-09-15T11:08:47"))
        self.assertNotIn("aweme.snssdk.com%28null%29", alice)
        self.assertIn("bag.itunes.apple.com", state["destinations"]["bob"])
        later = [
            '2026-09-15T12:00:00Z        WARN        TCP error        {"addr": "111.21.214.117:61252", "id": "alice", "reqAddr": "edge.microsoft.com:443", "error": "x"}',
        ]
        self.namespace["remember_log_destinations"](state, later, now)
        self.assertTrue(state["destinations"]["alice"]["edge.microsoft.com"]["first_seen"].startswith("2026-09-15T11:08:47"))
        self.assertTrue(state["destinations"]["alice"]["edge.microsoft.com"]["last_seen"].startswith("2026-09-15T12:00:00"))
        self.assertEqual(state["destinations"]["alice"]["edge.microsoft.com"]["hits"], 2)

    def test_log_only_sites_rank_by_hits_when_bytes_are_zero(self):
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.namespace["hy2_is_off"] = lambda: True
        self.state_file.write_text(
            json.dumps(
                {
                    "destinations": {
                        "alice": {
                            "quiet.example": {
                                "ip": "",
                                "port": "443",
                                "upload": 0,
                                "download": 0,
                                "hits": 1,
                                "first_seen": now,
                                "last_seen": now,
                            },
                            "hot.example": {
                                "ip": "",
                                "port": "443",
                                "upload": 0,
                                "download": 0,
                                "hits": 9,
                                "first_seen": now,
                                "last_seen": now,
                            },
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        payload = self.namespace["user_traffic_analysis"]("alice")
        self.assertEqual([row["host"] for row in payload["sites"]], ["hot.example", "quiet.example"])
        self.assertEqual(payload["sites"][0]["first_seen"], now)
        self.assertEqual(payload["sites"][0]["last_seen"], now)

    def test_live_rows_reuse_user_client_ip_when_stream_has_none(self):
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.state_file.write_text(
            json.dumps(
                {
                    "client_ips": {
                        "alice": {"198.51.100.40": {"port": "1234", "last_seen": now}}
                    }
                }
            ),
            encoding="utf-8",
        )
        self.namespace.update(
            {
                "hy2_is_off": lambda: False,
                "load_env": lambda: {"API_SECRET": "secret", "PUBLIC_IP": "203.0.113.9"},
                "hysteria_api": lambda path, secret, **kwargs: {
                    "streams": [
                        {
                            "auth": "alice",
                            "req_addr": "192.0.2.1:443",
                            "hooked_req_addr": "a.example:443",
                            "tx": 10,
                            "rx": 20,
                            "state": "estab",
                        }
                    ]
                },
            }
        )
        payload = self.namespace["user_traffic_analysis"]("alice")
        self.assertEqual(payload["live"][0]["client"], "198.51.100.40")
        self.assertEqual(payload["live"][0]["client_port"], "1234")

    def test_traffic_analysis_exposes_client_ips_and_live_client(self):
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.state_file.write_text(
            json.dumps(
                {
                    "client_ips": {
                        "alice": {
                            "198.51.100.40": {
                                "port": "1234",
                                "last_seen": now,
                            }
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        self.namespace.update(
            {
                "hy2_is_off": lambda: False,
                "load_env": lambda: {"API_SECRET": "secret", "PUBLIC_IP": "203.0.113.9"},
                "hysteria_api": lambda path, secret, **kwargs: {
                    "streams": [
                        {
                            "auth": "alice",
                            "addr": "198.51.100.40:1234",
                            "req_addr": "192.0.2.1:443",
                            "hooked_req_addr": "a.example:443",
                            "tx": 10,
                            "rx": 20,
                            "state": "estab",
                        }
                    ]
                },
            }
        )
        payload = self.namespace["user_traffic_analysis"]("alice")
        self.assertEqual(payload["client_ips"][0]["ip"], "198.51.100.40")
        self.assertEqual(payload["live"][0]["client"], "198.51.100.40")
        self.assertEqual(payload["live"][0]["client_port"], "1234")

    def test_forget_user_clears_client_ips(self):
        self.state_file.write_text(
            json.dumps(
                {
                    "users": {"alice": {}, "bob": {}},
                    "client_ips": {
                        "alice": {"1.1.1.1": {"port": "1", "last_seen": "x"}},
                        "bob": {"2.2.2.2": {"port": "2", "last_seen": "x"}},
                    },
                }
            ),
            encoding="utf-8",
        )
        self.namespace["forget_user_side_state"]("bob")
        state = json.loads(self.state_file.read_text(encoding="utf-8"))
        self.assertNotIn("bob", state["client_ips"])
        self.assertIn("alice", state["client_ips"])

    def test_ip_location_formatting_and_non_global_classification(self):
        fmt = self.namespace["format_ip_location"]
        self.assertEqual(
            fmt("CN", "中国", "陕西", "西安", "雁塔区", "CNC Group CHINA169 Shannxi Province"),
            "🇨🇳 中国 陕西 西安 雁塔区 · 联通 · 家宽",
        )
        self.assertEqual(
            fmt("CN", "中国", "浙江", "杭州", "", "China Telecom", mobile=True),
            "🇨🇳 中国 浙江 杭州 · 电信 · 蜂窝",
        )
        # 省市同名或国家城市同名时自动去重，机房/云厂商自动标注
        self.assertEqual(
            fmt("SG", "新加坡", "新加坡", "新加坡", "", "Amazon.com, Inc.", hosting=True),
            "🇸🇬 新加坡 · AWS · 机房",
        )
        # 生僻英文 ISP 不拼接，保持界面干净
        self.assertEqual(
            fmt("JP", "日本", "东京", "东京", "", "Some Random Local Transit Ltd"),
            "🇯🇵 日本 东京",
        )
        classify = self.namespace["classify_non_global_ip"]
        self.assertEqual(classify("127.0.0.1"), "本机回环")
        self.assertEqual(classify("192.168.1.10"), "局域网")
        self.assertEqual(classify("198.51.100.40"), "")
        self.assertIsNone(classify("113.200.174.49"))

    def test_cn_ip_detail_overrides_overseas_province_and_city(self):
        """国内 IP 优先采信国内库的省/市/区与运营商，避免海外库按 RIR 标错省市。"""
        fake_batch_payload = json.dumps(
            [
                {
                    "status": "success",
                    "query": "36.113.181.237",
                    "country": "中国",
                    "countryCode": "CN",
                    "regionName": "浙江",
                    "city": "杭州",
                    "district": "",
                    "isp": "China Telecom",
                    "mobile": True,
                    "hosting": False,
                }
            ]
        ).encode("utf-8")

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return fake_batch_payload

        orig_urlopen = self.namespace["urllib"].request.urlopen
        orig_detail = self.namespace["fetch_cn_ip_detail"]
        try:
            self.namespace["urllib"].request.urlopen = lambda req, timeout=2.5: FakeResp()
            self.namespace["fetch_cn_ip_detail"] = lambda ip, timeout=1.5: {
                "region": "江苏",
                "city": "南京",
                "district": "",
                "isp": "电信",
            }
            resolved = self.namespace["fetch_ip_locations_batch"](["36.113.181.237"])
        finally:
            self.namespace["urllib"].request.urlopen = orig_urlopen
            self.namespace["fetch_cn_ip_detail"] = orig_detail

        self.assertEqual(
            resolved["36.113.181.237"],
            "🇨🇳 中国 江苏 南京 · 电信 · 蜂窝",
        )

    def test_subscription_client_parsing_recording_and_exposure(self):
        parse = self.namespace["parse_subscription_client"]
        self.assertEqual(parse("ClashMetaForAndroid/2.11.5.Meta"), ("ClashMetaForAndroid", "Android 手机"))
        self.assertEqual(parse("Shadowrocket/2400 CFNetwork/1496"), ("Shadowrocket", "iOS 设备"))
        self.assertEqual(parse("clash-verge/v2.2.0 (Macintosh; Mac OS X)"), ("Clash Verge", "macOS 电脑"))
        self.assertEqual(parse("clash-verge/v2.2.0"), ("Clash Verge", "电脑端"))
        self.assertEqual(parse("v2rayNG/1.9.10"), ("v2rayNG", "Android 手机"))

        sub_file = self.root / "sub-clients.json"
        self.namespace["SUB_CLIENTS_FILE"] = sub_file
        self.namespace["record_subscription_client"]("alice", "ClashMetaForAndroid/2.11.5.Meta", "198.51.100.40")
        self.namespace["record_subscription_client"]("alice", "Shadowrocket/2400 CFNetwork/1496", "198.51.100.41")

        self.namespace["hy2_is_off"] = lambda: True
        payload = self.namespace["user_traffic_analysis"]("alice")
        clients = [(row["client"], row["platform"]) for row in payload["sub_clients"]]
        self.assertEqual(clients, [("Shadowrocket", "iOS 设备"), ("ClashMetaForAndroid", "Android 手机")])

        # 删用户时同步清理订阅客户端记录
        self.namespace["forget_user_side_state"]("alice")
        self.assertEqual(self.namespace["subscription_clients_for_user"]("alice"), [])

        panel = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("trafficSubClients", panel)
        self.assertIn("renderSubClients", panel)
        self.assertIn("SUB_CLIENTS_PREVIEW=3", panel)
        self.assertIn("查看全部 (", panel)

    def test_device_limits_subscription_and_online_enforcement(self):
        parse_limit = self.namespace["parse_device_limit"]
        self.assertEqual(parse_limit(""), 0)
        self.assertEqual(parse_limit(None), 0)
        self.assertEqual(parse_limit("0"), 0)
        self.assertEqual(parse_limit("3"), 3)
        for bad in (-1, 100, "abc", True):
            with self.assertRaises(ValueError):
                parse_limit(bad)

        sub_file = self.root / "sub-clients-limit.json"
        self.namespace["SUB_CLIENTS_FILE"] = sub_file
        check_sub = self.namespace["check_subscription_device_limit"]
        record_sub = self.namespace["record_subscription_client"]
        reset_sub = self.namespace["reset_subscription_clients"]

        info = {"max_sub_devices": 2, "max_online_devices": 2}
        # 第 1、2 台新设备放行（即使两台都装 Clash Verge，只要在不同网段就分开计数）
        self.assertIsNone(check_sub("alice", info, "clash-verge/v2.2.0", "113.200.174.49"))
        record_sub("alice", "clash-verge/v2.2.0", "113.200.174.49")
        self.assertIsNone(check_sub("alice", info, "clash-verge/v2.2.0", "36.113.181.237"))
        record_sub("alice", "clash-verge/v2.2.0", "36.113.181.237")
        # 同一网段内（如 CGNAT 末段漂移）的同款客户端更新订阅放行
        self.assertIsNone(check_sub("alice", info, "clash-verge/v2.2.1", "113.200.174.112"))
        # 第 3 台新网段的同款 Clash Verge 也会被拒绝
        blocked_same_app = check_sub("alice", info, "clash-verge/v2.2.0", "223.160.174.58")
        self.assertIsNotNone(blocked_same_app)
        self.assertIn("2 台", blocked_same_app)
        # 重置后允许重新导入
        reset_sub("alice")
        self.assertIsNone(check_sub("alice", info, "clash-verge/v2.2.0", "223.160.174.58"))

        # X-HWID 硬件指纹：同一设备跨完全不同 IP 依然放行，同 Wi-Fi 下不同 HWID 严格拦截
        reset_sub("alice")
        one_limit = {"max_sub_devices": 1}
        hdr_a = {"X-HWID": "dev-aaa-111", "X-Device-OS": "macOS", "X-Device-Model": "MacBook Pro"}
        hdr_b = {"X-HWID": "dev-bbb-222", "X-Device-OS": "macOS", "X-Device-Model": "MacBook Air"}
        self.assertIsNone(check_sub("alice", one_limit, "FlClash/0.8", "113.200.174.49", headers=hdr_a))
        record_sub("alice", "FlClash/0.8", "113.200.174.49", headers=hdr_a)
        # 同一 HWID 换到完全不同城市/网段依然放行
        self.assertIsNone(check_sub("alice", one_limit, "FlClash/0.8", "36.113.181.237", headers=hdr_a))
        # 同一 Wi-Fi IP 下的另一台 HWID 设备被拒绝
        self.assertIsNotNone(check_sub("alice", one_limit, "FlClash/0.8", "113.200.174.49", headers=hdr_b))
        saved_clients = self.namespace["subscription_clients_for_user"]("alice")
        self.assertEqual(saved_clients[0]["platform"], "macOS · MacBook Pro")

        # 一键全部重置已导入设备
        record_sub("bob", "v2rayNG/1.9.10", "198.51.100.88")
        cleared = self.namespace["reset_all_subscription_clients"]()
        self.assertEqual(cleared, 2)
        self.assertEqual(self.namespace["subscription_clients_for_user"]("alice"), [])
        self.assertEqual(self.namespace["subscription_clients_for_user"]("bob"), [])
        panel = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="resetAllSubBtn"', panel)
        self.assertIn("api/sub-clients/reset-all", panel)

        # 方案 B：同时在线设备需持续超限（防抖确认）才踢下线并携带明细通知
        kicked: list[list[str]] = []
        notify_calls: list[tuple[str, str, str, str]] = []
        orig_kick = self.namespace["kick_users"]
        orig_notify = self.namespace["notify_event"]
        self.namespace["_ONLINE_OVER_LIMIT_STATE"].clear()
        try:
            self.namespace["kick_users"] = lambda names, secret: kicked.append(list(names)) or len(names)
            self.namespace["notify_event"] = lambda event_type, dedup_key, title, body: (
                notify_calls.append((event_type, dedup_key, title, body)) or True
            )
            users = {
                "alice": {"max_online_devices": 2, "disabled": False},
                "bob": {"max_online_devices": 2, "disabled": False},
                "carol": {"max_online_devices": 0, "disabled": False},
                "dave": {"max_online_devices": 1, "disabled": True},
            }
            online = {"alice": 3, "bob": 2, "carol": 5, "dave": 2}
            # 切网/端口跳跃引起的短时重叠（前两次）不踢人、不告警
            self.assertEqual(
                self.namespace["enforce_online_device_limits"](users, online, "secret", now=100.0),
                [],
            )
            self.assertEqual(
                self.namespace["enforce_online_device_limits"](users, online, "secret", now=115.0),
                [],
            )
            self.assertEqual(kicked, [])
            # 恢复到上限内后清除累计，避免偶发毛刺累加
            self.assertEqual(
                self.namespace["enforce_online_device_limits"](
                    users, {"alice": 2, "bob": 2, "carol": 5, "dave": 2}, "secret", now=130.0
                ),
                [],
            )
            # 连续超限但未满 40 秒仍不踢人
            for ts in (145.0, 160.0, 175.0):
                self.assertEqual(
                    self.namespace["enforce_online_device_limits"](users, online, "secret", now=ts),
                    [],
                )
            # 持续超限满 40 秒且命中至少 3 次才踢人并告警
            over = self.namespace["enforce_online_device_limits"](users, online, "secret", now=190.0)
            self.assertEqual(over, ["alice"])
            self.assertEqual(kicked, [["alice"]])
            self.assertEqual(len(notify_calls), 1)
            self.assertIn("当前 3 个在线 IP / 上限 2", notify_calls[0][3])
            # 踢完后重置状态，单次后续检测不会立刻重踢
            self.assertEqual(
                self.namespace["enforce_online_device_limits"](users, online, "secret", now=205.0),
                [],
            )
            # 间隔过久（>90s）的孤立采样自动重置，不累计误杀
            self.namespace["_ONLINE_OVER_LIMIT_STATE"].clear()
            self.assertEqual(
                self.namespace["enforce_online_device_limits"](users, online, "secret", now=300.0),
                [],
            )
            self.assertEqual(
                self.namespace["enforce_online_device_limits"](users, online, "secret", now=500.0),
                [],
            )
            self.assertEqual(kicked, [["alice"]])
        finally:
            self.namespace["kick_users"] = orig_kick
            self.namespace["notify_event"] = orig_notify
            self.namespace["_ONLINE_OVER_LIMIT_STATE"].clear()

        panel = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="limitModal"', panel)
        self.assertIn("api/user/limits", panel)
        self.assertIn("设备限制", panel)
        self.assertIn("online_connections", panel)
        self.assertIn("个在线 IP", panel)

    def test_kick_users_case_folding_and_unique_online_ip_counting(self):
        # Hysteria 2 userpass 会把用户名转小写，POST /kick 须同时提交原名与小写名
        calls: list[tuple[str, Any]] = []
        orig_api = self.namespace["hysteria_api"]
        try:
            self.namespace["hysteria_api"] = lambda path, secret, **kw: (
                calls.append((path, kw.get("body"))) or {}
            )
            count = self.namespace["kick_users"](["Liu", "alice"], "secret")
        finally:
            self.namespace["hysteria_api"] = orig_api

        self.assertEqual(count, 2)
        self.assertEqual(calls, [("/kick", ["Liu", "liu", "alice"])])

        # 同一公网 IP 的多条 QUIC 连接（如长连接残留/端口跳跃）按 1 个在线 IP 统计
        users = {
            "Liu": {"max_online_devices": 2, "disabled": False},
            "alice": {"max_online_devices": 2, "disabled": False},
        }
        sessions: dict[str, dict[str, tuple[str, float]]] = {}
        update_sessions = self.namespace["update_active_sessions"]
        resolve_online = self.namespace["resolve_online_devices"]

        batch_same_ip = [
            '2026-11-29T08:30:00Z INFO client connected {"addr": "113.132.199.208:60001", "id": "liu", "tx": 0}',
            '2026-11-29T08:35:00Z INFO client connected {"addr": "113.132.199.208:60002", "id": "liu", "tx": 0}',
            '2026-11-29T08:40:00Z INFO client connected {"addr": "113.132.199.208:60003", "id": "liu", "tx": 0}',
            '2026-11-29T08:45:00Z INFO client connected {"addr": "113.132.199.208:60004", "id": "liu", "tx": 0}',
            '2026-11-29T08:50:00Z WARN TCP error {"addr": "113.132.199.208:60005", "id": "liu", "reqAddr": "chatgpt.com:443", "error": "EOF"}',
            '2026-11-29T08:55:00Z WARN TCP error {"addr": "113.132.199.208:60006", "id": "liu", "reqAddr": "wss100-normal.doubao.com:443", "error": "reset"}',
        ]
        update_sessions(sessions, batch_same_ip, users)
        devices, conns, ips = resolve_online(users, {"liu": 6}, sessions)
        self.assertEqual(devices["Liu"], 1)
        self.assertEqual(conns["Liu"], 6)
        self.assertEqual(ips["Liu"], ["113.132.199.208"])

        # 新增第 2、第 3 个公网 IP 时准确递增，断开其中一个 IP 后正确回落
        update_sessions(
            sessions,
            ['2026-11-29T09:00:00Z INFO client connected {"addr": "111.21.214.73:45100", "id": "liu", "tx": 0}'],
            users,
        )
        devices, conns, ips = resolve_online(users, {"liu": 7}, sessions)
        self.assertEqual(devices["Liu"], 2)
        self.assertEqual(conns["Liu"], 7)

        update_sessions(
            sessions,
            ['2026-11-29T09:01:00Z INFO client connected {"addr": "36.113.181.237:51000", "id": "liu", "tx": 0}'],
            users,
        )
        devices, conns, ips = resolve_online(users, {"liu": 8}, sessions)
        self.assertEqual(devices["Liu"], 3)

        update_sessions(
            sessions,
            ['2026-11-29T09:02:00Z INFO client disconnected {"addr": "111.21.214.73:45100", "id": "liu"}'],
            users,
        )
        devices, conns, ips = resolve_online(users, {"liu": 7}, sessions)
        self.assertEqual(devices["Liu"], 2)
        self.assertEqual(ips["Liu"], ["113.132.199.208", "36.113.181.237"])

        # /online 归零时清除会话并显示离线；有连接但暂无日志时回退至少 1
        devices, conns, ips = resolve_online(users, {"alice": 2}, sessions)
        self.assertEqual(devices["Liu"], 0)
        self.assertEqual(conns["Liu"], 0)
        self.assertNotIn("Liu", sessions)
        self.assertEqual(devices["alice"], 1)
        self.assertEqual(conns["alice"], 2)

    def test_cached_connect_log_lines_avoids_repeated_journalctl(self):
        calls = []
        orig = self.namespace["hysteria_connect_log_lines"]
        try:
            self.namespace["_LOG_CACHE_AT"] = 0.0
            self.namespace["_LOG_CACHE_LINES"] = []
            self.namespace["hysteria_connect_log_lines"] = lambda: (calls.append(1) or ["line-a"])
            first = self.namespace["cached_connect_log_lines"](max_age=15.0)
            second = self.namespace["cached_connect_log_lines"](max_age=15.0)
        finally:
            self.namespace["hysteria_connect_log_lines"] = orig
        self.assertEqual(first, ["line-a"])
        self.assertEqual(second, ["line-a"])
        self.assertEqual(len(calls), 1)

    def test_cached_ip_location_and_main_table_filters(self):
        self.namespace["_IP_GEO_CACHE"].clear()
        self.assertEqual(self.namespace["cached_ip_location"]("192.168.1.9"), "局域网")
        self.assertEqual(self.namespace["cached_ip_location"]("113.200.174.49"), "")
        self.namespace["_IP_GEO_CACHE"]["113.200.174.49"] = (
            "🇨🇳 中国 陕西 西安 · 联通 · 家宽",
            self.namespace["time"].time(),
        )
        self.assertEqual(
            self.namespace["cached_ip_location"]("113.200.174.49"),
            "🇨🇳 中国 陕西 西安 · 联通 · 家宽",
        )
        panel = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="userSearch"', panel)
        self.assertIn('id="userOnlineOnly"', panel)
        self.assertIn("user.client_location", panel)

    def test_notification_config_dispatch_and_cooldown(self):
        norm = self.namespace["normalize_notify_config"]
        with self.assertRaises(ValueError):
            norm({"bark_url": "ftp://bad.example/key"})
        with self.assertRaises(ValueError):
            norm({"telegram_bot_token": "123:abc", "telegram_chat_id": ""})

        # Bark 示例链接自动归一化为 https://api.day.app/<key>
        self.assertEqual(
            self.namespace["_normalize_bark_endpoint"](
                "https://api.day.app/MyKey123/这里可以自定义推送内容"
            ),
            "https://api.day.app/MyKey123",
        )

        self.namespace["NOTIFY_FILE"] = self.root / "notify.json"
        saved = self.namespace["save_notify_config"](
            {
                "enabled": True,
                "bark_url": "https://api.day.app/MyKey123/",
                "telegram_bot_token": "123:abc",
                "telegram_chat_id": "999",
                "webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/xyz",
                "events": {"device_limit": True, "traffic_quota": False, "backup_error": True},
            }
        )
        self.assertEqual(saved["bark_url"], "https://api.day.app/MyKey123/")
        self.assertFalse(saved["events"]["traffic_quota"])

        posted: list[tuple[str, dict]] = []
        orig_post = self.namespace["_post_notify_json"]
        try:
            self.namespace["_post_notify_json"] = lambda url, payload, timeout=5.0: posted.append(
                (url, payload)
            )
            sent = self.namespace["dispatch_notification"](
                saved, "测试标题", "测试内容", raise_on_error=True
            )
        finally:
            self.namespace["_post_notify_json"] = orig_post

        self.assertEqual(sent, ["Bark", "Telegram", "Webhook"])
        self.assertEqual(posted[0][0], "https://api.day.app/MyKey123")
        self.assertEqual(posted[0][1]["title"], "测试标题")
        self.assertIn("api.telegram.org/bot123:abc/sendMessage", posted[1][0])
        self.assertEqual(posted[2][1]["msg_type"], "text")

        # 冷却期内重复告警不会重复触发，且关闭的事件不会触发
        self.namespace["_NOTIFY_LAST_SENT"].clear()
        orig_dispatch = self.namespace["dispatch_notification"]
        try:
            self.namespace["dispatch_notification"] = lambda *a, **kw: ["Bark"]
            self.assertFalse(self.namespace["notify_event"]("traffic_quota", "q1", "t", "b"))
            self.assertTrue(self.namespace["notify_event"]("device_limit", "k1", "t", "b", cooldown=60.0))
            self.assertFalse(self.namespace["notify_event"]("device_limit", "k1", "t", "b", cooldown=60.0))
        finally:
            self.namespace["dispatch_notification"] = orig_dispatch

        panel = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="notifyModal"', panel)
        self.assertIn('id="notifyBtn"', panel)
        self.assertIn("api/notify/save", panel)
        self.assertIn("api/notify/test", panel)

    def test_per_user_monthly_traffic_quota_and_auto_restore(self):
        parse_gb = self.namespace["parse_monthly_gb_limit"]
        self.assertEqual(parse_gb(""), 0)
        self.assertEqual(parse_gb("50"), 50)
        self.assertEqual(parse_gb("12.5"), 12.5)
        for bad in (-1, 100001, "abc", True, float("inf")):
            with self.assertRaises(ValueError):
                parse_gb(bad)

        users = {
            "alice": {"max_monthly_gb": 10, "disabled": False},
            "bob": {"max_monthly_gb": 10, "disabled": False},
            "carol": {"max_monthly_gb": 10, "disabled": True, "quota_disabled": True},
            "dave": {"max_monthly_gb": 10, "disabled": True, "quota_disabled": False},
        }
        output_users = [
            {"username": "alice", "total": 10_500_000_000},  # 超额 -> 自动禁用
            {"username": "bob", "total": 5_000_000_000},     # 未超额
            {"username": "carol", "total": 0},               # 次月清零 -> 自动恢复
            {"username": "dave", "total": 0},                # 手动禁用 -> 不恢复
        ]
        exceeded, restore = self.namespace["evaluate_user_traffic_quotas"](users, output_users)
        self.assertEqual(exceeded, [("alice", 10)])
        self.assertEqual(restore, ["carol"])

        panel = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="limitTrafficInput"', panel)
        self.assertIn("max_monthly_gb", panel)

    def test_browser_subscription_request_returns_guide_without_consuming_slot(self):
        is_browser = self.namespace["is_browser_subscription_request"]
        self.assertTrue(
            is_browser(
                {
                    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Chrome/130.0.0.0",
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Sec-Fetch-Dest": "document",
                    "Sec-Fetch-Mode": "navigate",
                }
            )
        )
        self.assertTrue(is_browser({"User-Agent": "Mozilla/5.0 MicroMessenger/8.0.50"}))
        self.assertTrue(is_browser({"User-Agent": "TelegramBot (like TwitterBot)"}))
        # 代理客户端和 curl 必须识别为非浏览器（哪怕误带 Accept: text/html）
        self.assertFalse(is_browser({"User-Agent": "clash-verge/v2.2.0", "Accept": "*/*"}))
        self.assertFalse(is_browser({"User-Agent": "Shadowrocket/2400 CFNetwork/1496"}))
        self.assertFalse(is_browser({"User-Agent": "v2rayNG/1.9.10"}))
        self.assertFalse(is_browser({"User-Agent": "sing-box 1.11.0"}))
        self.assertFalse(is_browser({"User-Agent": "curl/8.7.1"}))
        self.assertFalse(
            is_browser(
                {
                    "User-Agent": "ClashMetaForAndroid/2.11.5.Meta",
                    "Accept": "text/html,*/*",
                }
            )
        )
        self.assertFalse(is_browser({}))

        guide_html = self.namespace["subscription_browser_guide_html"]().decode("utf-8")
        self.assertIn("请使用代理客户端导入订阅", guide_html)
        self.assertIn("复制订阅链接", guide_html)

        # 通过 stub handler 实测浏览器请求：返回 200 HTML 引导页，不下发配置，也不写入已导入设备
        import io

        sub_file = self.root / "sub-browser-guard.json"
        self.namespace["SUB_CLIENTS_FILE"] = sub_file
        self.namespace["load_users"] = lambda: {
            "alice": {
                "password": "secret-password-123",
                "token": "tok-browser-test",
                "disabled": False,
                "max_sub_devices": 1,
            }
        }
        notify_calls: list[tuple] = []
        orig_notify = self.namespace["notify_event"]

        class StubHandler:
            command = "GET"
            path = "/s/tok-browser-test"
            client_address = ("198.51.100.77", 54321)

            def __init__(self):
                self.headers = {
                    "User-Agent": "Mozilla/5.0 Safari/605.1.15",
                    "Accept": "text/html,application/xhtml+xml",
                    "Sec-Fetch-Mode": "navigate",
                }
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

        stub = StubHandler()
        try:
            self.namespace["notify_event"] = lambda *a, **kw: notify_calls.append(a) or True
            self.namespace["Handler"].send_subscription(stub, "tok-browser-test")
        finally:
            self.namespace["notify_event"] = orig_notify

        body_text = stub.wfile.getvalue().decode("utf-8")
        self.assertEqual(stub.status, 200)
        self.assertIn("text/html", stub.sent_headers.get("content-type", ""))
        self.assertIn("请使用代理客户端导入订阅", body_text)
        self.assertNotIn("secret-password-123", body_text)
        self.assertEqual(self.namespace["subscription_clients_for_user"]("alice"), [])
        browser_rows = self.namespace["subscription_clients_for_user"](
            "alice", include_browser=True
        )
        self.assertEqual(len(browser_rows), 1)
        self.assertTrue(browser_rows[0]["browser"])
        self.assertEqual(browser_rows[0]["client"], "浏览器")
        self.assertEqual(notify_calls, [])

        # 浏览器/聊天预览记录在设备限额校验与数量统计时不计入，但在面板展示中保留
        sub_file.write_text(
            json.dumps(
                {
                    "alice": [
                        {
                            "client": "浏览器",
                            "platform": "",
                            "ua": "Mozilla/5.0 (Macintosh; Intel Mac OS X) Chrome/130.0",
                            "ip": "198.51.100.10",
                            "net": "198.51.100.0/24",
                            "last_seen": "2026-11-29T00:00:00",
                        },
                        {
                            "client": "MicroMessenger",
                            "platform": "",
                            "ua": "Mozilla/5.0 MicroMessenger/8.0.50",
                            "ip": "198.51.100.11",
                            "net": "198.51.100.0/24",
                            "last_seen": "2026-11-29T00:01:00",
                        },
                        {
                            "client": "Clash Verge",
                            "platform": "电脑端",
                            "ua": "clash-verge/v2.2.0",
                            "ip": "198.51.100.12",
                            "net": "198.51.100.0/24",
                            "last_seen": "2026-11-29T00:02:00",
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )
        filtered = self.namespace["subscription_clients_for_user"]("alice")
        self.assertEqual([row["client"] for row in filtered], ["Clash Verge"])
        all_rows = self.namespace["subscription_clients_for_user"](
            "alice", include_browser=True
        )
        self.assertEqual(
            [(row["client"], row["browser"]) for row in all_rows],
            [("浏览器", True), ("MicroMessenger", True), ("Clash Verge", False)],
        )
        self.assertIsNone(
            self.namespace["check_subscription_device_limit"](
                "alice", {"max_sub_devices": 2}, "Shadowrocket/2400", "198.51.100.88"
            )
        )
        index_html = (ROOT / "web/index.html").read_text(encoding="utf-8")
        self.assertIn(".sub-pill.browser", index_html)
        self.assertIn(".sub-pill.blocked", index_html)
        self.assertIn("导入成功：", index_html)
        self.assertIn("导入失败 / 未下发：", index_html)
        self.assertIn("浏览器访问（未下发配置，不占名额）", index_html)

        # 超限被拒与禁用被拒记录为 blocked（不占名额，仅 include_all=True 展示），且重新成功后替掉旧失败记录
        sub_file.unlink(missing_ok=True)
        self.namespace["load_env"] = lambda: {
            "PUBLIC_IP": "203.0.113.9",
            "HY2_PORT": "443",
            "DOMAIN": "example.com",
            "COUNTRY_CODE": "US",
            "OBFS_ENABLED": "false",
        }
        self.namespace["hy2_is_off"] = lambda: True
        limit_users = {
            "alice": {
                "password": "secret-password-123",
                "token": "tok-browser-test",
                "disabled": False,
                "max_sub_devices": 1,
            }
        }
        self.namespace["load_users"] = lambda: limit_users
        ok_stub = StubHandler()
        ok_stub.headers = {"User-Agent": "clash-verge/v2.2.0"}
        ok_stub.client_address = ("198.51.100.21", 50001)
        self.namespace["Handler"].send_subscription(ok_stub, "tok-browser-test")
        self.assertEqual(ok_stub.status, 200)

        blocked_stub = StubHandler()
        blocked_stub.headers = {"User-Agent": "Shadowrocket/2400"}
        blocked_stub.client_address = ("198.51.100.22", 50002)
        try:
            self.namespace["notify_event"] = lambda *a, **kw: notify_calls.append(a) or True
            self.namespace["Handler"].send_subscription(blocked_stub, "tok-browser-test")
        finally:
            self.namespace["notify_event"] = orig_notify
        self.assertEqual(blocked_stub.status, 403)

        # 占名额列表仍只有 1 台成功设备
        quota_list = self.namespace["subscription_clients_for_user"]("alice")
        self.assertEqual([(r["client"], r["status"]) for r in quota_list], [("Clash Verge", "ok")])

        # 禁用账号尝试拉取也记录为 blocked
        limit_users["alice"]["disabled"] = True
        disabled_stub = StubHandler()
        disabled_stub.headers = {"User-Agent": "v2rayNG/1.9.10"}
        disabled_stub.client_address = ("198.51.100.23", 50003)
        self.namespace["Handler"].send_subscription(disabled_stub, "tok-browser-test")
        self.assertEqual(disabled_stub.status, 403)

        all_items = self.namespace["subscription_clients_for_user"]("alice", include_all=True)
        by_client = {r["client"]: (r["status"], r["reason"]) for r in all_items}
        self.assertEqual(by_client["Clash Verge"], ("ok", ""))
        self.assertEqual(by_client["Shadowrocket"], ("blocked", "超限被拒"))
        self.assertEqual(by_client["v2rayNG"], ("blocked", "账号已禁用"))

        # 恢复并放宽上限后，Shadowrocket 再次拉取成功，旧的 blocked 自动被 ok 覆盖
        limit_users["alice"]["disabled"] = False
        limit_users["alice"]["max_sub_devices"] = 2
        retry_stub = StubHandler()
        retry_stub.headers = {"User-Agent": "Shadowrocket/2400"}
        retry_stub.client_address = ("198.51.100.22", 50004)
        self.namespace["Handler"].send_subscription(retry_stub, "tok-browser-test")
        self.assertEqual(retry_stub.status, 200)
        all_after = self.namespace["subscription_clients_for_user"]("alice", include_all=True)
        sr_rows = [r for r in all_after if r["client"] == "Shadowrocket"]
        self.assertEqual(len(sr_rows), 1)
        self.assertEqual(sr_rows[0]["status"], "ok")

    def test_lookup_ip_locations_batches_caches_and_exposes_in_traffic_analysis(self):
        self.namespace["_IP_GEO_CACHE"].clear()
        calls: list[list[str]] = []

        def fake_batch(ips, timeout=2.5):
            calls.append(list(ips))
            mapping = {
                "52.65.13.88": "🇦🇺 澳大利亚 悉尼 · Amazon",
                "113.200.174.49": "🇨🇳 中国 陕西 西安 · 中国电信",
            }
            return {ip: mapping[ip] for ip in ips if ip in mapping}

        self.namespace["fetch_ip_locations_batch"] = fake_batch
        self.namespace["fetch_ip_location_fallback"] = lambda ip, timeout=2.0: ""

        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.data_file.write_text(
            json.dumps(
                {
                    "server": {"ip": "52.65.13.88", "traffic": {"used": 1000}},
                    "users": [{"username": "alice", "upload": 0, "download": 0, "total": 0}],
                }
            ),
            encoding="utf-8",
        )
        self.state_file.write_text(
            json.dumps(
                {
                    "client_ips": {
                        "alice": {
                            "113.200.174.49": {"port": "11014", "last_seen": now},
                            "192.168.1.2": {"port": "9000", "last_seen": now},
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        self.namespace.update(
            {
                "hy2_is_off": lambda: True,
                "load_env": lambda: {"API_SECRET": "secret", "PUBLIC_IP": "52.65.13.88"},
            }
        )

        payload = self.namespace["user_traffic_analysis"]("alice")
        self.assertEqual(payload["egress_location"], "🇦🇺 澳大利亚 悉尼 · Amazon")
        by_ip = {item["ip"]: item.get("location", "") for item in payload["client_ips"]}
        self.assertEqual(by_ip["113.200.174.49"], "🇨🇳 中国 陕西 西安 · 中国电信")
        self.assertEqual(by_ip["192.168.1.2"], "局域网")
        # 局域网 IP 不应发起外网批量请求
        self.assertEqual(len(calls), 1)
        self.assertEqual(sorted(calls[0]), ["113.200.174.49", "52.65.13.88"])

        # 第二次调用命中内存缓存，不再触发批量请求
        payload2 = self.namespace["user_traffic_analysis"]("alice")
        self.assertEqual(payload2["egress_location"], "🇦🇺 澳大利亚 悉尼 · Amazon")
        self.assertEqual(len(calls), 1)

    def test_panel_renders_egress_and_client_ip_locations(self):
        panel = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("data.egress_location", panel)
        self.assertIn("item.location", panel)
        self.assertIn('className:"loc"', panel)

    def test_hour_profile_keeps_bars_aligned_above_fixed_axis_labels(self):
        panel = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn(".hour-col .bar-wrap{", panel)
        self.assertIn(".hour-col .lbl{height:18px;line-height:18px;", panel)
        self.assertIn('className:"bar-wrap"', panel)

    def test_traffic_insights_uses_equal_minmax_columns(self):
        panel = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn(".traffic-insights{display:grid;grid-template-columns:repeat(3,minmax(0,1fr))", panel)
        self.assertIn(".week-split{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))", panel)
        self.assertIn(".stat-pair{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))", panel)


class UsernameCaseFoldTests(unittest.TestCase):
    def setUp(self):
        self.namespace = load_backend_namespace()

    def test_traffic_key_ignores_case_when_username_unique(self):
        traffic = {"jp-lsq": {"tx": 10, "rx": 20}}
        users = {"JP-LSQ": {}}
        self.assertEqual(
            {"tx": 10, "rx": 20},
            self.namespace["mapping_get_ci"](traffic, "JP-LSQ", users),
        )

    def test_does_not_steal_when_both_cases_registered(self):
        traffic = {"jp-lsq": {"tx": 10, "rx": 20}}
        users = {"JP-LSQ": {}, "jp-lsq": {}}
        self.assertIsNone(self.namespace["mapping_get_ci"](traffic, "JP-LSQ", users))
        self.assertEqual(
            {"tx": 10, "rx": 20},
            self.namespace["mapping_get_ci"](traffic, "jp-lsq", users),
        )

    def test_canonical_maps_log_id_to_registered_name(self):
        users = {"JP-LSQ": {}}
        self.assertEqual(
            "JP-LSQ",
            self.namespace["canonical_username"]("jp-lsq", users),
        )


if __name__ == "__main__":
    unittest.main()

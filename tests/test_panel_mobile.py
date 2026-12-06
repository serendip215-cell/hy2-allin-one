import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PANEL = ROOT / "web" / "index.html"


def panel_html() -> str:
    return PANEL.read_text(encoding="utf-8")


def media_block(html: str, query: str) -> str:
    marker = f"@media({query}){{"
    blocks = []
    pos = 0
    while True:
        idx = html.find(marker, pos)
        if idx == -1:
            break
        start = idx + len(marker)
        depth = 1
        i = start
        while i < len(html) and depth > 0:
            if html[i] == "{":
                depth += 1
            elif html[i] == "}":
                depth -= 1
            i += 1
        blocks.append(html[start : i - 1])
        pos = i
    if not blocks:
        raise ValueError(f"media block not found: {query}")
    return "\n".join(blocks)


class MobileViewportAndSafeAreaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = panel_html()

    def test_viewport_fit_cover(self):
        self.assertIn(
            '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">',
            self.html,
        )

    def test_safe_area_inset_used(self):
        self.assertIn("env(safe-area-inset-bottom)", self.html)
        self.assertIn("env(safe-area-inset-left)", self.html)
        self.assertIn("env(safe-area-inset-right)", self.html)

    def test_ios_input_anti_zoom_16px(self):
        block = media_block(self.html, "max-width:640px")
        self.assertRegex(block, r"\.shell\s+\.input[^{]*\{[^}]*font-size:\s*16px")


class MobileUserCardLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = panel_html()
        cls.block = media_block(cls.html, "max-width:640px")

    def test_table_converts_to_cards_at_640px(self):
        self.assertIn(".main .table-wrap thead tr{display:flex", self.block)
        self.assertIn(".main .table-wrap tbody tr{display:grid", self.block)
        self.assertIn("attr(data-label)", self.block)
        self.assertIn(".main .table-wrap tbody td.col-user", self.block)
        self.assertIn(".main .table-wrap tbody td.col-status", self.block)
        self.assertIn(".main .table-wrap tbody td.col-ops", self.block)

    def test_all_user_data_columns_restored_in_card_view(self):
        for col in (3, 4, 5, 7):
            self.assertIn(f".main .table-wrap tbody td:nth-child({col})", self.block)

    def test_render_users_adds_card_classes_and_data_labels(self):
        fn_start = self.html.index("function renderUsers(")
        fn_end = self.html.index("async function load()", fn_start)
        fn_body = self.html[fn_start:fn_end]
        for cls_name in ("col-user", "col-status", "col-mode", "col-up", "col-down", "col-total", "col-lifetime", "col-ops"):
            self.assertIn(cls_name, fn_body)
        for label in ("速率模式", "上行", "下行", "本月合计", "历史累计"):
            self.assertIn(f'"data-label":"{label}"', fn_body)

    def test_el_handles_data_attributes_via_set_attribute(self):
        fn_start = self.html.index("function el(")
        fn_end = self.html.index("function clearNode(", fn_start)
        fn_body = self.html[fn_start:fn_end]
        self.assertIn('key.startsWith("data-")', fn_body)
        self.assertIn("node.setAttribute(key,value)", fn_body)


class MobileTouchTargetsAndModalsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = panel_html()
        cls.block640 = media_block(cls.html, "max-width:640px")
        cls.block360 = media_block(cls.html, "max-width:360px")

    def test_touch_targets_enlarged_on_mobile(self):
        self.assertRegex(self.block640, r"\.table-wrap\s+\.menu-btn[^{]*\{[^}]*width:\s*36px;\s*height:\s*36px")
        self.assertIn("min-height:40px", self.block640)
        self.assertIn("min-height:42px", self.block640)

    def test_modals_and_qr_responsive(self):
        self.assertIn(".qr-canvas-wrap canvas{display:block;max-width:100%;height:auto}", self.html)
        self.assertIn(".modal .notify-grid{grid-template-columns:1fr}", self.block640)
        self.assertIn(".site-detail .site-detail-inner dl{grid-template-columns:auto 1fr", self.block640)
        self.assertIn("#trafficModal .traffic-modal{border-radius:0;border:0;height:100vh;height:100dvh", self.block640)
        self.assertIn("#trafficModal .trend-svg{height:auto", self.block640)

    def test_ultra_narrow_360px_single_column_fallback(self):
        self.assertIn("grid-template-columns:1fr", self.block360)
        self.assertIn("#trafficModal .traffic-kpis", self.block360)

    def test_traffic_modal_prevents_horizontal_overflow(self):
        self.assertRegex(self.html, r"\.traffic-tile\{[^}]*min-width:0")
        self.assertRegex(self.html, r"\.traffic-body\{[^}]*overflow-x:hidden")
        self.assertRegex(self.block640, r"#trafficModal\s+\.heat\{[^}]*min-width:0;width:100%")
        self.assertIn("#trafficModal .dest-table tbody tr{display:grid", self.block640)
        self.assertIn("#trafficModal .dest-table thead tr{display:flex", self.block640)

    def test_traffic_tables_emit_card_classes_and_labels(self):
        live_fn = self.html[self.html.index("function renderLiveRows(") : self.html.index("function toggleSiteDetail(")]
        site_fn = self.html[self.html.index("function renderSiteRows(") : self.html.index("async function copyText(")]
        self.assertIn("col-host", live_fn)
        self.assertIn('"data-label":"客户端"', live_fn)
        self.assertIn('"data-label":"状态"', live_fn)
        self.assertIn("col-host", site_fn)
        self.assertIn('"data-label":"合计"', site_fn)
        self.assertIn('"data-label":"次数"', site_fn)
        self.assertIn('"data-label":"占比"', site_fn)

    def test_relay_ui_mobile_adaptation(self):
        self.assertIn(".main .relay-meta{flex-direction:column;gap:4px}", self.block640)
        self.assertIn("#relayModal .relay-os-grid{grid-template-columns:1fr}", self.block640)
        self.assertIn("#relayModal .relay-cmd{flex-direction:column;align-items:stretch}", self.block640)
        self.assertIn("#relayModal #relayDownloadWin{width:100%", self.block640)


if __name__ == "__main__":
    unittest.main()

"""ACL-2560: Home «Remove from <country>» — wiring without a browser. ACL-3636: the button is in Company traffic."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FEED_JS = (ROOT / "src" / "web" / "static" / "company_traffic.js").read_text(encoding="utf-8")
REPORT = (ROOT / "src" / "web" / "templates" / "report.html").read_text(encoding="utf-8")
WARM_JS = (ROOT / "src" / "web" / "static" / "warm_sessions.js").read_text(encoding="utf-8")
APP = (ROOT / "src" / "web" / "app.py").read_text(encoding="utf-8")


def test_takeout_reuses_amap_unlink_and_the_account_links_route():
    assert "window.amapUnlink(here.account, 'country', here.key" in FEED_JS
    assert "amapRemoveFromAcl" not in WARM_JS
    # Home сам не шлёт запрос: подтверждение и POST /account-links остаются в amapUnlink/amapSend
    block = WARM_JS[WARM_JS.index("ACL-2560"): WARM_JS.index("addStyle();")]
    assert "/account-links" not in block and "unlink" not in block.replace("amapUnlink", "")
    assert "account-links" in REPORT[REPORT.index("async function amapSend"): REPORT.index("async function amapUnlink")]
    # новых маршрутов нет
    assert "takeout" not in APP.lower() and "take-out" not in APP.lower()


def test_amap_send_reloads_unless_the_caller_repaints():
    send = REPORT[REPORT.index("async function amapSend"): REPORT.index("/* ACL-1620 notes")]
    assert "async function amapSend(body, msgEl, errorAnchor, onOk)" in send
    assert "if (typeof onOk === 'function') { await onOk(); return true; }" in send
    assert "location.reload(); return true;" in send               # Manage остаётся как был
    assert "return amapSend(body, msgEl, errorAnchor, onOk);" in send   # подтверждение «тратил сегодня» не теряет onOk
    unlink = REPORT[REPORT.index("async function amapUnlink"): REPORT.index("async function amapRemoveFromAcl")]
    assert "Take ' + account + ' out of ' + (shown || value) + '?'" in unlink
    assert "anchor, onOk)" in unlink

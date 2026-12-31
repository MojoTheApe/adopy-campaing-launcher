"""ACL-2640: a Home account row with no campaigns read, and the Open profile status line.

Real templates and real JS in Chromium; the server is routes of the test (Playwright) or the real local handlers
over a temp store. Meta and Multilogin are never touched; there are no timers of our own and no polling of accounts.
"""
from __future__ import annotations

import asyncio
import concurrent.futures as cf
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

import pytest
from starlette.datastructures import QueryParams

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

pytest.importorskip("playwright.sync_api")
psutil = pytest.importorskip("psutil")
if psutil.virtual_memory().available < 2 * 2**30:
    pytest.skip("browser tests need more than 2 GB of free RAM", allow_module_level=True)

from playwright.sync_api import TimeoutError as PlaywrightTimeout, sync_playwright  # noqa: E402

from src.analysis_agent import account_refresh as refresh  # noqa: E402
from src.analysis_agent import account_spend_api as api  # noqa: E402
from src.analysis_agent import campaign_inventory as ci  # noqa: E402
from src.analysis_agent.account_refresh_state import RefreshStore  # noqa: E402
from tests._retry_once import goto, launch_chromium  # noqa: E402
from tests.test_acl1798_campaign_inventory import snapshot  # noqa: E402
from tests.test_acl2063_refresh_queue import _queue, env  # noqa: E402,F401  (fixture)
from tests.test_acl2557_home_open_browser import ACC, rig  # noqa: E402,F401  (fixture)

D = "2026-10-08"
REPORT = (ROOT / "src" / "web" / "templates" / "report.html").read_text(encoding="utf-8")
MOUNT_JS = REPORT[REPORT.index("function amapCampaignTree("): REPORT.index("function amapPollSpend(")]
AMAP_CSS = REPORT[REPORT.index("    .amap table { width: 100%"): REPORT.index("    .amap-caret-off {")]

NONE_READ = "No campaigns read yet for this account"
ZERO_LINE = "The account was read and has no campaigns in the shown states."
LONG_NAME = "Facebook_" + "VeryLongAccountNameWithoutAnySpaces" * 4
ACCOUNTS = ["Fresh", "Zero", "Wide", LONG_NAME]


SLOW_REQUEST_JS = """(() => { const real = window.fetch;
  window.fetch = function (url, opts) { const p = real.apply(this, arguments);
    return String(url).indexOf('/account-refresh/request') < 0 ? p : p.then(r => new Promise(ok => setTimeout(() => { window.__aclLateAnswered = true; ok(r); }, %d))); }; })();"""


def account_row(account):
    return (f'<tr><td class="amap-acc"><span class="amap-caret-off">·</span>{account}</td>'
            f'<td class="amap-list" data-account="{account}"><span class="nodata">list not read</span></td>'
            '<td class="amap-actions"><button type="button" class="amap-x">Remove mapping</button></td></tr>')


class Site:
    def __init__(self, web, monkeypatch):
        self.web, self.warm = web, None
        monkeypatch.setenv("ACL_AUTO_REFRESH", "0")
        monkeypatch.setattr(refresh, "dashboard_accounts", lambda: list(ACCOUNTS))
        monkeypatch.setattr(web, "_mlx_batch_refusal", lambda *args: None)

        def never(account, trigger):
            raise AssertionError("component tests must not read or open a profile")

        self.q = refresh.RefreshQueue(never, store=RefreshStore(Path(ci._store_path()).parent / "refresh"),
                                      accounts=refresh.dashboard_accounts)
        monkeypatch.setattr(self.q, "start", lambda: None)
        monkeypatch.setattr(refresh, "_QUEUE", self.q)
        from fastapi.testclient import TestClient

        self.client = TestClient(web.app, base_url="http://127.0.0.1:9095")
        monkeypatch.setattr(web, "_inventory_bi", lambda a, c, f, t, s: ({"campaigns": {}, "ads": {}}, ""))
        monkeypatch.setattr(web, "_inventory_goal_context", lambda c: {
            "country": "Kuwait", "goal_cpa": None, "benchmark_cpa": None, "goal_note": "", "benchmark_note": ""})

    def html(self):
        from src.web.app import templates

        comp = templates.env.get_template("_campaign_table.html").render()
        rows = "".join(account_row(a) for a in ACCOUNTS)
        return ("<!doctype html><html data-theme='light'><head><meta charset='utf-8'><style>:root {--muted:#606c80; --border:#dfe3ea;"
                " --bg-subtle:#f7f8fa; --bg-hover:#eef0f4; --text:#202a39; --accent:#2563eb; --bad:#b42318; --good:#216e4e; --warn:#855812;"
                " --field-border:#c6cfdc;} body {background: var(--bg-subtle); color: var(--text); font-family: system-ui, sans-serif;}"
                + AMAP_CSS + "</style></head><body style='margin:24px'>" + comp +
                '<div class="amap"><details class="amap-country" data-country="Kuwait" open>'
                '<section class="hc hc-scoped amap-campaigns" data-country="Kuwait"><div class="hc-mount" data-hc-mount></div></section>'
                f'<table class="amap-grid"><thead><tr><th>Account</th><th>Campaign list</th><th></th></tr></thead><tbody>{rows}</tbody></table>'
                "</details></div><script>window.AMAP_CAMPAIGN_TABLE = true; function amapPeriod() { return {from: '" + D + "', to: '" + D
                + "', span: ''}; }\n" + MOUNT_JS + "</script></body></html>")

    def handle(self, route):
        req = route.request
        u = urlparse(req.url)
        if u.path == "/":
            return route.fulfill(status=200, content_type="text/html", body=self.html())
        if u.path.startswith("/static/"):
            asset = (ROOT / "src/web" / u.path.lstrip("/")).resolve()
            if asset.is_relative_to(ROOT / "src/web/static") and asset.is_file():
                return route.fulfill(content_type="application/javascript", body=asset.read_bytes())
        if u.path in {"/account-refresh/page-open", "/account-refresh/request", "/account-refresh/state"}:
            response = self.client.request(req.method, u.path, content=req.post_data_buffer,
                                           headers={"Content-Type": req.headers.get("content-type", "")})
            return route.fulfill(status=response.status_code, content_type="application/json", body=response.content)
        if u.path.startswith("/warm/") and self.warm:
            body = {"available": True, "actions": True, "accounts": self.warm} if u.path == "/warm/state" else {"state": "done", "results": {}}
            return route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
        fn = {"/campaign-inventory/status": self.web.campaign_inventory_status,
              "/campaign-inventory/tree": self.web.campaign_inventory_tree,
              "/campaign-inventory/children": self.web.campaign_inventory_children}.get(u.path)
        if fn is None:
            return route.fulfill(status=404, body="{}")
        with cf.ThreadPoolExecutor(1) as ex:
            resp = ex.submit(lambda: asyncio.run(fn(SimpleNamespace(query_params=QueryParams(u.query))))).result()
        return route.fulfill(status=resp.status_code, content_type="application/json", body=resp.body.decode())


@pytest.fixture
def site(monkeypatch, tmp_path):
    from src.web import app as web

    monkeypatch.setenv(api.BACKEND_ENV, "api")
    monkeypatch.setattr(ci, "_store_path", lambda: tmp_path / "campaign_inventory.json")
    ci._RUNNING.clear()
    wide = snapshot()
    wide.account = "Wide"
    ci.put_result(wide)
    zero = ci.Snapshot(account="Zero", state="empty", finished_at="2026-10-11 12:00:00")
    zero.steps = {s: "ok" for s in ci.STEPS}
    ci.put_result(zero)
    return Site(web, monkeypatch)


@pytest.fixture
def make_page(site):
    with sync_playwright() as pw:
        browser = launch_chromium(pw)
        pages = []

        def make(width=1280, slow_request_ms=0):
            pg = browser.new_page(viewport={"width": width, "height": 900})
            if slow_request_ms:
                # ACL-3003: so ведёт себя медленный раннер CI — ответ на заявку чтения приходит позже, чем тест «завершает» чтение.
                pg.add_init_script(SLOW_REQUEST_JS % int(slow_request_ms))
            pg.route("http://acl.test/**", site.handle)
            pg.errors = []
            pg.on("pageerror", lambda e: pg.errors.append(str(e)))
            goto(pg, "http://acl.test/")
            pages.append(pg)
            return pg

        yield make
        browser.close()


def row_of(account):
    return f'tr:has(td[data-account="{account}"])'


def expand(pg, account):
    pg.click(f'{row_of(account)} td.amap-acc', position={"x": 8, "y": 8})
    pg.wait_for_selector(f'{row_of(account)} + tr.hc-acct-child:not([hidden])')


def settle(pg, account, site):
    """The fixture queue has no worker, so the expand's read stays queued: end it where the page learns it from.

    ACL-3003: clearing only the page's `running` raced with the expand's request — its queued view could arrive
    later (slow CI runner) and draw "reading it now" again. Now: wait for that request, drop the account from the
    server queue, and read the state again, so every later view the page gets says the read is over."""
    pg.evaluate("(a) => { window.__aclSettled = false; window.aclAccountRefresh.request(a, 'attention').then(() => { window.__aclSettled = true; }); }", account)
    pg.wait_for_function("window.__aclSettled === true")
    site.q.forget([account])
    # Two loads: the first may join a state read that started before forget(); the second starts after it.
    pg.evaluate("async () => { await window.aclAccountRefresh.load(); await window.aclAccountRefresh.load(); }")


ROW_DUMP_JS = """(a) => { const row = [...document.querySelectorAll('tr')].find(r => r.querySelector('td[data-account="' + a + '"]'));
  const child = row && row.nextElementSibling, hc = document.querySelector('.amap-campaigns')._hc;
  return {text: child ? child.textContent.replace(/\s+/g, ' ').trim() : null, html: child ? child.outerHTML.slice(0, 2000) : null,
          running: hc && Object.keys(hc.state.running), summary: hc && hc.state.summaries[a], holds: hc && hc.state.holds}; }"""


def wait_line(pg, account, text, prefix=False):
    """The row's status line is drawn after the snapshot and warm state arrive: wait for its final text, not a sleep.

    prefix=True is for a line whose tail is not fixed (a timestamp or a long reason): wait for its fixed beginning.
    On a timeout the row's text, DOM and the page's read state go into the failure (ACL-3003)."""
    try:
        pg.wait_for_function("""(args) => { const row = [...document.querySelectorAll('tr')].find(r => r.querySelector('td[data-account="' + args[0] + '"]'));
          const child = row && row.nextElementSibling; if (!child) return false;
          return [...child.querySelectorAll('.hc-rm-text, .hc-band-in')].some(e => { const t = e.textContent.replace(/\s+/g, ' ').trim();
            return args[2] ? t.startsWith(args[1]) : t === args[1]; }); }""",
                             arg=[account, text, prefix], timeout=10000)
    except PlaywrightTimeout:
        raise AssertionError(f"row of {account!r} never showed {text!r}: {json.dumps(pg.evaluate(ROW_DUMP_JS, account))}") from None


def child_info(pg, account):
    return pg.evaluate("""(a) => {
      const row = [...document.querySelectorAll('tr')].find(r => r.querySelector('td[data-account="' + a + '"]'));
      const child = row.nextElementSibling, sc = child.querySelector('.hc-scroll'), top = child.querySelector('.hc-top');
      const frame = child.querySelector('.hc-frame'), fr = frame.getBoundingClientRect();
      const msgs = [...child.querySelectorAll('tbody tr.hc-msg, tbody tr.hc-rowmsg')];
      return {text: msgs.map(r => (r.querySelector('.hc-rm-text') || r.querySelector('.hc-band-in')).textContent.replace(/\s+/g, ' ').trim()).join(' | '), topShown: getComputedStyle(top).display !== 'none',
              scrollW: sc.scrollWidth, clientW: sc.clientWidth, scrollOverflowX: getComputedStyle(sc).overflowX,
              cols: child.querySelectorAll('col').length, heads: child.querySelectorAll('thead').length, lines: msgs.length,
              hScroll: sc.scrollWidth > sc.clientWidth + 1, frameW: fr.width, frameLeft: fr.left, frameRight: fr.right,
              textRight: Math.max(0, ...[...child.querySelectorAll('.hc-rm-text, .hc-band-in')].map(e => e.getBoundingClientRect().right)),
              doc: document.documentElement.scrollWidth, win: innerWidth, height: child.getBoundingClientRect().height};
    }""", account)


# ───────── 1. an expanded account with no campaigns read: one line, no scrollbars ─────────

def test_never_read_account_with_a_closed_profile_shows_one_line_with_the_reason(site, make_page):
    site.warm = {"Fresh": {"state": "closed", "text": "Closed"}}
    pg = make_page()
    pg.wait_for_function("document.querySelector('.amap-campaigns')._hc.state.warm.available === true")
    expand(pg, "Fresh")
    settle(pg, "Fresh", site)
    wait_line(pg, "Fresh", f"{NONE_READ} — the profile is closed")
    info = child_info(pg, "Fresh")
    assert info["text"] == f"{NONE_READ} — the profile is closed"
    assert info["lines"] == 1 and info["cols"] == 0 and info["heads"] == 0       # one line, not an empty table
    assert not info["topShown"] and not info["hScroll"] and info["scrollOverflowX"] == "hidden"
    assert info["doc"] <= info["win"]
    assert not pg.errors


def test_never_read_account_without_a_known_reason_says_only_that_nothing_was_read(site, make_page):
    pg = make_page()
    expand(pg, "Fresh")
    settle(pg, "Fresh", site)
    wait_line(pg, "Fresh", NONE_READ)
    info = child_info(pg, "Fresh")
    assert info["text"] == NONE_READ and info["lines"] == 1 and not info["topShown"] and not info["hScroll"]


def test_while_the_read_runs_the_row_is_not_an_empty_table_either(site, make_page):
    pg = make_page()
    expand(pg, "Fresh")
    pg.wait_for_function("document.querySelector('.amap-campaigns')._hc.state.running.Fresh === true")
    wait_line(pg, "Fresh", f"{NONE_READ} — reading it now")
    info = child_info(pg, "Fresh")
    assert info["text"] == f"{NONE_READ} — reading it now" and info["lines"] == 1 and not info["topShown"]


def test_a_failed_first_read_names_the_failure_in_the_same_single_line(site, make_page):
    ci.put_result(ci.Snapshot(account="Fresh", state="failed", finished_at="2026-10-12 08:54:22", error="HTTP 500 from somewhere"))
    pg = make_page()
    expand(pg, "Fresh")
    settle(pg, "Fresh", site)
    wait_line(pg, "Fresh", NONE_READ + ". The last read failed (", prefix=True)
    info = child_info(pg, "Fresh")
    assert info["text"].startswith(NONE_READ + ". The last read failed (") and info["lines"] == 1
    assert not info["topShown"] and not info["hScroll"]


def test_account_that_was_read_and_has_zero_campaigns_is_also_one_line_without_scrollbars(site, make_page):
    pg = make_page()
    expand(pg, "Zero")
    settle(pg, "Zero", site)
    wait_line(pg, "Zero", ZERO_LINE)
    info = child_info(pg, "Zero")
    assert info["text"] == ZERO_LINE
    assert info["lines"] == 1 and info["cols"] == 0 and not info["topShown"] and not info["hScroll"]


def test_very_long_reason_text_and_account_name_stay_inside_the_frame(site, make_page, monkeypatch):
    long_reason = "the profile is closed " + "because-of-a-very-long-unbroken-reason-" * 12
    # ACL-3003: the hold comes from the server's state, so a later state read cannot take it away mid-test.
    monkeypatch.setattr(site.web, "_account_holds", lambda accounts: {LONG_NAME: {"reason": long_reason, "next": ""}})
    pg = make_page(width=900)
    expand(pg, LONG_NAME)
    settle(pg, LONG_NAME, site)
    wait_line(pg, LONG_NAME, NONE_READ, prefix=True)
    info = child_info(pg, LONG_NAME)
    assert info["text"].startswith(NONE_READ) and info["lines"] == 1
    assert not info["topShown"] and not info["hScroll"] and info["textRight"] <= info["frameRight"] + 1
    assert pg.get_attribute(f'{row_of(LONG_NAME)} + tr.hc-acct-child .hc-rm-text', "title").startswith(NONE_READ)


def test_the_empty_line_gives_way_to_the_table_when_campaigns_arrive(site, make_page):
    pg = make_page()
    expand(pg, "Wide")
    pg.wait_for_selector(f'{row_of("Wide")} + tr.hc-acct-child .hc-table tbody tr.hc-r-campaign', timeout=10000)
    info = child_info(pg, "Wide")
    assert info["cols"] > 0 and info["heads"] == 1 and NONE_READ not in info["text"]


def test_the_final_line_holds_when_the_read_request_answers_late(site, make_page):
    """ACL-3003: CI run 46290848159 showed "— reading it now" after settle(): the queued view of the expand's
    request arrived after the test had ended the read in the page only, and the server still had the account queued."""
    pg = make_page(slow_request_ms=1500)
    expand(pg, "Fresh")
    settle(pg, "Fresh", site)
    pg.wait_for_function("window.__aclLateAnswered === true")       # the late answer has arrived ...
    pg.evaluate("() => window.aclAccountRefresh.load()")            # ... and the state read it starts has been drawn
    wait_line(pg, "Fresh", NONE_READ)
    info = child_info(pg, "Fresh")
    assert info["text"] == NONE_READ and info["lines"] == 1, info


# ───────── 2. the top scrollbar exists only when the table is wider than its frame ─────────

def test_top_scrollbar_is_shown_only_when_the_table_is_wider_than_the_frame(site, make_page):
    shown = {}
    for width in (900, 1280, 3600):
        pg = make_page(width=width)
        expand(pg, "Wide")
        pg.wait_for_selector(f'{row_of("Wide")} + tr.hc-acct-child .hc-table tbody tr.hc-r-campaign', timeout=10000)
        pg.evaluate("document.querySelector('.amap-campaigns')._hc.syncTop()")
        info = child_info(pg, "Wide")
        assert info["topShown"] == info["hScroll"], (width, info)
        shown[width] = info["topShown"]
        pg.close()
    assert shown[900] is True and shown[3600] is False         # narrow frame: the bar; a frame that fits the table: none


# ───────── 3/4. Open profile: the status line stays in the cell; "already open" is said ─────────

def _finish_open(srv, code, started=False):
    srv.jobs = [{"state": "done", "results": {ACC: {"state": "ok", "ok": True, "status_read": "queued", "code": code, "started": started}}}]
    srv.queue = [{"running": False, "queued": []}]


def _open_text(pg):
    return pg.evaluate("(a) => document.querySelector('[data-aov-open=\"' + a + '\"]').parentNode.querySelector('.aov-open-msg').textContent", ACC)


def test_already_open_profile_says_so_instead_of_opened(rig):
    srv, make = rig
    _finish_open(srv, "already_open")
    pg = make()
    pg.locator(f'[data-aov-open="{ACC}"]').click()
    pg.wait_for_function("(a) => document.querySelector('[data-aov-open=\"' + a + '\"]').parentNode.querySelector('.aov-open-msg').textContent.includes('Status updated')", arg=ACC, timeout=20000)   # the final outcome; the lead stays in front of it
    text = _open_text(pg)
    assert text.startswith("Already open in Multilogin - switch to its window. ") and "Opened" not in text
    tip = pg.evaluate("(a) => { const m = document.querySelector('[data-aov-open=' + JSON.stringify(a) + ']').parentNode.querySelector('.aov-open-msg'); return [m.title, m.textContent]; }", ACC)
    assert tip[0] == tip[1] and tip[0]          # the whole line is also the tooltip
    assert not pg.errors


@pytest.mark.parametrize("code", ["started", ""])
def test_a_profile_the_dashboard_started_still_says_opened(rig, code):
    srv, make = rig
    _finish_open(srv, code, started=code == "started")
    pg = make()
    pg.locator(f'[data-aov-open="{ACC}"]').click()
    pg.wait_for_function("(a) => /Opened|Status updated|not read/.test(document.querySelector('[data-aov-open=\"' + a + '\"]').parentNode.querySelector('.aov-open-msg').textContent)", arg=ACC, timeout=15000)
    assert "Already open" not in _open_text(pg)


def test_already_open_when_the_status_read_was_not_queued_names_both(rig):
    srv, make = rig
    srv.jobs = [{"state": "done", "results": {ACC: {"state": "ok", "ok": True, "status_read": "skipped", "code": "already_open",
                                                    "status_reason": "The status was read a moment ago."}}}]
    pg = make()
    pg.locator(f'[data-aov-open="{ACC}"]').click()
    pg.wait_for_function("(a) => document.querySelector('[data-aov-open=\"' + a + '\"]').parentNode.querySelector('.aov-open-msg').textContent.includes('Already open')", arg=ACC, timeout=15000)
    assert _open_text(pg) == "Already open in Multilogin - switch to its window. The status was not read: The status was read a moment ago."


LAYOUT_JS = """(a) => {
  const btn = document.querySelector('[data-aov-open="' + a + '"]'), msg = btn.parentNode.querySelector('.aov-open-msg');
  const cell = btn.closest('td'), row = cell.closest('tr'), c = cell.getBoundingClientRect(), m = msg.getBoundingClientRect(), b = btn.getBoundingClientRect();
  const prev = cell.previousElementSibling.getBoundingClientRect();
  const nums = [...row.querySelectorAll('td.num')].map(td => td.getBoundingClientRect());
  const acts = btn.parentNode.getBoundingClientRect(), nm = row.querySelector('.aov-nm').getBoundingClientRect(),
    acc = row.querySelector('td.acc').getBoundingClientRect();
  return {cellL: c.left, cellR: c.right, msgL: m.left, msgR: m.right, btnL: b.left, btnR: b.right, actsR: acts.right, nameR: nm.right,
          prevR: prev.right, numR: Math.max(...nums.map(r => r.right)), accR: acc.right, msgH: m.height, shown: !!msg.textContent, doc: document.documentElement.scrollWidth, win: innerWidth};
}"""


@pytest.mark.parametrize("width", [1280, 1000])
@pytest.mark.parametrize("text", [
    "Opened. Checking the account status… A status read is already running for this account; the status updates when it ends.",
    "Not enough free memory to open another profile. " + "Close-one-and-try-again-" * 14,
])
def test_open_button_and_status_line_stay_inside_the_account_cell(rig, text, width):
    srv, make = rig
    srv.jobs = [{"state": "done", "results": {ACC: {"state": "failed", "ok": False, "code": "refused", "message": text}}}]
    pg = make(width)
    pg.evaluate("(a) => { document.querySelector('[data-aov-open=\"' + a + '\"]').closest('tr').querySelector('.aov-nm').textContent = %s; }" % json.dumps(LONG_NAME), ACC)
    pg.locator(f'[data-aov-open="{ACC}"]').click()
    pg.wait_for_function("(a) => document.querySelector('[data-aov-open=\"' + a + '\"]').parentNode.querySelector('.aov-open-msg').textContent.length > 20", arg=ACC, timeout=15000)
    r = pg.evaluate(LAYOUT_JS, ACC)
    assert r["shown"]
    assert r["msgR"] <= r["cellR"] + 0.5 and r["btnR"] <= r["cellR"] + 0.5 and r["actsR"] <= r["cellR"] + 0.5 and r["nameR"] <= r["accR"] + 0.5, r
    assert r["msgL"] >= r["cellL"] - 0.5 and r["btnL"] >= r["cellL"] - 0.5
    # ACL-3554: the actions column is the last one, so nothing may reach back into the numbers or the note
    assert r["cellL"] >= r["numR"] - 0.5 and r["msgL"] >= r["prevR"] - 0.5, r
    assert pg.evaluate("(a) => getComputedStyle(document.querySelector('[data-aov-open=\"' + a + '\"]').parentNode.querySelector('.aov-open-msg')).whiteSpace", ACC) == "normal"
    assert not pg.errors


# ───────── 5. a checkpoint on one account never leaves another account's status line waiting ─────────

def test_queue_checkpoint_on_one_account_does_not_halt_the_status_read_of_another(env):
    """There is no global status-queue halt for a checkpoint (ACL-2653/2668): the only halt left is a machine stop."""
    env.failures["A"] = ci.Snapshot(account="A", state="failed", error="The profile is on a Facebook checkpoint", stop="checkpoint")
    q = _queue(env)
    q.request("A", "attention")
    q._drain_once()
    assert q.state()["halt"] is None                                       # nothing is paused for anybody
    assert q.request("B", "open", force=True) == {"queued": True, "reason": "queued"}   # not "halted": B is not told to wait
    q._drain_once()
    st = q.state()
    assert ("B", "open") in env.read
    assert st["halt"] is None and st["queued"] == [] and not st.get("running") and not st.get("reading")   # B's read ended: no waiting line is left


def test_status_line_of_b_ends_when_a_is_on_a_checkpoint(rig):
    srv, make = rig
    _finish_open(srv, "started", started=True)
    other_lock = {"Other_Account": {"page": "checkpoint", "title": "", "seen": 1760000000, "next": "Solve it in the open profile window, then press Retry."}}
    srv.queue = [{"running": False, "queued": [{"account": ACC, "trigger": "open"}], "halt": None, "locks": other_lock},
                 {"running": False, "queued": [], "halt": None, "locks": other_lock}]
    pg = make()
    pg.locator(f'[data-aov-open="{ACC}"]').click()
    pg.wait_for_function("(a) => document.querySelector('[data-aov-open=\"' + a + '\"]').parentNode.querySelector('.aov-open-msg').textContent.includes('Status updated')", arg=ACC, timeout=20000)
    text = _open_text(pg)
    assert "Checking the account status" not in text and "Other_Account" not in text      # the other account's lock is not on this row
    assert not pg.errors


# ───────── source guards ─────────

def test_no_new_timers_or_polling_were_added_for_open_status():
    js = (ROOT / "src/web/static/warm_sessions.js").read_text(encoding="utf-8")
    table = (ROOT / "src/web/templates/_campaign_table.html").read_text(encoding="utf-8")
    assert "setInterval" not in js and "setInterval" not in table
    assert js.count("/account-refresh/state") == 1                         # the one local status read per Open, with its existing bound


def test_no_global_checkpoint_halt_message_exists():
    js = (ROOT / "src/web/static/warm_sessions.js").read_text(encoding="utf-8")
    assert "solve the checkpoint, then Retry" not in js                    # there is no such halt to explain (ACL-2653)


def test_adopted_profile_says_attached_not_opened(rig):
    # ACL-2977: a running profile the dashboard took for the first time is "attached", not "already open in its window".
    srv, make = rig
    _finish_open(srv, "adopted")
    pg = make()
    pg.locator(f'[data-aov-open="{ACC}"]').click()
    pg.wait_for_function("(a) => document.querySelector('[data-aov-open=\"' + a + '\"]').parentNode.querySelector('.aov-open-msg').textContent.includes('Status updated')", arg=ACC, timeout=20000)
    text = _open_text(pg)
    assert text.startswith("Already open; attached. ") and "Opened" not in text and "switch to its window" not in text
    assert not pg.errors


def test_started_profile_says_how_long_it_took(rig):
    # ACL-2977: "Opened in N s" with the time of the profile.open event; no time -> plain "Opened."
    srv, make = rig
    _finish_open(srv, "started", started=True)
    srv.jobs[0]["results"][ACC]["elapsed_s"] = 7.4
    pg = make()
    pg.locator(f'[data-aov-open="{ACC}"]').click()
    pg.wait_for_function("(a) => document.querySelector('[data-aov-open=\"' + a + '\"]').parentNode.querySelector('.aov-open-msg').textContent.includes('Status updated')", arg=ACC, timeout=20000)
    assert _open_text(pg).startswith("Opened in 7.4 s. ")
    assert not pg.errors

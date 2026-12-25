"""ACL-3252 (T7): buyer groups on the real Home templates and page JS (Playwright).

The page is the real `_account_map.html` (own rows from the local map, as today) with the real `aov*` / `amapSearch*`
script; `/api/buyer-groups/*` goes through the real proxy module to the fake hub of test_buyer_groups. Nothing here
reaches Meta, Multilogin or a real hub. Made-up names and ids only.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

pytest.importorskip("playwright.sync_api")
psutil = pytest.importorskip("psutil")
if psutil.virtual_memory().available < 2 * 2**30:
    pytest.skip("browser tests need more than 2 GB of free RAM", allow_module_level=True)

from playwright.sync_api import expect, sync_playwright  # noqa: E402

from src.web import account_links as links  # noqa: E402
from src.web import buyer_groups as bg  # noqa: E402
from src.web import my_buyers as mb  # noqa: E402
from tests import _home_overview_site as site  # noqa: E402
from tests._retry_once import launch_chromium  # noqa: E402
from tests.test_buyer_groups import FakeHub, acc, key_for  # noqa: E402

JS = (ROOT / "src" / "web" / "static" / "buyer_groups.js")
X, Y, W = "xena@example.com", "yuri@example.com", "walt@example.com"
EX_KEY, CO_KEY = "acl.amap.buyers.open", "acl.aov.buyers.open"


def own_spec():
    """The lead's own map: UA 6 accounts (5 active, 1 issue), PL 2, DE 1, CZ 1 (CZ is in no hub answer)."""
    ua = [(f"Facebook_UA{i}", 100.0 + i, None, "", 0) for i in range(1, 6)]
    ua += [("Facebook_UAR", 0, "restricted", "profile restricted", 1)]
    return {"UA": ua, "PL": [("Facebook_PL1", 50.0, None, "", 0), ("Facebook_PL2", 30.0, None, "", 0)],
            "DE": [("Facebook_DE1", 20.0, None, "", 0)], "CZ": [("Facebook_CZ1", 10.0, None, "", 0)]}


@pytest.fixture
def env(monkeypatch, tmp_path):
    from src.web import app as web

    monkeypatch.setattr(links, "get_local_config_dir", lambda: str(tmp_path))
    monkeypatch.setattr(links, "get_ad_account_map_path", lambda: str(tmp_path / "nope.csv"))
    monkeypatch.setattr("src.web.app.get_ad_account_map_path", lambda: str(tmp_path / "nope.csv"))
    monkeypatch.setattr(mb.user_accounts, "hub_url", lambda: "https://hub.example.test")
    mb.forget_role()
    amap = site.build_amap(web, links, monkeypatch, own_spec())
    state = {"hub": None, "amap": amap, "tmp": tmp_path}

    def login(email="lead@example.com", role="team_lead"):
        hub = FakeHub(email, role)
        monkeypatch.setattr(mb.user_accounts, "load_key", lambda: key_for(email))
        monkeypatch.setattr(mb, "_transport", lambda: hub)
        state["hub"] = hub
        return hub

    state["login"] = login
    yield state
    mb.forget_role()


@pytest.fixture
def browser():
    with sync_playwright() as pw:
        b = launch_chromium(pw)
        yield b
        b.close()


class Page:
    """One Home page: request log, held overview answers, captured events."""

    def __init__(self, browser, env, width=1280, storage=None, js=True, hold=False, lead_assign=None):
        self.env, self.held, self.reqs, self.opens, self.la_sent = env, [], [], [], []
        self.ctx = browser.new_context(viewport={"width": width, "height": 1000})
        self.pg = self.ctx.new_page()
        self.errors, self.console = [], []
        self.pg.on("pageerror", lambda e: self.errors.append(str(e)))
        self.pg.on("console", lambda m: self.console.append(m.text) if m.type == "error" else None)
        self.hold = hold
        init = ["window._amapPick = {from: '2026-12-01', to: '2026-12-12', span: ''};",
                "window.__events = []; ['acl:assign-open'].forEach(function (n) {"
                " document.addEventListener(n, function (e) { window.__events.push([n, e.detail]); }); });"]
        for k, v in (storage or {}).items():
            init.append(f"localStorage.setItem({json.dumps(k)}, {json.dumps(v)});")
        self.pg.add_init_script("\n".join(init))
        html = site.page_html(env["amap"])
        if not js:
            # conftest's autouse _static_scripts_come_from_disk serves /static/*.js from disk before any route stub,
            # so «today's Home» is built from HTML without the script tag at all.
            tag = '<script src="/static/buyer_groups.js" defer></script>'
            assert tag in html
            html = html.replace(tag, "")
        body = JS.read_text(encoding="utf-8") if js and JS.exists() else ""
        self.pg.route("http://acl.test/**", lambda r: r.fulfill(status=200, content_type="text/html", body=html))
        self.pg.route("http://acl.test/static/**", lambda r: r.fulfill(status=404, body=""))
        self.pg.route("http://acl.test/api/**", lambda r: r.fulfill(status=404, content_type="application/json", body="{}"))
        self.pg.route("http://acl.test/static/buyer_groups.js",
                      lambda r: r.fulfill(status=200, content_type="text/javascript", body=body))
        self.pg.route("http://acl.test/api/buyer-groups/**", self._api)
        self.pg.route("http://acl.test/mlx-profile-open", self._open)
        if lead_assign is not None:              # T4's real block script, with its dashboard routes stubbed
            la_js = (ROOT / "src" / "web" / "static" / "lead_assign.js").read_text(encoding="utf-8")
            self.pg.route("http://acl.test/static/lead_assign.js",
                          lambda r: r.fulfill(status=200, content_type="text/javascript", body=la_js))
            self.pg.route("http://acl.test/api/lead-assign/**", lambda r: lead_assign(self, r))
        self.open_answer = (200, {"ok": True, "message": "Opened."})
        self.pg.goto("http://acl.test/")
        if not js:
            assert self.pg.evaluate("typeof window.aclBuyerGroups") == "undefined", "baseline unexpectedly runs buyer groups"

    def _api(self, route):
        u = urlparse(route.request.url)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        self.reqs.append((u.path, q))
        if u.path.endswith("/overview") and self.hold:
            self.held.append((route, q))
            return
        self._answer(route, u.path, q)

    def _answer(self, route, path, q):
        if path.endswith("/overview"):
            status, data = bg.read_overview(q.get("from", ""), q.get("to", ""))
        else:
            status, data = bg.read_campaigns(q.get("user_email", ""))
        route.fulfill(status=status, content_type="application/json", body=json.dumps(data))

    def release(self, i=0, data=None):
        route, q = self.held.pop(i)
        if data is None:
            self._answer(route, "/overview", q)
        else:
            route.fulfill(status=200, content_type="application/json", body=json.dumps(data))

    def _open(self, route):
        self.opens.append(route.request.post_data or "")
        status, data = self.open_answer
        route.fulfill(status=status, content_type="application/json", body=json.dumps(data))

    def count(self, kind):
        return sum(1 for p, _q in self.reqs if p.endswith("/" + kind))

    def ready(self):
        self.pg.wait_for_function("window.aclBuyerGroups && window.aclBuyerGroups.idle()")

    def view(self, v):
        self.pg.click(f"[data-aov-view={v}]")

    def keys(self, layout, cc):
        root = "#aov-expanded" if layout == "expanded" else "#aov-compact"
        return self.pg.eval_on_selector_all(f'{root} [data-aov-country="{cc}"] [data-bg-key]',
                                            "els => els.filter(e => !e.parentElement.closest('[data-bg-key]') ||"
                                            " e.parentElement.closest('[data-bg-key]').classList.contains('bg-fold'))"
                                            ".map(e => e.getAttribute('data-bg-key'))")

    def group(self, layout, cc, who):
        root = "#aov-expanded" if layout == "expanded" else "#aov-compact"
        return self.pg.locator(f'{root} [data-aov-country="{cc}"] [data-bg-key="{cc}|{who}"]')

    def toggle(self, layout, cc, who):
        self.group(layout, cc, who).locator("> .bg-gh").click()

    def storage(self, k):
        return self.pg.evaluate(f"localStorage.getItem({json.dumps(k)})")

    def close(self):
        self.ctx.close()


@pytest.fixture
def page(browser, env):
    made = []

    def make(**kw):
        p = Page(browser, env, **kw)
        made.append(p)
        return p

    yield make
    for p in made:
        p.close()


def names_in(loc, sel):
    return loc.locator(sel).evaluate_all("els => els.map(e => e.textContent.trim())")


# ── order and counters ───────────────────────────────────────────────────────────────────────────────────────

def test_order_expanded_mine_first_then_buyers_by_name(env, page):
    env["login"]()
    p = page()
    p.ready()
    assert p.keys("expanded", "UA") == ["UA|me", f"UA|{W}", f"UA|{X}", f"UA|{Y}"]
    mine = p.group("expanded", "UA", "me")
    assert "My accounts" in mine.locator("> .bg-gh").inner_text()
    assert mine.locator("tr.aov-row").count() == 6           # the own rows, unchanged, inside «My accounts»
    p.toggle("expanded", "UA", X)
    rows = names_in(p.group("expanded", "UA", X), "tr.aov-row .aov-nm")
    assert rows == ["Facebook_X1", "Facebook_X2", "Facebook_X3", "Facebook_X4"]
    acts = names_in(p.group("expanded", "UA", X), "tr.aov-row .aov-act")
    assert acts == ["act_201", "act_202", "act_203", "act_204"]
    assert not p.errors


def test_order_compact_mine_lane_first_then_buyer_lanes(env, page):
    env["login"]()
    p = page(storage={"acl.aov.view": "compact"})
    p.ready()
    assert p.keys("compact", "UA") == ["UA|me", f"UA|{W}", f"UA|{X}", f"UA|{Y}"]
    mine = p.group("compact", "UA", "me")
    assert "Mine" in mine.inner_text() and mine.locator(".bg-av").inner_text() == "Me"
    assert mine.locator(".aov-tile").count() == 6
    p.toggle("compact", "UA", X)
    tiles = p.group("compact", "UA", X).locator(".aov-tile")
    assert tiles.count() == 4
    assert "X1" in tiles.nth(0).inner_text() and "$510 · 10" in tiles.nth(0).inner_text()
    assert "Payment failed" in tiles.nth(2).inner_text()
    assert not p.errors


def test_counters_in_both_layouts(env, page):
    env["login"]()
    p = page()
    p.ready()
    head = p.group("expanded", "UA", X).locator("> .bg-gh")
    assert "4 · $860 · 1 issue" in head.inner_text()
    assert head.locator(".bg-av").inner_text() == "X"
    total = p.pg.locator('#aov-expanded [data-aov-country="UA"] .aov-bh .bg-total')
    assert total.inner_text() == "12 accounts · 9 active · 2 issue"
    p.toggle("expanded", "UA", X)
    x2 = p.group("expanded", "UA", X).locator("tr.aov-row").nth(1)
    cells = x2.locator("td").evaluate_all("els => els.map(e => e.textContent.trim())")
    assert cells[2:7] == ["$350", "0", "—", "0", "—"]            # spend, leads, CPL «—», FTD, CPA «—»
    x1 = p.group("expanded", "UA", X).locator("tr.aov-row").nth(0)
    assert x1.locator("td").evaluate_all("els => els.map(e => e.textContent.trim())")[2:7] == \
        ["$510", "10", "$51", "2", "$255"]
    p.view("compact")
    assert "4 · $860" in p.group("compact", "UA", X).locator("> .bg-gh").inner_text()
    who = p.pg.locator('#aov-compact [data-aov-country="UA"] .aov-who')
    assert "9 of 12 active" in who.inner_text()
    assert not p.errors


# ── collapse ─────────────────────────────────────────────────────────────────────────────────────────────────

def test_collapse_is_per_country_per_buyer_and_survives_a_reload(env, page):
    env["login"]()
    p = page()
    p.ready()
    gx = p.group("expanded", "UA", X)
    assert "collapsed" in gx.locator("> .bg-gh").inner_text()              # starts collapsed
    assert not gx.locator("tr.aov-row").first.is_visible()
    p.toggle("expanded", "UA", X)
    assert "collapsed" not in gx.locator("> .bg-gh").inner_text()
    assert gx.locator("tr.aov-row").first.is_visible()
    assert p.group("expanded", "UA", Y).locator("tr.aov-row").first.is_hidden()
    assert p.group("expanded", "PL", X).locator("tr.aov-row").first.is_hidden()
    assert p.storage("acl.aov.open") is None and p.storage("acl.amap.open") is None
    p.pg.reload()
    p.ready()
    assert p.group("expanded", "UA", X).locator("tr.aov-row").first.is_visible()
    assert p.group("expanded", "PL", X).locator("tr.aov-row").first.is_hidden()
    p.view("compact")                                                      # Compact keeps its own state
    assert "collapsed" in p.group("compact", "UA", X).locator("> .bg-gh").inner_text()
    p.toggle("compact", "UA", X)
    assert f"UA|{X}" in p.storage(CO_KEY)
    p.toggle("expanded" if False else "compact", "UA", X)
    p.view("expanded")
    assert p.group("expanded", "UA", X).locator("tr.aov-row").first.is_visible()
    assert p.storage("acl.aov.open") is None and p.storage("acl.amap.open") is None
    assert not p.errors


def test_my_accounts_collapses_in_expanded_but_not_in_compact(env, page):
    env["login"]()
    p = page()
    p.ready()
    mine = p.group("expanded", "UA", "me")
    assert mine.locator("tr.aov-row").first.is_visible()
    p.toggle("expanded", "UA", "me")
    assert mine.locator("tr.aov-row").first.is_hidden()
    assert "collapsed" in mine.locator("> .bg-gh").inner_text()
    assert "UA|me" in p.storage(EX_KEY)
    p.view("compact")
    assert p.group("compact", "UA", "me").locator("button.bg-gh").count() == 0
    assert p.group("compact", "UA", "me").locator(".aov-tile").first.is_visible()


# ── placeholders ─────────────────────────────────────────────────────────────────────────────────────────────

def test_placeholder_expanded(env, page):
    env["login"]()
    p = page()
    p.ready()
    gx = p.group("expanded", "DE", X)
    assert "0 · $0 · 0 issue" in gx.locator("> .bg-gh").inner_text()
    p.toggle("expanded", "DE", X)
    ph = gx.locator("[data-bg-add]")
    assert ph.count() == 1 and ph.inner_text().strip() == "Add accounts"
    assert gx.locator("tr.aov-row").count() == 0
    assert p.group("expanded", "UA", X).locator("[data-bg-add]").count() == 0
    assert not p.errors


def test_placeholder_compact(env, page):
    env["login"]()
    p = page(storage={"acl.aov.view": "compact"})
    p.ready()
    gx = p.group("compact", "DE", X)
    assert "0 · $0" in gx.locator("> .bg-gh").inner_text()
    p.toggle("compact", "DE", X)
    assert gx.locator("[data-bg-add]").count() == 1 and gx.locator(".aov-tile").count() == 0
    assert p.group("compact", "UA", X).locator("[data-bg-add]").count() == 0


def test_placeholder_countries(env, page):
    env["login"]()
    p = page()
    p.ready()
    assert f"CZ|{X}" in p.keys("expanded", "CZ")                 # only in the lead's local map
    nocountry = p.keys("expanded", "--")
    assert nocountry == ["--|me", f"--|{Y}"]                      # the "--" block: real groups only, no placeholder
    for cc in ("UA", "PL", "DE", "CZ", "FR"):                     # W, with no accounts anywhere, is in every block
        assert f"{cc}|{W}" in p.keys("expanded", cc), cc
    assert p.pg.locator('#aov-expanded [data-aov-country="FR"] .aov-bh').inner_text().startswith("FR")


def test_placeholder_click_fires_assign_open(env, page):
    env["login"]()
    p = page()
    p.ready()
    p.toggle("expanded", "DE", X)
    p.group("expanded", "DE", X).locator("[data-bg-add]").click()
    assert p.pg.evaluate("window.__events") == [["acl:assign-open", {"buyer_email": X, "country": "DE"}]]


def test_placeholder_is_replaced_after_an_add_and_keeps_the_collapse_state(env, page):
    hub = env["login"]()
    p = page()
    p.ready()
    p.toggle("expanded", "DE", X)
    before = p.count("overview")
    row = acc("Facebook_XD1", spend=5, leads=1, act="act_231", profile="prof-xd1")
    hub.overview["countries"]["DE"] = {"totals": {"accounts": 1, "active": 1, "issue": 0, "dead": 0, "spend": 5, "leads": 1},
                                       "buyers": [{"buyer_email": X, "counters": {"accounts": 1, "active": 1, "issue": 0,
                                                   "dead": 0, "new": 0, "unknown": 0, "spend": 5, "leads": 1, "ftd": 0},
                                                   "accounts": [row]}]}
    p.pg.evaluate("document.dispatchEvent(new CustomEvent('acl:assignments-changed', {detail: {buyer_emails: ['%s']}}))" % X)
    p.ready()
    assert p.count("overview") == before + 1
    gx = p.group("expanded", "DE", X)
    assert gx.locator("[data-bg-add]").count() == 0
    assert names_in(gx, "tr.aov-row .aov-nm") == ["Facebook_XD1"]
    assert gx.locator("tr.aov-row").first.is_visible()            # still open
    p.view("compact")
    assert p.group("compact", "DE", X).locator("[data-bg-add]").count() == 0


def test_a_buyer_off_the_list_disappears_everywhere(env, page):
    hub = env["login"]()
    p = page(storage={EX_KEY: json.dumps({f"UA|{X}": 1, f"PL|{X}": 1})})
    p.ready()
    hub.overview["buyers"] = [b for b in hub.overview["buyers"] if b["email"] != X]
    for c in hub.overview["countries"].values():
        c["buyers"] = [g for g in c["buyers"] if g["buyer_email"] != X]
    p.pg.evaluate("document.dispatchEvent(new CustomEvent('acl:watch-changed', {detail: {}}))")
    p.ready()
    assert p.pg.locator(f'[data-bg-key$="|{X}"]').count() == 0
    assert X not in (p.storage(EX_KEY) or "")
    p.view("compact")
    assert p.pg.locator(f'[data-bg-key$="|{X}"]').count() == 0


def test_more_than_five_empty_buyers_fold_into_one_line(env, page):
    hub = env["login"]()
    hub.overview = {"range": {"from": "2026-12-01", "to": "2026-12-12"}, "countries": {},
                    "buyers": [{"email": f"b{i}@example.com", "name": f"Buyer {i}", "initial": "B",
                                "color_key": f"{i:08x}"} for i in range(7)]}
    p = page()
    p.ready()
    fold = p.group("expanded", "DE", "_empty")
    head = fold.locator("> .bg-gh")
    assert "+7 buyers without accounts here" in head.inner_text() and "collapsed" in head.inner_text()
    assert fold.locator(".bg-group").first.is_hidden()
    fold.locator("> .bg-gh").click()
    assert fold.locator(".bg-group > .bg-gh").count() == 7 and fold.locator(".bg-group").first.is_visible()
    p.pg.reload()
    p.ready()
    assert p.group("expanded", "DE", "_empty").locator(".bg-group").first.is_visible()
    assert "DE|_empty" in p.storage(EX_KEY)


def test_placeholders_change_no_counter_filter_or_search(env, page):
    env["login"]()
    p = page()
    p.ready()
    de = p.pg.locator('#aov-expanded [data-aov-country="DE"]')
    assert de.locator(".bg-total").inner_text() == "1 account · 1 active · 0 issue"
    p.toggle("expanded", "DE", X)
    p.pg.click("[data-aov-filter=issue]")
    assert p.group("expanded", "DE", X).locator("[data-bg-add]").is_hidden()
    p.pg.click("[data-aov-filter=issue]")
    p.pg.fill("#amap-search-all", "add accounts")
    p.pg.wait_for_timeout(200)
    assert p.pg.locator("#amap-search-count").inner_text() == "0 accounts in 0 countries"
    assert p.pg.locator("[data-bg-add]:visible").count() == 0


# ── empty list / buyer: Home as today ────────────────────────────────────────────────────────────────────────

def _aov_html(p):
    return p.pg.evaluate("document.getElementById('aov').outerHTML")


@pytest.mark.parametrize("who", ["buyer", "empty_lead"])
def test_buyer_and_empty_list_leave_the_account_map_as_today(env, page, who):
    if who == "buyer":
        hub = env["login"](X, "buyer")
    else:
        hub = env["login"]()
        hub.overview = {"range": {"from": "2026-12-01", "to": "2026-12-12"}, "buyers": [], "countries": {}}
    for view in ("expanded", "compact"):
        today = page(js=False, storage={"acl.aov.view": view})
        assert today.pg.evaluate("typeof window.aclBuyerGroups") == "undefined"
        expected = _aov_html(today)
        saved = {EX_KEY: json.dumps({"UA|" + X: 1}), CO_KEY: json.dumps({"UA|" + X: 1})}
        p = page(storage={"acl.aov.view": view, **saved})
        p.ready()
        assert _aov_html(p) == expected
        assert p.pg.locator("#bg-quiet").is_hidden()
        for key, value in saved.items():
            assert json.loads(p.storage(key)) == (json.loads(value) if who == "buyer" else {})
    if who == "buyer":
        assert "/v1/team/overview" not in hub.paths()


# ── campaigns, 403, picker event ─────────────────────────────────────────────────────────────────────────────

def test_campaigns_load_once_per_buyer_on_the_first_expand(env, page):
    env["login"]()
    p = page()
    p.ready()
    p.toggle("expanded", "UA", X)
    g = p.group("expanded", "UA", X)
    g.locator("tr.aov-row").nth(0).locator("[data-bg-camp]").click()
    expect(g.locator(".bg-camps")).to_contain_text("UA_Promo_1")
    g.locator("tr.aov-row").nth(0).locator("[data-bg-camp]").click()          # collapse
    g.locator("tr.aov-row").nth(0).locator("[data-bg-camp]").click()          # expand again
    g.locator("tr.aov-row").nth(2).locator("[data-bg-camp]").click()          # another row of the same buyer
    expect(g.locator(".bg-camps").last).to_contain_text("No published campaigns")
    assert p.count("campaigns") == 1
    assert not p.errors


def test_a_403_on_campaigns_shows_the_message_and_rereads_once(env, page):
    hub = env["login"]()
    p = page()
    p.ready()
    hub.status["GET /v1/team/campaigns"] = 403
    p.toggle("expanded", "UA", X)
    before = p.count("overview")
    p.group("expanded", "UA", X).locator("tr.aov-row").nth(0).locator("[data-bg-camp]").click()
    expect(p.group("expanded", "UA", X).locator(".bg-msg")).to_have_text("No longer on your list.")
    p.ready()
    p.pg.wait_for_timeout(200)
    assert p.count("overview") == before + 1


def test_picker_event_rereads_once_adds_and_removes(env, page):
    hub = env["login"]()
    p = page(storage={EX_KEY: json.dumps({f"UA|{Y}": 1})})
    p.ready()
    before = p.count("overview")
    hub.overview["buyers"] = [b for b in hub.overview["buyers"] if b["email"] != Y] + \
        [{"email": "zed@example.com", "name": "Zed Buyer", "initial": "Z", "color_key": "deadbeef"}]
    for c in hub.overview["countries"].values():
        c["buyers"] = [g for g in c["buyers"] if g["buyer_email"] != Y]
    p.pg.evaluate("document.dispatchEvent(new CustomEvent('acl:watch-changed', {detail: {}}))")
    p.ready()
    assert p.count("overview") == before + 1
    assert "UA|zed@example.com" in p.keys("expanded", "UA")
    assert f"UA|{Y}" not in p.keys("expanded", "UA")
    assert Y not in (p.storage(EX_KEY) or "")


# ── search, Open, hub down, stale data, stale responses ─────────────────────────────────────────────────────

def test_search_opens_a_collapsed_group_without_changing_the_remembered_state(env, page):
    env["login"]()
    p = page()
    p.ready()
    g = p.group("expanded", "UA", X)
    assert g.locator("tr.aov-row").first.is_hidden()
    p.pg.fill("#amap-search-all", "facebook_x3")
    p.pg.wait_for_timeout(200)
    assert g.locator("tr.aov-row").nth(2).is_visible()
    assert p.pg.locator("#amap-search-count").inner_text() == "1 account in 1 country"
    assert (p.storage(EX_KEY) or "{}") == "{}" or X not in p.storage(EX_KEY)
    p.pg.fill("#amap-search-all", "")
    p.pg.wait_for_timeout(200)
    assert g.locator("tr.aov-row").first.is_hidden()
    assert "collapsed" in g.locator("> .bg-gh").inner_text()


def test_open_sends_the_profile_and_shows_an_opener_error(env, page):
    env["login"]()
    p = page()
    p.ready()
    p.toggle("expanded", "UA", X)
    g = p.group("expanded", "UA", X)
    g.locator("tr.aov-row").nth(0).locator("[data-bg-open]").click()
    expect(g.locator("tr.aov-row").nth(0).locator(".bg-open-msg")).to_have_text("Opened.")
    assert parse_qs(p.opens[0])["profile_id"] == ["prof-x1"]
    no_profile = g.locator("tr.aov-row").nth(1).locator("[data-bg-open]")
    assert no_profile.is_disabled() and no_profile.get_attribute("title")
    p.open_answer = (409, {"ok": False, "message": "This profile is already open on another computer."})
    g.locator("tr.aov-row").nth(2).locator("[data-bg-open]").click()
    expect(g.locator("tr.aov-row").nth(2).locator(".bg-open-msg")).to_have_text(
        "This profile is already open on another computer.")
    assert len(p.opens) == 2


def test_open_from_a_compact_buyer_tile_popover(env, page):
    env["login"]()
    p = page(storage={"acl.aov.view": "compact"})
    p.ready()
    p.toggle("compact", "UA", X)
    p.group("compact", "UA", X).locator(".aov-tile").nth(0).click()
    pop = p.pg.locator("#aov-pop")
    assert pop.locator("[data-aov-takeout]").count() == 0 and pop.locator("[data-aov-go]").count() == 0
    pop.locator("[data-bg-open]").click()
    expect(pop.locator(".bg-open-msg")).to_have_text("Opened.")
    assert parse_qs(p.opens[0])["profile_id"] == ["prof-x1"]


def test_hub_down_keeps_own_rows_and_shows_one_quiet_line(env, page):
    hub = env["login"]()
    mb._remember(key_for("lead@example.com"), "team_lead")          # a known lead (the role was read earlier)
    hub.down = True
    saved = {EX_KEY: json.dumps({"UA|" + X: 1}), CO_KEY: json.dumps({"UA|" + X: 1})}
    p = page(storage=saved)
    p.ready()
    for key, value in saved.items():
        assert p.storage(key) == value
    assert p.pg.locator("#aov-expanded tr.aov-row").count() == 10
    expect(p.pg.locator("#bg-quiet")).to_be_visible()
    expect(p.pg.locator("#bg-quiet")).to_have_text("Buyers' accounts unavailable.")
    assert p.pg.locator("[data-bg-key]").count() == 0
    assert not p.errors and not [c for c in p.console if "buyer" in c.lower()]


def test_slow_hub_own_rows_render_first(env, page):
    env["login"]()
    p = page(hold=True)
    p.pg.wait_for_function("document.querySelectorAll('#aov-expanded tr.aov-row').length === 10")
    assert p.pg.locator("[data-bg-key]").count() == 0
    p.pg.wait_for_function("1")
    p.release()
    p.ready()
    assert p.pg.locator(f'#aov-expanded [data-bg-key="UA|{X}"]').count() == 1


def test_a_stale_answer_never_overwrites_a_newer_one(env, page):
    hub = env["login"]()
    p = page(hold=True)
    p.pg.wait_for_function("document.querySelectorAll('#aov-expanded tr.aov-row').length === 10")
    import time
    for _ in range(50):
        if p.held:
            break
        p.pg.wait_for_timeout(50)
    old = bg.read_overview("2026-12-01", "2026-12-12")[1]                   # the first read, answered late
    p.pg.evaluate("document.dispatchEvent(new CustomEvent('acl:watch-changed', {detail: {}}))")
    for _ in range(50):
        if len(p.held) >= 2:
            break
        p.pg.wait_for_timeout(50)
    hub.overview["buyers"] = [b for b in hub.overview["buyers"] if b["email"] != X]
    for c in hub.overview["countries"].values():
        c["buyers"] = [g for g in c["buyers"] if g["buyer_email"] != X]
    p.release(1)                                                            # newer answer first: no X
    p.release(0, old)                                                       # then the old one, with X
    p.ready()
    p.pg.wait_for_timeout(200)
    assert p.pg.locator(f'[data-bg-key$="|{X}"]').count() == 0
    del time


def test_a_snapshot_older_than_24h_says_data_from(env, page):
    env["login"]()
    p = page()
    p.ready()
    p.toggle("expanded", "UA", X)
    g = p.group("expanded", "UA", X)
    assert "data from 30h ago" in g.locator("tr.aov-row").nth(2).inner_text()
    assert "data from" not in g.locator("tr.aov-row").nth(0).inner_text()
    p.view("compact")
    p.toggle("compact", "UA", X)
    assert "data from 30h ago" in p.group("compact", "UA", X).locator(".aov-tile").nth(2).inner_text()


def test_the_local_map_is_byte_identical_after_render_expand_search_and_open(env, page):
    env["login"]()

    def snap():
        return {str(f.relative_to(env["tmp"])): hashlib.sha256(f.read_bytes()).hexdigest()
                for f in sorted(env["tmp"].rglob("*")) if f.is_file()}

    before = snap()
    p = page()
    p.ready()
    p.toggle("expanded", "UA", X)
    p.group("expanded", "UA", X).locator("tr.aov-row").nth(0).locator("[data-bg-camp]").click()
    p.pg.fill("#amap-search-all", "x1")
    p.pg.wait_for_timeout(200)
    p.group("expanded", "UA", X).locator("tr.aov-row").nth(0).locator("[data-bg-open]").click()
    expect(p.group("expanded", "UA", X).locator(".bg-open-msg").first).to_have_text("Opened.")
    assert snap() == before
    assert {path for path, _q in p.reqs} <= {"/api/buyer-groups/overview", "/api/buyer-groups/campaigns"}


def _lead_assign_api(hub):
    """Answers of T4's dashboard routes in the shapes lead_assign.js reads (src/web/lead_assign.py)."""
    def answer(page, route):
        u = urlparse(route.request.url)
        if u.path.endswith("/state"):
            body = {"ok": True, "role": "team_lead", "me": "lead@example.com", "owner": False,
                    "targets": [{"email": "lead@example.com", "name": "Lena Lead", "self": True},
                                {"email": W, "name": "Walt Buyer"}, {"email": X, "name": "Xena Buyer"},
                                {"email": Y, "name": "Yuri Buyer"}]}
        elif u.path.endswith("/accounts"):
            body = {"ok": True, "accounts": []}
        elif u.path.endswith("/send"):
            sent = json.loads(route.request.post_data or "{}")
            page.la_sent.append(sent)
            row = acc("Facebook_XD1", spend=5, leads=1, act="act_231", profile="prof-xd1")
            hub.overview["countries"]["DE"] = {
                "totals": {"accounts": 1, "active": 1, "issue": 0, "dead": 0, "spend": 5, "leads": 1},
                "buyers": [{"buyer_email": X, "counters": {"accounts": 1, "active": 1, "issue": 0, "dead": 0, "new": 0,
                                                           "unknown": 0, "spend": 5, "leads": 1, "ftd": 0},
                            "accounts": [row]}]}
            body = {"ok": True, "assigned": ["Facebook_XD1"], "changed": [X],
                    "results": [{"line": sent.get("text", ""), "state": "assigned", "account": "Facebook_XD1"}]}
        else:
            body = {"ok": False}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    return answer


def test_placeholder_opens_t4s_add_flow_with_the_buyer_locked_and_the_country_prefilled(env, page):
    """Issue line «With T4 present, the add flow opens with X locked and DE prefilled», end to end: T4's real
    lead_assign.js on the same Home, the click on T7's placeholder, T4's form, its send and the re-read it causes."""
    hub = env["login"]()
    p = page(lead_assign=_lead_assign_api(hub))
    p.ready()
    p.pg.wait_for_function("window.__aclLeadAssign && window.__aclLeadAssign.state.role === 'team_lead'")
    p.toggle("expanded", "DE", X)
    p.group("expanded", "DE", X).locator("[data-bg-add]").click()
    root = p.pg.locator("#la-root")
    expect(root).to_have_attribute("open", "")
    expect(p.pg.locator("#la-lock")).to_have_text("Fixed: Xena Buyer")
    assert p.pg.locator("#la-target").input_value() == X
    assert p.pg.locator("#la-target").is_disabled()
    expect(p.pg.locator("#la-country")).to_have_text("Lines without a country go to DE.")
    # the prefill is what is sent: a line without its own country goes to DE
    before = p.count("overview")
    p.pg.fill("#la-text", "Facebook_XD1")
    p.pg.click("#la-send")
    expect(p.pg.locator("#la-msg")).to_contain_text("Assigned 1 to Xena Buyer")
    assert p.la_sent == [{"target": X, "text": "Facebook_XD1", "country": "DE"}]
    # T4 fires acl:assignments-changed → one overview re-read → the placeholder becomes the new row
    p.pg.wait_for_function(f"!document.querySelector('#aov-expanded [data-bg-key=\"DE|{X}\"] [data-bg-add]')")
    p.ready()
    assert p.count("overview") == before + 1
    assert names_in(p.group("expanded", "DE", X), "tr.aov-row .aov-nm") == ["Facebook_XD1"]
    assert not p.errors


# ── review R1212B round 2 ────────────────────────────────────────────────────────────────────────────────────

def test_a_lead_whose_hub_goes_down_after_groups_sees_the_quiet_line(env, page):
    hub = env["login"]()
    p = page()
    p.ready()
    mb.forget_role()                                                    # e.g. the dashboard restarted meanwhile
    hub.down = True
    p.pg.evaluate("document.dispatchEvent(new CustomEvent('acl:watch-changed', {detail: {}}))")
    p.ready()
    expect(p.pg.locator("#bg-quiet")).to_be_visible()
    assert p.pg.locator("[data-bg-key]").count() == 0
    assert p.pg.locator("#aov-expanded tr.aov-row").count() == 10


@pytest.mark.parametrize("case", ["signed_out", "buyer_hub_down_role_unknown"])
def test_homes_that_must_look_as_today_never_show_the_quiet_line(env, page, monkeypatch, case):
    if case == "signed_out":
        env["login"]()
        monkeypatch.setattr(mb.user_accounts, "load_key", lambda: "")
    else:
        hub = env["login"](X, "buyer")
        hub.down = True                                                 # after a restart: no role cached yet
    today = page(js=False)
    expected = _aov_html(today)
    saved = {EX_KEY: json.dumps({"UA|" + X: 1}), CO_KEY: json.dumps({"UA|" + X: 1})}
    p = page(storage=saved)
    p.ready()
    assert p.pg.locator("#bg-quiet").is_hidden()
    assert _aov_html(p) == expected
    for key, value in saved.items():
        assert p.storage(key) == value


def test_search_hides_groups_without_a_hit(env, page):
    env["login"]()
    p = page()
    p.ready()
    p.pg.fill("#amap-search-all", "facebook_x1")
    p.pg.wait_for_timeout(200)
    assert p.group("expanded", "UA", X).is_visible()
    assert p.group("expanded", "UA", W).is_hidden()
    assert p.group("expanded", "UA", Y).is_hidden()
    assert p.group("expanded", "UA", "me").is_hidden()


def test_emptying_the_list_puts_todays_account_map_back(env, page):
    import re

    def squash(html):
        return re.sub(r">\s+<", "><", html)

    hub = env["login"]()
    for view in ("expanded", "compact"):
        legacy = {"acl.amap.open": json.dumps({"UA": 1}), "acl.aov.open": json.dumps({"PL": 1})}
        storage = {"acl.aov.view": view, **legacy,
                   EX_KEY: json.dumps({"UA|" + X: 1, "UA|me": 1}),
                   CO_KEY: json.dumps({"UA|" + X: 1})}
        today = page(js=False, storage=storage)
        expected = squash(_aov_html(today))
        p = page(storage=storage)
        p.ready()
        assert p.pg.locator("[data-bg-key]").count() > 0
        for key in (EX_KEY, CO_KEY):
            assert json.loads(p.storage(key))["UA|" + X] == 1
        saved = hub.overview
        hub.overview = {"range": saved["range"], "buyers": [], "countries": {}}
        p.pg.evaluate("document.dispatchEvent(new CustomEvent('acl:watch-changed', {detail: {}}))")
        p.ready()
        p.pg.wait_for_function("document.querySelectorAll('[data-bg-key]').length === 0")
        assert squash(_aov_html(p)) == expected
        assert p.pg.locator("#aov-expanded tr.aov-row").count() == 10
        assert json.loads(p.storage(EX_KEY)) == {"UA|me": 1}
        assert json.loads(p.storage(CO_KEY)) == {}
        for key, value in legacy.items():
            assert p.storage(key) == value
        hub.overview = saved

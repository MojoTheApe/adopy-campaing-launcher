"""ACL-3110: «Use landing» on the Landings stats searches in the account of the campaign open in the builder.

Real account_landings.js together with the other PROD row scripts (lqa_progress.js, account_limited_qa.js) in
Chromium. Every browser request is answered by a fake route; the test process may not reach the network.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
from pathlib import Path
from urllib.parse import parse_qs

import pytest

from src.analysis_agent import country_names

sync_api = pytest.importorskip("playwright.sync_api")

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src/web/static"
SCRIPTS = ("account_landings.js", "lqa_progress.js", "account_limited_qa.js")
TEMPLATE = (ROOT / "src/web/templates/report.html").read_text(encoding="utf-8")
_ROW = TEMPLATE[TEMPLATE.index("<div class=\"cb-preflight-row cb-landings\""):TEMPLATE.index("{# Account config row #}")]
# The real rules: the collapsed Account block hides its body; ad set / ad level hides the block in the drawer.
CSS = "\n".join(line for line in TEMPLATE.splitlines()
                if line.lstrip().startswith((".cb-preflight-collapsed", ".cbd-host[data-level=\"adset\"] .cb-preflight",
                                             ".cb-lqa")))
assert ".cb-preflight-collapsed .cb-preflight-body" in CSS and ".cbd-host[data-level=\"ad\"] .cb-preflight" in CSS


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """Loopback stays open (Windows asyncio and the Playwright driver use it); anything else fails."""
    real_connect, real_getaddrinfo = socket.socket.connect, socket.getaddrinfo

    def connect(self, address, *args, **kwargs):
        host = address[0] if isinstance(address, tuple) else None
        if host is not None:
            try:
                if not ipaddress.ip_address(host).is_loopback:
                    raise AssertionError(f"ACL-3110 tests must not reach the network: {address!r}")
            except ValueError:
                raise AssertionError(f"ACL-3110 tests must not reach the network: {address!r}") from None
        return real_connect(self, address, *args, **kwargs)

    def getaddrinfo(host, *args, **kwargs):
        if host not in (None, "localhost", "127.0.0.1", "::1"):
            raise AssertionError(f"ACL-3110 tests must not resolve {host!r}")
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


def _row(account, country_name):
    return (_ROW.replace("{{ acc_label | e }}", account).replace("{{ c.country | e }}", country_name)
            .replace("{{ ck | e }}", country_names.link_country_key(country_name))  # ACL-3225 T1
            .replace("{{ (pf.domain or '') | e }}", "root.example")
            .replace("{{ '1' if limited_qa_enabled() else '' }}", "1"))


def _form(key, account, country_name, open_body=False):
    body_cls = "cb-acc-body cb-acc-open" if open_body else "cb-acc-body"
    return (f'<div class="cb-acc-row"><div class="{body_cls}">'
            f'<form class="open-account-form" data-test="{key}" onsubmit="return false">'
            f'<div class="cb-preflight cb-preflight-collapsed"><button type="button" class="cb-preflight-toggle">Account</button>'
            f'<div class="cb-preflight-body">{_row(account, country_name)}</div></div>'
            f'<div class="cb-slot" id="slot-{key}"></div>'
            f'</form></div></div>')


# mx/A is first in the DOM: a label lookup ("first .cb-landings with account A") lands there, not in co/A.
# co/A is the expanded block and the first row of Colombia; the builder has co/B open.
BODY = (
    '<button type="button" class="sidebar-country-btn" data-country="co"><img class="cflag" alt="">Colombia</button>'
    '<button type="button" class="sidebar-country-btn" data-country="mx">Mexico</button>'
    '<a class="sidebar-link" data-view="country-co-manage" href="#" onclick="window.went=1;return false">Manage</a>'
    '<div class="cbd-host" data-level="campaign" style="height:4000px">'
    + _form("mx-A", "A", "Mexico")
    + '<details class="manage-builder" id="manage-builder-co" open>'
    + _form("co-A", "A", "Colombia", open_body=True)
    + _form("co-B", "B", "Colombia")
    + '</details></div>'
)

FAKES = """
window.__activeKey = 'co-B';
window.__active = function () {
  var key = window.__activeKey;
  if (!key) return null;
  var parts = key.split('-');
  return {id: 'c1', name: 'Draft 1', account: parts[1], country: parts[0],
          countryName: parts[0] === 'co' ? 'Colombia' : 'Mexico',
          slot: document.getElementById('slot-' + key), level: 'campaign'};
};
window.__setLevels = [];
window.cbTree = {
  active: function () { return window.__active(); },
  level: function () { return document.querySelector('.cbd-host').getAttribute('data-level'); },
  setLevel: function (lvl) { window.__setLevels.push(lvl); document.querySelector('.cbd-host').setAttribute('data-level', lvl); }
};
window.__drawer = 0;
window.cbDrawer = {open: function () { window.__drawer += 1; }, isOpen: function () { return window.__drawer > 0; }};
window.__ensureCalls = 0;
window.__lazy = false;
window.aclBuilderLazy = {
  isLazy: function () { return window.__lazy; },
  ensure: function () { window.__ensureCalls += 1; return Promise.resolve(false); }
};
"""


def _card(lid, title):
    return {"id": lid, "title": title, "count": 1, "url": f"https://lp.example.com/{title}", "domain": "lp.example.com",
            "path": f"/{title}", "template": "react_x", "language": "en", "status": None, "page_type": "funnel"}


class Env:
    def __init__(self, page):
        self.page = page
        self.searches = []      # form fields of every /api/jcloud/landings/search
        self.ops = []           # (op, account_label) of every /api/account-landings
        self.errors = []
        self.fail_search = False   # False, True (500 + {ok:false} JSON) or "abort" (network error)

    def route(self, r):
        url = r.request.url
        fields = {k: v[0] for k, v in parse_qs(r.request.post_data or "").items()}
        if "multipart" in (r.request.headers.get("content-type") or ""):
            fields = dict(re.findall(r'name="([^"]+)"\r\n\r\n(.*?)\r\n--', r.request.post_data or "", re.S))
        status, body = 200, {}
        if url.endswith("/api/jcloud/landings/search"):
            self.searches.append(fields)
            if self.fail_search == "abort":
                return r.abort()
            if self.fail_search:
                status, body = 500, {"ok": False, "message": "Search failed. Try again."}
            else:
                body = {"ok": True, "state": "ready", "searched_as": "path", "page": 1,
                        "items": [_card(1, "aaa"), _card(2, "bbb")], "total": 2, "matching_landings": 2,
                        "has_more": False, "snapshot_id": "s", "complete": True, "unclassified_count": 0}
        elif url.endswith("/api/account-landings"):
            op = fields.get("op", "get")
            self.ops.append((op, fields.get("account_label")))
            body = {"ok": True, "landings": []}
            if op == "add":
                body["landings"] = [dict(json.loads(fields["landing"]), percent=100)]
        elif url.endswith("/api/buyers"):
            body = {"buyers": ["Buyer One"], "default": "Buyer One"}
        elif "/api/limited-qa/requests" in url:
            body = {"requests": []}
        elif "/api/" in url:
            body = {}
        else:
            return r.fulfill(content_type="text/html", body="<!doctype html><html><body></body></html>")
        r.fulfill(status=status, content_type="application/json", body=json.dumps(body))

    # helpers
    def use(self, variant="aipl_en_1_lp", country="co"):
        return self.page.evaluate("([c, v]) => cbUseLandingFromStats(c, v)", [country, variant])

    def q(self, key):
        return self.page.locator(f'form[data-test="{key}"] [data-landings-query]')

    def search_open(self, key):
        return self.page.evaluate(
            f"!document.querySelector('form[data-test=\"{key}\"] [data-landings-search]').hidden")

    def note(self):
        n = self.page.locator(".cb-landing-use-note")
        return n.inner_text() if n.count() else ""

    def gets(self):
        return [a for op, a in self.ops if op == "get"]

    def untouched(self):
        """No drawer, no level switch, every Account block still collapsed."""
        assert self.page.evaluate("window.__drawer") == 0
        assert self.page.evaluate("window.__setLevels") == []
        assert self.page.evaluate("document.querySelectorAll('.cb-preflight:not(.cb-preflight-collapsed)').length") == 0

    def until(self, predicate, what, timeout_s=5.0):
        for _ in range(int(timeout_s / 0.05)):
            if predicate():
                return
            self.page.wait_for_timeout(50)
        raise AssertionError(f"not reached: {what}")

    def results_shown(self, key):
        self.page.locator(f'form[data-test="{key}"] [data-landing-id]').first.wait_for()


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as pw:
        try:
            b = pw.chromium.launch(executable_path=os.environ.get("ACL_BROWSER_EXECUTABLE") or None)
        except sync_api.Error as exc:
            pytest.skip(f"no browser: {exc}")
        yield b
        b.close()


@pytest.fixture
def env(browser):
    ctx = browser.new_context()
    pg = ctx.new_page()
    e = Env(pg)
    pg.on("pageerror", lambda err: e.errors.append(str(err)))
    ctx.route("**/*", e.route)
    pg.goto("http://acl.test/")
    pg.set_content(f"<style>{CSS}</style>{BODY}")
    pg.add_script_tag(content=FAKES)
    for name in SCRIPTS:
        pg.add_script_tag(content=(STATIC / name).read_text(encoding="utf-8"))
    pg.wait_for_function("document.querySelectorAll('.cb-landings').length === 3"
                         " && [...document.querySelectorAll('.cb-landings')].every(r => r._landingsOpen)")
    pg.wait_for_timeout(200)  # IntersectionObserver settles: the collapsed blocks are not loaded
    yield e
    ctx.close()


def test_use_landing_searches_in_the_selected_campaigns_account(env):
    """REQ1, REQ2, R1, R2: co/B is open in the builder; the expanded co/A and the first row lose."""
    assert env.use() is True
    env.results_shown("co-B")
    assert env.q("co-B").input_value() == "aipl_en_1_lp" and env.q("co-B").is_visible()
    assert not env.search_open("co-A") and not env.search_open("mx-A")
    assert [s["query"] for s in env.searches] == ["aipl_en_1_lp"]
    assert env.page.evaluate("window.went") is None           # the stats page stays put
    assert env.page.evaluate("window.__drawer") == 1
    assert env.page.evaluate(
        "document.querySelector('form[data-test=\"co-B\"] .cb-preflight').classList.contains('cb-preflight-collapsed')"
    ) is False
    env.page.locator('form[data-test="co-B"] [data-landing-id]').first.locator("[data-landing-select]").click()
    env.until(lambda: ("add", "B") in env.ops, "add posted for B")
    assert [o for o in env.ops if o[0] == "add"] == [("add", "B")]
    assert not env.errors, env.errors


def test_same_label_in_another_country_is_not_used(env):
    """R1: the exact root of the open campaign, not the first block with the same account label."""
    env.page.evaluate("window.__activeKey = 'co-A'")
    assert env.use() is True
    env.results_shown("co-A")
    assert env.q("co-A").input_value() == "aipl_en_1_lp"
    assert not env.search_open("mx-A") and not env.search_open("co-B")
    assert not env.errors, env.errors


def test_no_selected_campaign_shows_a_message_and_searches_nothing(env):
    """REQ3, R3: no silent fallback to the expanded block or the first row."""
    env.page.evaluate("window.__activeKey = null")
    before = list(env.gets())
    assert env.use() is False
    assert "Open a Colombia campaign in the builder first" in env.note()
    env.page.wait_for_timeout(300)
    assert env.searches == []
    assert env.gets() == before
    assert not any(env.search_open(k) for k in ("co-A", "co-B", "mx-A"))
    assert env.page.evaluate("window.went") is None
    env.untouched()
    assert env.page.get_attribute(".cb-landing-use-note", "role") == "status"
    assert not env.errors, env.errors


def test_campaign_of_another_country_shows_a_message(env):
    env.page.evaluate("window.__activeKey = 'mx-A'")
    assert env.use() is False
    note = env.note()
    assert "Mexico" in note and "Colombia" in note
    env.page.wait_for_timeout(300)
    assert env.searches == []
    env.untouched()
    assert not any(env.search_open(k) for k in ("co-A", "co-B", "mx-A"))
    assert not env.errors, env.errors


def test_missing_or_throwing_tree_is_a_message_not_an_error(env):
    """Guard (may pass on main): no uncaught error from the onclick."""
    env.page.evaluate("window.__keep = window.cbTree; delete window.cbTree")
    assert env.use() is False
    assert "Open a Colombia campaign" in env.note()
    env.page.evaluate("window.cbTree = {active: function () { throw new Error('boom'); }}")
    assert env.use() is False
    assert "could not report the open campaign" in env.note()
    env.page.wait_for_timeout(300)
    assert env.searches == []
    assert not env.errors, env.errors


def test_repeat_press_opens_one_search(env):
    """REQ5: the same Variant while that search is open sends no second request."""
    assert env.use() is True
    assert env.use() is True
    env.results_shown("co-B")
    assert env.use() is True
    env.page.wait_for_timeout(300)
    assert len(env.searches) == 1
    assert not env.errors, env.errors


def test_lazy_country_says_open_a_campaign_and_fetches_nothing(env):
    """New REQ4: a lazy builder has no open campaign; no ensure() fetch."""
    env.page.evaluate("window.__lazy = true; window.__activeKey = null")
    assert env.use() is False
    assert "Open a Colombia campaign in the builder first" in env.note()
    assert env.page.evaluate("window.__ensureCalls") == 0
    assert env.searches == []
    assert not env.errors, env.errors


def test_old_lazy_loop_is_gone(env):
    """F2: ensure() resolving false used to re-call itself forever."""
    env.page.set_content(f"<style>{CSS}</style>"
                         '<button type="button" class="sidebar-country-btn" data-country="co">Colombia</button>'
                         '<details id="manage-builder-co" data-lazy-builder></details>')
    env.page.add_script_tag(content=FAKES)
    env.page.evaluate("window.__lazy = true; window.__activeKey = null")
    for name in SCRIPTS:
        env.page.add_script_tag(content=(STATIC / name).read_text(encoding="utf-8"))
    env.use()
    env.page.wait_for_timeout(1000)
    assert env.page.evaluate("window.__ensureCalls") == 0
    assert env.searches == []
    assert "Open a Colombia campaign" in env.note()
    assert not env.errors, env.errors


def test_search_button_and_retries_are_not_blocked_by_the_repeat_guard(env):
    """REQ6, R5: the guard lives only in Use landing's prefill path."""
    assert env.use() is True
    env.results_shown("co-B")
    form = env.page.locator('form[data-test="co-B"]')
    form.locator("[data-landings-go]").click()
    env.until(lambda: len(env.searches) == 2, "Search button searches")
    env.results_shown("co-B")   # ACL-3537: пока тот же поиск идёт, повторное нажатие не начинает второй
    env.q("co-B").press("Enter")
    env.until(lambda: len(env.searches) == 3, "Enter searches")
    form.locator("[data-landings-close]").click()
    assert env.use() is True
    env.until(lambda: len(env.searches) == 4, "Use landing after Close searches")
    assert env.use("other_variant") is True
    env.until(lambda: len(env.searches) == 5, "another Variant searches")
    assert env.searches[-1]["query"] == "other_variant"
    env.fail_search = True
    assert env.use("third") is True
    env.until(lambda: len(env.searches) == 6, "failing search sent")
    form.locator("[data-landing-note]", has_text="Search failed").wait_for()
    env.fail_search = False
    assert env.use("third") is True
    env.until(lambda: len(env.searches) == 7, "Use landing after a failed search searches again")
    assert not env.errors, env.errors


def test_ad_level_switches_to_campaign_level_so_the_picker_is_visible(env):
    """Builder check 1 (Q4): the drawer's ad set / ad level hides the Account block."""
    env.page.evaluate("document.querySelector('.cbd-host').setAttribute('data-level', 'ad')")
    assert env.use() is True
    assert env.page.evaluate("window.__setLevels") == ["campaign"]
    env.results_shown("co-B")
    assert env.q("co-B").is_visible()
    assert not env.errors, env.errors


def test_campaign_level_is_left_alone(env):
    assert env.use() is True
    assert env.page.evaluate("window.__setLevels") == []
    assert not env.errors, env.errors


def test_generate_and_keitaro_untouched_by_use_landing(env):
    """Guard (may pass on main): R6, all row scripts loaded together."""
    state = ("[...document.querySelectorAll('.cb-landings')].map(r => ["
             "r.querySelector('[data-lqa-open]').disabled, r.querySelector('[data-keitaro]').hidden,"
             "r.querySelector('[data-lqa]').hidden])")
    before = env.page.evaluate(state)
    assert env.use() is True
    env.results_shown("co-B")
    assert env.page.evaluate(state) == before
    assert not env.errors, env.errors


def test_lazy_country_wins_even_if_a_campaign_seems_open(env):
    """New REQ4 on its own: the isLazy branch, not the no-campaign branch."""
    env.page.evaluate("window.__lazy = true")
    assert env.use() is False
    assert "Open a Colombia campaign in the builder first" in env.note()
    env.page.wait_for_timeout(300)
    assert env.page.evaluate("window.__ensureCalls") == 0
    assert env.searches == []
    env.untouched()
    assert not env.errors, env.errors


def test_network_error_does_not_block_the_next_use_landing(env):
    """REQ6: the .catch branch (aborted request / HTML 502) also resets the repeat guard."""
    env.fail_search = "abort"
    assert env.use() is True
    env.until(lambda: len(env.searches) == 1, "aborted search sent")
    env.page.locator('form[data-test="co-B"] [data-landing-note]', has_text="Search failed").wait_for()
    env.fail_search = False
    assert env.use() is True
    env.until(lambda: len(env.searches) == 2, "Use landing after a network error searches again")
    env.results_shown("co-B")
    assert not env.errors, env.errors


def test_edited_query_is_replaced_and_searched_again(env):
    """REQ6: the person changed the text without searching; Use landing puts the Variant back and searches."""
    assert env.use() is True
    env.results_shown("co-B")
    env.q("co-B").fill("something else")
    assert env.use() is True
    env.until(lambda: len(env.searches) == 2, "second search")
    assert env.q("co-B").input_value() == "aipl_en_1_lp"
    assert env.searches[-1]["query"] == "aipl_en_1_lp"
    assert not env.errors, env.errors


def test_slot_outside_an_account_form_is_a_message_not_another_account(env):
    """R1: no form for the open campaign → a note; never a fallback to a block found some other way."""
    env.page.evaluate("var d = document.createElement('div'); d.id = 'stray'; document.body.appendChild(d);"
                      "window.__active = function () { return {account: 'B', country: 'co', countryName: 'Colombia',"
                      " slot: document.getElementById('stray')}; }")
    assert env.use() is False
    assert "not available for B" in env.note()
    env.page.wait_for_timeout(300)
    assert env.searches == []
    assert not any(env.search_open(k) for k in ("co-A", "co-B", "mx-A"))
    env.untouched()
    assert not env.errors, env.errors


def test_names_only_mode_still_opens_the_picker_and_says_how_to_see_it(env):
    """Builder check 1: the editor column is hidden; the search runs, the note explains."""
    env.page.add_style_tag(content='form[data-test="co-B"] .cb-landings { display: none; }')
    assert env.use() is True
    assert "names only" in env.note()
    env.until(lambda: len(env.searches) == 1, "search sent")
    assert not env.errors, env.errors


def test_the_note_never_takes_clicks_and_goes_away_on_success(env):
    """Isolation: the note sits over the bottom-centre banners; clicks pass through. A later success hides it."""
    env.page.evaluate("window.__activeKey = null")
    assert env.use() is False
    assert env.page.evaluate("getComputedStyle(document.querySelector('.cb-landing-use-note')).pointerEvents") == "none"
    env.page.evaluate("window.__activeKey = 'co-B'")
    assert env.use() is True
    assert env.page.locator(".cb-landing-use-note").is_hidden()
    assert not env.errors, env.errors

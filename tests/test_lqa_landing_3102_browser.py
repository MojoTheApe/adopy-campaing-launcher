"""ACL-3102: the landing check in the browser — Generate panel, Keitaro block, /limited-qa page.

Real scripts (the full PROD script set of the Landings row), fake routes only, a fake page clock.
Made-up domains only.
"""
from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.web import app as web_app
from tests.test_keitaro_link_3045 import (
    LINK, LISTEN, Panel, RESULT, T0, _at, _panel_page, _run, _settle, _until)
from tests.test_acl3177_keitaro_link_browser import Fake as KeitaroFake
from tests.test_acl3177_keitaro_link_browser import _body, _create, _open_kt
from tests.test_limited_qa import enable

ROOT = Path(__file__).resolve().parents[1]
LP = "https://root.example/a"
PROD = ("account_landings.js", "lqa_progress.js", "lqa_landing.js", "account_limited_qa.js",
        "account_keitaro_link.js")
NO_LANDING = tuple(name for name in PROD if name != "lqa_landing.js")
BROKEN = ("window.aclLqaLanding = {state: function () { throw new Error('broken'); },"
          " text: function () { throw new Error('broken'); }, needsPoll: function () { throw new Error('broken'); },"
          " keitaroMode: function () { throw new Error('broken'); }};")
MARKUP = ("window.aclLqaLanding = {state: function () { return 'not_ready'; },"
          " text: function () { return {text: '<b data-x>bold</b>', bad: true, checkAgain: false}; },"
          " needsPoll: function () { return false; }, keitaroMode: function () { return 'warn'; }};")
GO = "document.querySelector('[data-keitaro-go]').textContent"
WARN = "document.querySelector('[data-keitaro-landing-warn]')"
LANDING = "document.querySelector('[data-lqa-landing]')"


def _check(state, *, http_status=404, auto=True, reason=None, host=None, age=None):
    return {"state": state, "auto": auto, "checked_at": _at(-5), "attempts": 1, "next_at": _at(25),
            "results": [{"url": LP, "state": state, "http_status": http_status, "reason": reason,
                         "location_host": host, "cdn": {"cache_status": "HIT" if age else None, "age": age}}]}


def _done(rid=None, **check):
    extra = {"request_id": rid} if rid else {}
    return _run(status="succeeded", result_urls=[LP], landing_check=_check(**check), **extra)


class LandingPanel(Panel):
    """Panel plus the manual route, registered first (B9: Panel.route reads any …/<x> as a status read)."""

    def __init__(self, rows):
        super().__init__(rows)
        self.manual = []
        self.on_manual = None  # called with the request id before the manual route answers

    def route(self, r):
        if r.request.url.endswith("/landing-check") and r.request.method == "POST":
            rid = r.request.url.rsplit("/", 2)[1]
            self.manual.append(rid)
            if self.on_manual:
                self.on_manual(rid)
            row = next(row for row in self.rows if row["request_id"] == rid)
            return r.fulfill(content_type="application/json", body=json.dumps(row))
        return super().route(r)


def _open(sync_api, pw, fake, scripts=PROD):
    browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=scripts, clock_time=T0)
    page.get_by_role("button", name="Generate").click()
    return browser, page, errors


# ── (a)–(d), (h): what the panel and the Keitaro block say ────────────────────────────────────


@pytest.mark.parametrize("check, line, go, warned", [
    (dict(state="not_ready"), "page not reachable (HTTP 404) yet — checking again every 30 s",
     "Create tracking link anyway", True),
    (dict(state="ok", http_status=200), "Done · page opens (HTTP 200)", "Create tracking link", False),
    (dict(state="error", http_status=None, reason="timeout"), "Could not check the page (timeout). Open it yourself.",
     "Create tracking link", False),
    (dict(state="cdn_stale", age=720), "visitors still get an old cached 404 from the CDN (age 12 min)",
     "Create tracking link anyway", True),
    (dict(state="skipped", http_status=None, reason="outside_domain"),
     "Not checked: the link is outside the account domain.", "Create tracking link", False),
    (dict(state="not_ready", http_status=302, reason="redirect_elsewhere", host="other-site.test"),
     "page redirects to other-site.test yet", "Create tracking link anyway", True),
    (dict(state="checking", http_status=None), "Created · checking that the page opens…", "Create tracking link", False),
    (dict(state="not_checked", http_status=None, auto=False), "The page was not checked.", "Create tracking link", False),
    (dict(state="not_ready", http_status=None, reason="ssl"), "not reachable (no valid HTTPS certificate)",
     "Create tracking link anyway", True),
], ids=["not-ready", "ok", "error", "cdn-stale", "skipped", "redirect", "checking", "not-checked", "ssl"])
def test_panel_and_keitaro_texts(check, line, go, warned):
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = LandingPanel([_done(**check)])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _open(sync_api, pw, fake)
        _settle(page, f"!!{LANDING}")
        assert line in page.evaluate(f"{LANDING}.textContent")
        assert LP in page.evaluate(RESULT)  # the link stays in every state
        assert page.evaluate(GO) == go
        assert page.evaluate(f"!!{WARN}") is warned
        if warned:
            warning = page.evaluate(f"{WARN}.textContent")
            assert "404" in warning or "redirects to other-site.test" in warning or "HTTPS" in warning
        assert page.get_by_role("button", name="Create landing pages").is_enabled()
        assert not errors, errors
        browser.close()


def test_markup_in_host_renders_as_text():
    sync_api = pytest.importorskip("playwright.sync_api")
    row = _done(state="not_ready", http_status=302, reason="redirect_elsewhere", host="<img src=x onerror=alert(1)>")
    row["landing_check"]["results"][0]["reason"] = "<img src=x onerror=window.__x=1>"
    fake = LandingPanel([row])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _open(sync_api, pw, fake)
        _settle(page, f"!!{LANDING}")
        assert page.evaluate("document.querySelectorAll('[data-lqa-result] img, [data-keitaro] img').length") == 0
        # neither the host nor the reason passes its rule: the line falls back to the HTTP code
        line = page.evaluate(f"{LANDING}.textContent")
        assert "not reachable (HTTP 302)" in line and "<img" not in line
        assert page.evaluate("window.__x === undefined")
        assert not errors, errors
        browser.close()


def test_keitaro_button_returns_to_normal_when_the_page_opens():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = LandingPanel([_done(state="not_ready")])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _open(sync_api, pw, fake)
        _settle(page, f"{GO} === 'Create tracking link anyway'")
        fake.rows = [_done(state="ok", http_status=200)]
        page.clock.run_for(30000)
        _settle(page, f"{GO} === 'Create tracking link'")
        assert page.evaluate(f"!{WARN}")
        assert not errors, errors
        browser.close()


# ── (e): polling ──────────────────────────────────────────────────────────────────────────────


def test_polls_every_30s_while_not_ready_and_stops_on_ok():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = LandingPanel([_done(state="not_ready")])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _open(sync_api, pw, fake)
        _until(page, lambda: fake.count() >= 1)
        page.wait_for_timeout(200)
        assert fake.count() == 1
        page.clock.run_for(29000)
        page.wait_for_timeout(100)
        assert fake.count() == 1
        page.clock.run_for(1000)
        _until(page, lambda: fake.count() >= 2)
        page.wait_for_timeout(200)  # the answer is painted and the next timer armed before the clock moves
        fake.rows = [_done(state="ok", http_status=200)]
        lists = fake.lists
        page.clock.run_for(30000)
        _until(page, lambda: fake.lists > lists)  # the list already says ok: no status read is needed
        _settle(page, f"{LANDING} && {LANDING}.textContent.startsWith('Done')")
        lists = fake.lists
        page.clock.run_for(120000)
        page.wait_for_timeout(100)
        assert (fake.count(), fake.lists) == (2, lists)
        assert not errors, errors
        browser.close()


def test_polling_stops_on_close():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = LandingPanel([_done(state="not_ready")])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _open(sync_api, pw, fake)
        _until(page, lambda: fake.count() >= 1)
        page.click("[data-lqa-close]")
        page.clock.run_for(120000)
        page.wait_for_timeout(100)
        assert fake.count() == 1
        browser.close()


def test_after_the_window_no_poll_and_check_again_calls_the_manual_route_once():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = LandingPanel([_done(state="not_ready", auto=False)])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _open(sync_api, pw, fake)
        _settle(page, f"!!{LANDING}")
        text = page.evaluate(f"{LANDING}.textContent")
        assert "30 min after the automation finished. Ask the landing team." in text
        lists = fake.lists
        page.clock.run_for(120000)
        page.wait_for_timeout(100)
        assert (fake.count(), fake.lists) == (0, lists)  # outside the window nothing polls
        fake.on_manual = lambda rid: fake.rows.__setitem__(0, _done(state="checking", http_status=None, auto=False))
        page.get_by_role("button", name="Check again").click()
        _until(page, lambda: len(fake.manual) >= 1)
        _settle(page, f"{LANDING} && {LANDING}.textContent.startsWith('Created · checking')")
        page.wait_for_timeout(200)
        assert fake.manual == [fake.rows[0]["request_id"]]
        # the running check is polled until its result arrives
        fake.rows = [_done(state="ok", http_status=200, auto=False)]
        page.clock.run_for(30000)
        _settle(page, f"{LANDING} && {LANDING}.textContent.startsWith('Done · page opens')")
        lists = fake.lists
        page.clock.run_for(120000)
        page.wait_for_timeout(100)
        assert fake.lists == lists
        assert not errors, errors
        browser.close()


def test_old_record_is_not_polled():
    sync_api = pytest.importorskip("playwright.sync_api")
    row = _run(status="succeeded", result_urls=[LP], landing_check={
        "state": "not_checked", "auto": False, "next_at": None, "checked_at": None, "attempts": 0, "results": []})
    fake = LandingPanel([row])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _open(sync_api, pw, fake)
        _settle(page, f"!!{LANDING}")
        page.clock.run_for(120000)
        page.wait_for_timeout(100)
        assert fake.count() == 0
        assert page.evaluate(GO) == "Create tracking link"
        browser.close()


def test_running_steps_tick_while_an_earlier_ready_row_waits_for_its_landing():
    sync_api = pytest.importorskip("playwright.sync_api")
    earlier = _done(rid="550e8400-e29b-41d4-a716-446655440000", state="not_ready")
    earlier["created_at"] = _at(-600)
    fake = LandingPanel([_run(), earlier])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _open(sync_api, pw, fake)
        _settle(page, f"{RESULT}.includes('elapsed')")
        _settle(page, f"!!document.querySelector('[data-lqa-landing=\"{earlier['request_id']}\"]')")
        first = page.evaluate(RESULT)
        page.clock.run_for(1000)
        page.wait_for_timeout(50)
        assert page.evaluate(RESULT) != first  # the timer still ticks
        assert page.evaluate(GO) == "Create tracking link anyway"  # (f) the earlier one is still offered, warned
        assert fake.count(earlier["request_id"]) >= 1
        assert not errors, errors
        browser.close()


def test_newer_failed_request_keeps_the_earlier_ready_one_in_warn_mode():
    sync_api = pytest.importorskip("playwright.sync_api")
    earlier = _done(rid="550e8400-e29b-41d4-a716-446655440000", state="not_ready")
    earlier["created_at"] = _at(-600)
    fake = LandingPanel([_run(status="failed", error="Copy failed."), earlier])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _open(sync_api, pw, fake)
        _settle(page, f"{GO} === 'Create tracking link anyway'")
        assert "Earlier request for this country:" in page.evaluate(RESULT)
        assert not errors, errors
        browser.close()


# ── (g): module missing or broken → today's panel ─────────────────────────────────────────────


@pytest.mark.parametrize("scripts", [NO_LANDING, NO_LANDING[:2] + (BROKEN,) + NO_LANDING[2:]], ids=["missing", "broken"])
def test_panel_as_today_without_a_working_module(scripts):
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = LandingPanel([_done(state="not_ready")])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _open(sync_api, pw, fake, scripts=scripts)
        _settle(page, f"{RESULT}.startsWith('Done')")
        assert page.evaluate(f"!{LANDING}") and page.evaluate(GO) == "Create tracking link"
        assert page.evaluate(f"!{WARN}")
        page.clock.run_for(120000)
        page.wait_for_timeout(100)
        assert fake.count() == 0
        assert page.get_by_role("button", name="Create landing pages").is_enabled()
        assert not errors, errors
        browser.close()


# ── (i): /limited-qa ──────────────────────────────────────────────────────────────────────────


def _lqa_page(monkeypatch, rows_fn, module="real"):
    sync_api = pytest.importorskip("playwright.sync_api")
    enable(monkeypatch)
    html = TestClient(web_app.app, base_url="http://localhost").get("/limited-qa").text
    assert '/static/lqa_landing.js' in html
    if module != "real":
        html = html.replace('/static/lqa_landing.js', '/stub/lqa_landing.js')
    static = Path(web_app.__file__).parent / "static"
    state = {"calls": [], "manual": []}

    def route(r):
        url, method = r.request.url, r.request.method
        if url == "http://acl.test/limited-qa":
            return r.fulfill(content_type="text/html", body=html)
        if url.endswith("/stub/lqa_landing.js"):
            return r.fulfill(status=404, body="") if module == "missing" else r.fulfill(
                content_type="text/javascript", body=MARKUP if module == "markup" else BROKEN)
        if "/static/" in url:
            name = url.rsplit("/", 1)[1]
            if name.endswith(".js"):
                return r.fulfill(content_type="text/javascript", body=(static / name).read_text(encoding="utf-8"))
            return r.fulfill(body="")
        body, status = {}, 200
        if url.endswith("/landing-check") and method == "POST":
            rid = url.rsplit("/", 2)[1]
            state["manual"].append(rid)
            body = next(row for row in rows_fn() if row["request_id"] == rid)
            if state.get("manual_answer"):
                status, extra = state["manual_answer"]
                body = {**body, **extra}
        elif url.endswith("/api/buyers"):
            body = {"buyers": ["Manager A"], "default": "Manager A"}
        elif url.endswith("/api/limited-qa/requests"):
            body = {"requests": rows_fn()}
        elif "/api/limited-qa/requests/" in url:
            rid = url.rsplit("/", 1)[1]
            state["calls"].append(rid)
            body = next(row for row in rows_fn() if row["request_id"] == rid)
        r.fulfill(status=status, content_type="application/json", body=json.dumps(body))

    pw = sync_api.sync_playwright().start()
    try:
        browser = pw.chromium.launch()
    except sync_api.Error as exc:
        pw.stop()
        pytest.skip(f"no browser: {exc}")
    page = browser.new_page()
    page.clock.install(time=T0 - timedelta(seconds=1))
    page.clock.pause_at(T0)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/*", route)
    page.goto("http://acl.test/limited-qa")

    def close():
        browser.close()
        pw.stop()

    return page, state, errors, close


def _wait(page, ready):
    for _ in range(250):
        if ready():
            return
        page.wait_for_timeout(20)
    raise AssertionError("not reached")


def test_limited_qa_page_rows_and_polling(monkeypatch):
    rows = {"value": [_done(state="not_ready", host="<b>x</b>")]}
    page, state, errors, close = _lqa_page(monkeypatch, lambda: rows["value"])
    try:
        _wait(page, lambda: page.evaluate("!!document.querySelector('[data-landing]')"))
        line = page.evaluate("document.querySelector('[data-landing]').textContent")
        assert "page not reachable (HTTP 404) yet — checking again every 30 s" in line
        assert page.evaluate("document.querySelectorAll('#request-list b').length") == 0
        _wait(page, lambda: len(state["calls"]) >= 1)
        page.wait_for_timeout(200)
        page.clock.run_for(29000)
        page.wait_for_timeout(100)
        assert len(state["calls"]) == 1
        page.clock.run_for(1000)
        _wait(page, lambda: len(state["calls"]) >= 2)
        page.wait_for_timeout(200)
        rows["value"] = [_done(state="ok", http_status=200)]
        page.clock.run_for(30000)
        _wait(page, lambda: "Done · page opens" in page.evaluate("document.querySelector('#request-list').textContent"))
        calls = len(state["calls"])
        page.clock.run_for(120000)
        page.wait_for_timeout(100)
        assert len(state["calls"]) == calls
        assert not errors, errors
    finally:
        close()


def test_limited_qa_page_check_again(monkeypatch):
    rows = [_done(state="cdn_stale", age=720, auto=False)]
    page, state, errors, close = _lqa_page(monkeypatch, lambda: rows)
    try:
        _wait(page, lambda: page.evaluate("!!document.querySelector('[data-check-again]')"))
        assert "Ask the landing team to clear the cache." in page.evaluate(
            "document.querySelector('[data-landing]').textContent")
        page.clock.run_for(25000)  # review S1: the button waits out next_at (checked 5 s before T0)
        _wait(page, lambda: page.evaluate("!document.querySelector('[data-check-again]').disabled"))
        page.click("[data-check-again]")
        _wait(page, lambda: len(state["manual"]) == 1)
        assert state["calls"] == []
        assert not errors, errors
    finally:
        close()


@pytest.mark.parametrize("module", ["missing", "broken"])
def test_limited_qa_page_without_a_working_module(monkeypatch, module):
    rows = [_done(state="not_ready")]
    page, state, errors, close = _lqa_page(monkeypatch, lambda: rows, module=module)
    try:
        _wait(page, lambda: page.evaluate("!!document.querySelector('article.request')"))
        assert page.evaluate("!document.querySelector('[data-landing]')")
        page.clock.run_for(120000)
        page.wait_for_timeout(100)
        assert state["calls"] == []
        assert not errors, errors
    finally:
        close()


def test_templates_load_lqa_landing_before_consumers():
    report = (ROOT / "src/web/templates/report.html").read_text(encoding="utf-8")
    page = (ROOT / "src/web/templates/limited_qa.html").read_text(encoding="utf-8")
    tag = 'src="/static/lqa_landing.js"'
    assert report.index(tag) < report.index('src="/static/account_limited_qa.js"')
    assert report.index(tag) < report.index('src="/static/account_keitaro_link.js"')
    assert page.index(tag) < page.index('src="/static/limited_qa.js"')
    assert '<script src="/static/lqa_landing.js" defer></script>' in page
    assert LISTEN  # the 3045 harness listener is shared


def test_limited_qa_page_escapes_the_module_text(monkeypatch):
    rows = [_done(state="not_ready")]
    page, state, errors, close = _lqa_page(monkeypatch, lambda: rows, module="markup")
    try:
        _wait(page, lambda: page.evaluate("!!document.querySelector('[data-landing]')"))
        assert page.evaluate("document.querySelector('[data-landing]').textContent") == "<b data-x>bold</b>"
        assert page.evaluate("document.querySelectorAll('[data-x]').length") == 0
        assert not errors, errors
    finally:
        close()


def test_panel_uses_text_only_for_the_module_text():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = LandingPanel([_done(state="not_ready")])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _open(sync_api, pw, fake, scripts=NO_LANDING[:2] + (MARKUP,) + NO_LANDING[2:])
        _settle(page, f"!!{LANDING} && !!{WARN}")
        assert page.evaluate(f"{LANDING}.textContent") == "<b data-x>bold</b>"
        assert page.evaluate(f"{WARN}.textContent") == "<b data-x>bold</b>"
        assert page.evaluate("document.querySelectorAll('[data-x]').length") == 0
        assert not errors, errors
        browser.close()


def test_create_tracking_link_anyway_really_creates_the_link():
    sync_api = pytest.importorskip("playwright.sync_api")
    ready = _done(state="not_ready")
    fake = KeitaroFake([ready])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, body=_body())
        _open_kt(page)
        _settle(page, f"{GO} === 'Create tracking link anyway'")
        _create(page)
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        assert [(b["source"], b.get("request_id")) for b in fake.links] == [("generated", ready["request_id"])]
        assert not errors, errors
        browser.close()


def test_failed_refresh_of_a_finished_row_is_said():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = LandingPanel([_done(state="not_ready")])
    fake.fail.add(fake.rows[0]["request_id"])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _open(sync_api, pw, fake)
        _settle(page, f"{LANDING} && {LANDING}.textContent.includes('could not refresh the page check')")
        assert not errors, errors
        browser.close()


def test_limited_qa_page_active_row_keeps_its_pace_next_to_a_landing_row(monkeypatch):
    landing_row = _done(rid="550e8400-e29b-41d4-a716-446655440000", state="not_ready")
    landing_row["created_at"] = _at(-600)
    rows = [_run(), landing_row]
    page, state, errors, close = _lqa_page(monkeypatch, lambda: rows)
    try:
        _wait(page, lambda: len(state["calls"]) >= 2)
        page.wait_for_timeout(200)
        running = rows[0]["request_id"]
        page.clock.run_for(16000)  # one active-row period (15 s, phase aligned), well under 30 s
        _wait(page, lambda: state["calls"].count(running) >= 2)
        assert not errors, errors
    finally:
        close()


def test_limited_qa_page_landing_rows_never_push_out_active_rows(monkeypatch):
    landing_rows = [_done(rid=f"550e8400-e29b-41d4-a716-4466554400{i:02d}", state="not_ready") for i in range(12)]
    rows = landing_rows + [_run()]
    page, state, errors, close = _lqa_page(monkeypatch, lambda: rows)
    try:
        _wait(page, lambda: len(state["calls"]) >= 10)
        page.wait_for_timeout(200)
        assert rows[-1]["request_id"] in state["calls"] and len(state["calls"]) == 10
        assert not errors, errors
    finally:
        close()


# ── review R1211I: F1 (no landing check for another environment) and S1 ("Check again" answers) ─────

THROTTLED = (429, {"error": "The page was checked less than 30 s ago. Check again in a moment.", "throttled": True})
BUSY_TEXT = "A request for this account and country is in progress."  # ACL-3225 (D5): per country
NOTE = "document.querySelector('[data-lqa-check-note]')"
AGAIN = "document.querySelector('[data-lqa-check-again]')"


class ThrottlingPanel(LandingPanel):
    """The manual route answers ``answer`` (status, extra body) instead of 200."""

    def __init__(self, rows, answer):
        super().__init__(rows)
        self.answer = answer

    def route(self, r):
        if r.request.url.endswith("/landing-check") and r.request.method == "POST":
            rid = r.request.url.rsplit("/", 2)[1]
            self.manual.append(rid)
            row = next(row for row in self.rows if row["request_id"] == rid)
            status, extra = self.answer
            return r.fulfill(status=status, content_type="application/json", body=json.dumps({**row, **extra}))
        return super().route(r)


def test_finished_request_without_landing_check_is_not_polled_on_either_page(monkeypatch):
    """F1: the server sends no landing_check for a request of the other environment; neither page shows a
    landing line, offers "Check again" or polls it."""
    sync_api = pytest.importorskip("playwright.sync_api")
    row = _run(status="succeeded", result_urls=[LP])  # no landing_check, as the server sends it now
    fake = LandingPanel([row])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _open(sync_api, pw, fake)
        _settle(page, f"{RESULT}.includes('{LP}')")
        page.clock.run_for(120000)
        page.wait_for_timeout(100)
        assert fake.count() == 0 and page.evaluate(f"!{LANDING} && !{AGAIN}")
        assert not errors, errors
        browser.close()
    page, state, errors, close = _lqa_page(monkeypatch, lambda: [row])
    try:
        _wait(page, lambda: LP in page.evaluate("document.querySelector('#request-list').textContent"))
        page.clock.run_for(120000)
        page.wait_for_timeout(100)
        assert state["calls"] == [] and page.evaluate(
            "!document.querySelector('[data-landing]') && !document.querySelector('[data-check-again]')")
        assert not errors, errors
    finally:
        close()


def test_panel_check_again_throttled_keeps_busy_text_and_answers_on_the_landing_line():
    """S1: a 429 from "Check again" on a busy account: the Generate message keeps BUSY_TEXT; the answer is
    shown under the button of that request."""
    sync_api = pytest.importorskip("playwright.sync_api")
    earlier = _done(rid="550e8400-e29b-41d4-a716-446655440000", state="not_ready", auto=False)
    earlier["created_at"] = _at(-600)
    earlier["landing_check"]["next_at"] = _at(-1)  # the button may be pressed; the server still says 429 (race)
    fake = ThrottlingPanel([_run(), earlier], THROTTLED)
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _open(sync_api, pw, fake)
        _settle(page, f"!!{AGAIN}")
        assert page.locator("[data-lqa-msg]").inner_text() == BUSY_TEXT
        page.locator("[data-lqa-check-again]").click()
        _settle(page, f"!!{NOTE}")
        assert "checked less than 30 s ago" in page.evaluate(f"{NOTE}.textContent")
        assert page.evaluate(f"{NOTE}.getAttribute('data-lqa-check-note')") == earlier["request_id"]
        assert page.locator("[data-lqa-msg]").inner_text() == BUSY_TEXT
        assert fake.manual == [earlier["request_id"]]
        assert not errors, errors
        browser.close()


def test_panel_check_again_waits_until_next_at():
    """S1: "Check again" is not pressable inside the 30 s limit, so it cannot earn a 429."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = LandingPanel([_done(state="not_ready", auto=False)])  # checked 5 s ago: next_at in 25 s
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _open(sync_api, pw, fake)
        _settle(page, f"!!{AGAIN}")
        assert page.evaluate(f"{AGAIN}.disabled") is True
        page.clock.run_for(25000)
        _settle(page, f"!{AGAIN}.disabled")
        assert fake.manual == []
        assert not errors, errors
        browser.close()


def test_limited_qa_page_check_again_answers_on_the_row_not_in_the_form_error(monkeypatch):
    """S1 on /limited-qa: the 429 text stays on the row; the submit error box stays empty; the button waits
    for next_at first."""
    row = _done(state="not_ready", auto=False)
    page, state, errors, close = _lqa_page(monkeypatch, lambda: [row])
    state["manual_answer"] = THROTTLED
    try:
        _wait(page, lambda: page.evaluate("!!document.querySelector('[data-check-again]')"))
        assert page.evaluate("document.querySelector('[data-check-again]').disabled") is True
        page.clock.run_for(25000)
        _wait(page, lambda: page.evaluate("!document.querySelector('[data-check-again]').disabled"))
        page.click("[data-check-again]")
        _wait(page, lambda: page.evaluate("!!document.querySelector('[data-check-note]')"))
        assert "checked less than 30 s ago" in page.evaluate("document.querySelector('[data-check-note]').textContent")
        assert page.evaluate("document.getElementById('form-error').textContent") == ""
        assert state["manual"] == [row["request_id"]]
        assert not errors, errors
    finally:
        close()

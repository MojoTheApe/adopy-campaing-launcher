"""ACL-3148: /limited-qa shows each request's tracking link and a "Show" filter (default: the logged-in buyer).

The real /limited-qa HTML and scripts with fake APIs only (no network). Manager codes and "Manager A/B/C".
"""
import json
import socket
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

# ACL-3164: Keitaro and DEV Campaign Manager names come from the generic BI map of tests/conftest.py.
pytestmark = pytest.mark.usefixtures("generic_cm_map")
import requests
from fastapi.testclient import TestClient

from src.web import app as web_app
from tests.test_limited_qa import enable

T0 = datetime(2026, 12, 9, 12, 0, 0, tzinfo=timezone.utc)
MANAGERS = [{"id": "1005", "name": "Manager A", "team": "Wolves"},
            {"id": "1101", "name": "Manager B", "team": "Lions"},
            {"id": "1107", "name": "Manager C", "team": "Wolves"},
            {"id": "2101", "name": "Manager D", "team": "Pumas"}]
NAMES = {m["id"]: m["name"] for m in MANAGERS}
NOTE = "document.getElementById('request-filter-note').textContent"
SELECT = "document.getElementById('request-filter')"
VISIBLE = ("[...document.querySelectorAll('#request-list article.request')]"
           ".filter(a => !a.hidden).map(a => a.dataset.id)")
OPTIONS = f"[...{SELECT}.options].map(o => [o.value, o.textContent])"


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*a, **kw):
        raise AssertionError("ACL-3148 tests must not reach the network")

    monkeypatch.setattr(requests, "request", refuse)
    monkeypatch.setattr(requests.Session, "request", refuse)
    real = socket.getaddrinfo

    def dns(host, *a, **kw):
        if host in (None, "localhost", "127.0.0.1", "::1", "testserver"):
            return real(host, *a, **kw)
        raise AssertionError(f"ACL-3148 tests must not resolve {host}")

    monkeypatch.setattr(socket, "getaddrinfo", dns)


def _row(code, status="succeeded", **changes):
    row = {"request_id": str(uuid.uuid4()), "status": status, "target_domain": "root.example", "country": "Chile",
           "facebook_account": "Demo", "requester_id": code or "somebody.else", "source_urls": ["https://lp.example/a"],
           "result_urls": ["https://root.example/a"] if status == "succeeded" else [],
           "created_at": (T0 - timedelta(minutes=5)).isoformat(),
           "buyer_code": code, "buyer_name": NAMES.get(code, "")}
    row.update(changes)
    return row


class Page:
    """The real page, fake APIs; the page clock stands still at T0."""

    def __init__(self, monkeypatch, rows, managers=None, logged_as="1005"):
        self.rows = list(rows)
        self.managers = {"managers": MANAGERS, "logged_as": logged_as, "requester": ""} if managers is None \
            else managers
        self.managers_status = 200
        self.calls, self.posts, self.retries = [], [], []
        self.posted_row = None
        self.list_fail = False
        self.hang_managers = False  # review F2: the managers request never answers
        self.held_managers = []
        enable(monkeypatch)
        self.html = TestClient(web_app.app, base_url="http://localhost").get("/limited-qa").text
        self.static = Path(web_app.__file__).parent / "static"

    def route(self, r):
        url, method = r.request.url, r.request.method
        if url == "http://acl.test/limited-qa":
            return r.fulfill(content_type="text/html", body=self.html)
        if "/static/" in url:
            name = url.rsplit("/", 1)[1]
            if name.endswith(".js"):
                return r.fulfill(content_type="text/javascript", body=(self.static / name).read_text(encoding="utf-8"))
            return r.fulfill(body="")
        status, body = 200, {}
        if url.endswith("/api/buyers"):
            body = {"buyers": ["Manager A", "Manager C"], "selected": "Manager A"}
        elif "/api/keitaro/managers" in url and self.hang_managers:
            self.held_managers.append(r)
            return
        elif "/api/keitaro/managers" in url:
            status, body = self.managers_status, self.managers if self.managers_status == 200 else {"error": "boom"}
        elif url.endswith("/api/limited-qa/requests") and method == "POST":
            self.posts.append(json.loads(r.request.post_data))
            self.rows.insert(0, self.posted_row)
            body = {k: v for k, v in self.posted_row.items() if k not in ("buyer_code", "buyer_name")}
            status = 202
        elif url.endswith("/api/limited-qa/requests") and self.list_fail:
            status, body = 502, {"error": "Could not read the requests."}
        elif url.endswith("/api/limited-qa/requests"):
            body = {"requests": self.rows}
        elif url.endswith("/retry"):
            rid = url.rsplit("/", 2)[1]
            self.retries.append(rid)
            body = next(row for row in self.rows if row["request_id"] == rid)
        elif "/api/limited-qa/requests/" in url:
            rid = url.rsplit("/", 1)[1]
            self.calls.append(rid)
            body = next((row for row in self.rows if row["request_id"] == rid), None)
            if body is None:
                status, body = 404, {"error": "Request not found."}
        r.fulfill(status=status, content_type="application/json", body=json.dumps(body))

    def __enter__(self):
        sync_api = pytest.importorskip("playwright.sync_api")
        self.pw = sync_api.sync_playwright().start()
        try:
            self.browser = self.pw.chromium.launch()
        except sync_api.Error as exc:
            self.pw.stop()
            pytest.skip(f"no browser: {exc}")
        self.page = self.browser.new_page()
        self.page.clock.install(time=T0 - timedelta(seconds=1))
        self.page.clock.pause_at(T0)
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.route("**/*", self.route)
        self.page.goto("http://acl.test/limited-qa")
        return self

    def __exit__(self, *exc):
        self.browser.close()
        self.pw.stop()

    def wait(self, js):
        for _ in range(200):
            if self.page.evaluate(js):
                return
            self.page.wait_for_timeout(20)
        raise AssertionError(f"not reached: {js} (note: {self.page.evaluate(NOTE)!r})")

    def visible(self):
        return self.page.evaluate(VISIBLE)

    def choose(self, value):
        self.page.select_option("#request-filter", value)


def _four():
    return [_row("1005"), _row("1107"), _row("1101"), _row("")]


def test_filter_defaults_to_logged_as(monkeypatch):
    rows = _four()
    with Page(monkeypatch, rows) as p:
        p.wait(f"{NOTE}.includes('Showing')")
        assert p.page.evaluate(f"{SELECT}.value") == "mine"
        assert p.visible() == [rows[0]["request_id"]]
        assert p.page.evaluate(NOTE).startswith("Showing 1 of 4 requests.")
        assert dict(p.page.evaluate(OPTIONS)) == {
            "mine": "My requests (Manager A)", "team": "Team Wolves", "buyer:1107": "Manager C",
            "buyer:1101": "Manager B", "buyer:2101": "Manager D", "unknown": "No Keitaro manager",
            "all": "Everyone on this machine"}
        # buyers seen in the rows first, then the other managers
        assert [v for v, _ in p.page.evaluate(OPTIONS)].index("buyer:1101") < \
            [v for v, _ in p.page.evaluate(OPTIONS)].index("buyer:2101")
        p.page.get_by_role("button", name="Show everyone").click()
        assert p.page.evaluate(f"{SELECT}.value") == "all"
        assert len(p.visible()) == 4
        assert p.page.evaluate(NOTE) == "Showing 4 of 4 requests."
        assert not p.errors, p.errors


def test_switch_to_other_buyer_team_and_all(monkeypatch):
    rows = _four()
    ids = [r["request_id"] for r in rows]
    with Page(monkeypatch, rows) as p:
        p.wait(f"{NOTE}.includes('Showing')")
        p.choose("buyer:1101")
        assert p.visible() == [ids[2]]
        p.choose("team")
        assert p.visible() == ids[:2]
        assert p.page.evaluate(NOTE).startswith("Showing 2 of 4 requests.")
        p.choose("unknown")
        assert p.visible() == [ids[3]]
        p.choose("buyer:2101")
        assert p.visible() == []
        assert p.page.evaluate(NOTE).startswith("No requests for Manager D here. 4 other requests are hidden.")
        assert p.page.get_by_role("button", name="Show everyone").is_visible()
        p.choose("all")
        assert p.visible() == ids
        assert not p.errors, p.errors


@pytest.mark.parametrize("logged_as", ["", "9999"])
def test_unknown_logged_as_shows_everything_and_says_why(monkeypatch, logged_as):
    with Page(monkeypatch, _four(), logged_as=logged_as) as p:
        p.wait(f"{NOTE}.includes('Showing')")
        assert p.page.evaluate(f"{SELECT}.value") == "all"
        assert len(p.visible()) == 4
        assert p.page.evaluate(NOTE).startswith("The workspace buyer has no Keitaro manager, so every request is shown.")
        values = [v for v, _ in p.page.evaluate(OPTIONS)]
        assert "mine" not in values and "team" not in values
        assert not p.errors, p.errors


@pytest.mark.parametrize("failure", ["500", "no list"])
def test_managers_failure_keeps_the_page_working(monkeypatch, failure):
    rows = _four()
    unknown = _row("1101", status="unknown", result_urls=[])
    with Page(monkeypatch, rows + [unknown], managers={} if failure == "no list" else None) as p:
        if failure == "500":
            p.managers_status = 500
            p.page.reload()
        p.wait(f"{NOTE}.includes('Showing')")
        assert p.page.evaluate(f"{SELECT}.value") == "all"
        assert len(p.visible()) == 5
        assert p.page.evaluate(NOTE).startswith("Managers could not be loaded, so every request is shown.")
        values = dict(p.page.evaluate(OPTIONS))
        assert "team" not in values and "mine" not in values
        assert values["buyer:1101"] == "Manager B"  # the buyers present in the rows, by their names
        p.page.click(f"[data-retry='{unknown['request_id']}']")
        for _ in range(100):
            if p.retries:
                break
            p.page.wait_for_timeout(20)
        assert p.retries == [unknown["request_id"]]
        p.posted_row = _row("1005", status="accepted", result_urls=[])
        p.page.fill("#lp-urls", "https://lp.example/b")
        p.page.fill("#target-domain", "root.example")
        p.page.fill("#country", "Chile")
        p.page.click("#submit-request")
        p.wait(f"{VISIBLE}.length === 6")
        assert len(p.posts) == 1
        assert not p.errors, p.errors


def test_hidden_running_request_is_still_polled_and_painted(monkeypatch):
    running = _row("1107", status="running", result_urls=[], sent_at=(T0 - timedelta(seconds=40)).isoformat())
    mine = _row("1005")
    with Page(monkeypatch, [running, mine]) as p:
        p.wait(f"{NOTE}.includes('Showing')")
        assert p.visible() == [mine["request_id"]]
        for _ in range(100):
            if p.calls:
                break
            p.page.wait_for_timeout(20)
        first = len(p.calls)
        assert first >= 1 and set(p.calls) == {running["request_id"]}  # the hidden row is read on load
        _tick(p, first)
        assert len(p.calls) > first  # and polled again while hidden
        box = f"document.querySelector('[data-progress=\"{running['request_id']}\"]')"
        assert p.page.evaluate(f"{box} !== null")
        p.choose("all")
        p.wait(f"{box} && !{box}.hidden && {box}.textContent.length > 0")
        assert not p.errors, p.errors


def test_new_request_hidden_by_the_filter_is_announced(monkeypatch):
    with Page(monkeypatch, [_row("1005")]) as p:
        p.wait(f"{NOTE}.includes('Showing')")
        # no buyer_name in the list row either: the note falls back to the Campaign Manager picked in the form
        p.posted_row = _row("1107", status="accepted", result_urls=[], buyer_name="")
        p.page.select_option("#campaign-manager", "Manager C")
        p.page.fill("#lp-urls", "https://lp.example/b")
        p.page.fill("#target-domain", "root.example")
        p.page.fill("#country", "Chile")
        p.page.click("#submit-request")
        p.wait(f"{NOTE}.includes('hidden by the filter')")
        assert p.page.evaluate(NOTE).startswith("Your new request for Manager C is hidden by the filter.")
        assert "Showing 1 of 2 requests." in p.page.evaluate(NOTE)
        p.page.get_by_role("button", name="Show everyone").click()
        assert len(p.visible()) == 2
        assert "hidden by the filter" not in p.page.evaluate(NOTE)
        # review F6 (D6): once seen, the announcement is done; hiding the row again does not bring it back
        p.choose("mine")
        assert len(p.visible()) == 1
        assert "hidden by the filter" not in p.page.evaluate(NOTE)
        assert p.page.evaluate(NOTE).startswith("Showing 1 of 2 requests.")
        assert not p.errors, p.errors


def test_only_https_tracking_links_are_clickable(monkeypatch):
    def link(url):
        return {"tracking_url": url, "name": "Campaign", "manager": "Manager A", "requester_id": "1005"}

    good = _row("1005", keitaro=link("https://tkr.example.com/AbCd"))
    script = _row("1005", keitaro=link("javascript:alert(1)"))
    plain = _row("1005", keitaro=link("http://tkr.example.com/x"))
    markup = _row("1005", keitaro=link("https://tkr.example.com/<b>x</b>"))
    none = _row("1005")
    # review F1: the scheme check is anchored and the href is escaped
    hidden_https = _row("1005", keitaro=link("javascript:alert('https://x')"))
    quoted = 'https://tkr.example.com/x"onmouseover="alert(1)'
    quote = _row("1005", keitaro=link(quoted))
    upper = _row("1005", keitaro=link("HTTPS://TKR.EXAMPLE.COM/A"))
    data = _row("1005", keitaro=link("data:text/html,x"))
    with Page(monkeypatch, [good, script, plain, markup, none, hidden_https, quote, upper, data]) as p:
        p.wait(f"{NOTE}.includes('Showing')")

        def article(row):
            return p.page.locator(f"article[data-id='{row['request_id']}']")

        assert article(good).get_by_role("link", name="https://tkr.example.com/AbCd").get_attribute("href") == \
            "https://tkr.example.com/AbCd"
        assert "Tracking link: https://tkr.example.com/AbCd" in article(good).inner_text()
        assert "Manager: Manager A" in article(good).inner_text()
        for row, url in ((script, "javascript:alert(1)"), (plain, "http://tkr.example.com/x")):
            assert f"Tracking link: {url}" in article(row).inner_text()
            assert article(row).locator("[data-tracking] a").count() == 0
        assert article(markup).locator("b").count() == 0
        assert "Tracking link" not in article(none).inner_text()
        assert p.page.evaluate("document.querySelectorAll('#request-list a[href^=\"javascript\"]').length") == 0
        for row in (hidden_https, data):
            assert article(row).locator("[data-tracking] a").count() == 0
        anchor = article(quote).locator("[data-tracking] a")
        assert anchor.count() == 1
        assert anchor.get_attribute("href") == quoted
        assert anchor.get_attribute("onmouseover") is None
        assert anchor.evaluate("a => [...a.attributes].map(x => x.name).sort()") == ["href", "rel", "target"]
        assert article(upper).locator("[data-tracking] a").get_attribute("href") == "HTTPS://TKR.EXAMPLE.COM/A"
        assert not p.errors, p.errors


def _tick(p, before):
    """Move the paused page clock in 1 s steps until the next status read (the poll may not be set yet)."""
    for _ in range(40):
        if len(p.calls) > before:
            break
        p.page.clock.run_for(1000)
        p.page.wait_for_timeout(40)
    p.page.wait_for_timeout(200)


def _running(code):
    return _row(code, status="running", result_urls=[], sent_at=(T0 - timedelta(seconds=40)).isoformat())


def test_empty_list_hides_the_filter(monkeypatch):
    running = _running("1005")
    with Page(monkeypatch, [running]) as p:
        p.wait(f"{NOTE}.includes('Showing 1 of 1')")
        assert not p.page.evaluate("document.getElementById('request-filter-box').hidden")
        p.rows = []  # the request is gone from this machine's history
        _tick(p, len(p.calls))
        p.wait("document.getElementById('request-list').innerText.includes('No LP duplication requests yet.')")
        assert p.page.evaluate("document.getElementById('request-filter-box').hidden")
        assert not p.errors, p.errors


def test_a_chosen_view_is_kept_when_new_buyers_appear(monkeypatch):
    running = _running("1101")
    rows = [running, _row("1005")]
    with Page(monkeypatch, rows) as p:
        p.wait(f"{NOTE}.includes('Showing')")
        p.choose("buyer:1101")
        assert p.visible() == [running["request_id"]]
        p.rows = rows + [_row(""), _row("2101")]  # new options: "No Keitaro manager", Manager D in the rows
        _tick(p, len(p.calls))
        p.wait(f"[...{SELECT}.options].some(o => o.value === 'unknown')")
        assert p.page.evaluate(f"{SELECT}.value") == "buyer:1101"
        assert p.visible() == [running["request_id"]]
        assert p.page.locator(f"article[data-id='{rows[1]['request_id']}']").is_hidden()
        assert not p.errors, p.errors


def test_a_failed_list_read_clears_the_note(monkeypatch):
    running = _running("1005")
    with Page(monkeypatch, [running, _row("1101")]) as p:
        p.wait(f"{NOTE}.includes('Showing 1 of 2')")
        p.list_fail = True
        _tick(p, len(p.calls))
        p.wait("document.getElementById('request-list').innerText.includes('Could not read the requests.')")
        assert p.page.evaluate(NOTE) == ""
        assert p.page.evaluate(f"{SELECT}.value") == "mine"  # the select stays
        assert not p.errors, p.errors


def test_a_managers_failure_is_retried_with_the_next_list_read(monkeypatch):
    running = _running("1101")
    rows = [running, _row("1005")]
    with Page(monkeypatch, rows) as p:
        p.managers_status = 500
        p.page.reload()
        p.wait(f"{NOTE}.includes('Managers could not be loaded')")
        p.managers_status = 200
        _tick(p, len(p.calls))
        p.wait(f"{SELECT}.value === 'mine'")
        assert p.visible() == [rows[1]["request_id"]]
        assert p.page.evaluate(NOTE).startswith("Showing 1 of 2 requests.")
        assert not p.errors, p.errors


def test_managers_that_never_answer_leave_every_row_visible(monkeypatch):
    """Review F2 (R3, B15): while the managers are loading the list is complete and the filter is hidden."""
    rows = _four()
    with Page(monkeypatch, rows) as p:
        p.hang_managers = True
        p.page.reload()
        p.wait("document.querySelectorAll('#request-list article.request').length === 4")
        assert p.held_managers
        p.page.wait_for_timeout(300)
        assert len(p.visible()) == 4
        assert p.page.evaluate("document.getElementById('request-filter-box').hidden")
        assert not p.errors, p.errors


def test_a_failing_filter_shows_every_row_again(monkeypatch):
    """Review F2 (R3): if the filter throws after it hid rows, every row comes back and the filter hides."""
    with Page(monkeypatch, [_row("1005")]) as p:
        p.page.add_init_script(
            "(() => { const real = CSS.escape;"
            " CSS.escape = function (s) { if (window.__failEscape) throw new Error('escape broke'); return real(s); };"
            "})()")
        p.page.reload()
        p.wait(f"{NOTE}.includes('Showing 1 of 1')")
        p.page.evaluate("window.__failEscape = true")  # the announcement of the next send needs CSS.escape
        p.posted_row = _row("1107", status="accepted", result_urls=[])
        p.page.select_option("#campaign-manager", "Manager C")
        p.page.fill("#lp-urls", "https://lp.example/b")
        p.page.fill("#target-domain", "root.example")
        p.page.fill("#country", "Chile")
        p.page.click("#submit-request")
        p.wait("document.querySelectorAll('#request-list article.request').length === 2")
        p.page.wait_for_timeout(300)
        assert len(p.visible()) == 2  # the new request for Manager C is not left hidden
        assert p.page.evaluate("document.getElementById('request-filter-box').hidden")
        assert not p.errors, p.errors


def test_show_everyone_is_kept_when_new_buyers_appear(monkeypatch):
    """Review F5: "Show everyone" is the user's choice; a poll that changes the options keeps it."""
    running = _running("1101")
    rows = [running, _row("1005")]
    with Page(monkeypatch, rows) as p:
        p.wait(f"{NOTE}.includes('Showing 1 of 2')")
        p.page.get_by_role("button", name="Show everyone").click()
        assert p.page.evaluate(f"{SELECT}.value") == "all" and len(p.visible()) == 2
        p.rows = rows + [_row("2101"), _row("")]  # new options: Manager D in the rows, "No Keitaro manager"
        _tick(p, len(p.calls))
        p.wait(f"[...{SELECT}.options].some(o => o.value === 'unknown')")
        assert p.page.evaluate(f"{SELECT}.value") == "all"
        assert len(p.visible()) == 4
        assert not p.errors, p.errors

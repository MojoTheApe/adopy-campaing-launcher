"""ACL-3111 [Q6-A, Q8-A]: the Keitaro block has its own Campaign Manager and a typeable tracking domain.

Browser tests with the full PROD script set and fake routes only (no network). Managers are codes and neutral
names; domains are *.example.
"""
import json
import socket
import uuid
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from tests.test_keitaro_link_3045 import LINK, PROD, ROW, Panel, _panel_page, _run, _settle

MANAGERS = [{"id": "1005", "name": "Manager A", "team": "Wolves"},
            {"id": "1101", "name": "Manager B", "team": "Lions"}]
DOMAINS = {  # what /api/keitaro/domains?all=1 answers per manager (server order: own team first)
    "1101": [{"id": 4, "name": "tkr.lions.example", "group": "Lions", "own": True},
             {"id": 1, "name": "tkr.wolves.example", "group": "Wolves", "own": False}],
    "1005": [{"id": 1, "name": "tkr.wolves.example", "group": "Wolves", "own": True},
             {"id": 4, "name": "tkr.lions.example", "group": "Lions", "own": False}],
}
READY = dict(status="succeeded", result_urls=["https://root.example/a"], requester_id="old.requester")
KT_MSG = "document.querySelector('[data-keitaro-msg]').textContent"
NOTE = "document.querySelector('[data-keitaro-domain-note]').textContent"
OPTIONS = "[...document.querySelectorAll('[data-keitaro-domains] option')].map(o => o.value)"


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*a, **kw):
        raise AssertionError("ACL-3111 tests must not reach the network")

    monkeypatch.setattr(requests, "request", refuse)
    monkeypatch.setattr(requests.Session, "request", refuse)
    real = socket.getaddrinfo

    def dns(host, *a, **kw):
        if host in (None, "localhost", "127.0.0.1", "::1"):
            return real(host, *a, **kw)
        raise AssertionError(f"ACL-3111 tests must not resolve {host}")

    monkeypatch.setattr(socket, "getaddrinfo", dns)


class Fake(Panel):
    """The 3045 panel fake plus the Keitaro managers and the all-domains list; records what was asked."""

    def __init__(self, rows, managers=None, logged_as="1101", requester=""):
        super().__init__(rows)
        self.managers = {"managers": MANAGERS if managers is None else managers,
                         "logged_as": logged_as, "requester": requester}
        self.managers_status = 200
        self.managers_calls = []
        self.hold_managers = None     # predicate(requester) -> keep this answer for later
        self.held_managers = []
        self.domains = DOMAINS
        self.domains_status = 200
        self.domain_calls = []
        self.hold_domains = None      # predicate(requester) -> keep this answer for later
        self.held_domains = []
        self.linked = []
        self.sent = []                # the full bodies sent to /api/keitaro/tracking-link

    def route(self, r):
        url = r.request.url
        query = parse_qs(urlsplit(url).query)
        if "/api/keitaro/managers" in url:
            who = (query.get("requester_id") or [""])[0]
            self.managers_calls.append(who)
            if self.hold_managers and self.hold_managers(who):
                self.held_managers.append(r)
                return
            return r.fulfill(status=self.managers_status, content_type="application/json",
                             body=json.dumps(self.managers if self.managers_status == 200 else {"error": "boom"}))
        if "/api/keitaro/domains" in url:
            who = (query.get("requester_id") or [""])[0]
            self.domain_calls.append((who, (query.get("all") or [""])[0]))
            if self.hold_domains and self.hold_domains(who):
                self.held_domains.append(r)
                return
            if self.domains_status != 200:
                return r.fulfill(status=self.domains_status, content_type="application/json",
                                 body=json.dumps({"error": "Keitaro is unreachable (ConnectTimeout)."}))
            return r.fulfill(content_type="application/json",
                             body=json.dumps({"domains": self.domains.get(who, [])}))
        if url.endswith("/api/keitaro/tracking-link"):  # ACL-3177: the standalone Keitaro link
            sent = json.loads(r.request.post_data)
            self.sent.append(sent)
            # what ACL-3111 checks: the asset, the domain id and the chosen manager
            self.linked.append({k: sent[k] for k in ("brand", "domain_id", "requester_id") if k in sent})
            manager = next((m["name"] for m in MANAGERS if m["id"] == sent.get("requester_id")), "")
            return r.fulfill(content_type="application/json", body=json.dumps(
                {**LINK, "name": "Campaign name", "manager": manager, "existing": False, "note": ""}))
        return super().route(r)


def _open(page):
    # ACL-3177: the Keitaro link has its own button; a ready request fills the landing URLs
    page.get_by_role("button", name="Keitaro link").click()
    page.locator("[data-keitaro]").wait_for()


def _reopen(page):
    """ACL-3177: close and open the Keitaro link panel (it reads the requests again)."""
    page.click("[data-keitaro-close]")
    page.get_by_role("button", name="Keitaro link").click()


def _ready_list(page, n=2):
    _settle(page, f"{OPTIONS}.length === {n}")


def _go(page):
    page.click("[data-keitaro-go]")


def test_keitaro_select_defaults_to_logged_as_for_old_record():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)], logged_as="1101", requester="")
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _settle(page, "document.querySelector('[data-keitaro-manager]').value === '1101'")
        _ready_list(page)
        assert fake.managers_calls == ["old.requester"]
        assert fake.domain_calls == [("1101", "1")]
        assert page.locator("[data-keitaro-domain]").input_value() == ""  # nothing preselected
        page.fill("[data-keitaro-domain]", "tkr.lions.example")
        _go(page)
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        assert fake.linked == [{"brand": "Ecopetrol", "domain_id": "4", "requester_id": "1101"}]
        assert not errors, errors
        browser.close()


def test_record_requester_is_the_default_when_logged_as_has_no_setup():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)], logged_as="", requester="1005")
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _settle(page, "document.querySelector('[data-keitaro-manager]').value === '1005'")
        _ready_list(page)
        assert fake.domain_calls == [("1005", "1")]
        assert not errors, errors
        browser.close()


def test_changing_manager_reloads_domains_and_keeps_the_typed_text():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _ready_list(page)
        assert page.evaluate(OPTIONS) == ["tkr.lions.example", "tkr.wolves.example"]
        page.fill("[data-keitaro-domain]", "tkr.lions.example")
        assert page.evaluate(NOTE) == ""
        page.select_option("[data-keitaro-manager]", "1005")
        _settle(page, f"{OPTIONS}[0] === 'tkr.wolves.example'")
        assert fake.domain_calls == [("1101", "1"), ("1005", "1")]
        assert page.locator("[data-keitaro-domain]").input_value() == "tkr.lions.example"
        _settle(page, f"{NOTE} === \"Another team's domain (Lions)\"")
        _go(page)
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        assert fake.linked == [{"brand": "Ecopetrol", "domain_id": "4", "requester_id": "1005"}]
        assert not errors, errors
        browser.close()


def test_managers_fetch_failure_keeps_keitaro_usable():
    """R2: no managers list -> a message, the record's requester for domains and the link; Generate stays enabled."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)])
    fake.managers_status = 500
    fake.domains = {"old.requester": [{"id": 230, "name": "t.example", "group": "Wolves", "own": True}]}
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _ready_list(page, 1)
        assert "Could not load the Keitaro managers." in page.evaluate(KT_MSG)
        assert fake.domain_calls == [("old.requester", "1")]
        assert page.locator("[data-lqa-go]").is_enabled()
        assert page.locator("[data-keitaro-manager]").is_enabled()
        page.fill("[data-keitaro-domain]", "t.example")
        _go(page)
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        # ACL-3177: the record's requester is the fallback, sent by the block itself (ACL-3111 B4)
        assert fake.linked == [{"brand": "Ecopetrol", "domain_id": "230", "requester_id": "old.requester"}]
        assert not errors, errors
        browser.close()


@pytest.mark.parametrize("answer", [{"error": "x"}, {"managers": "nope"}, {}])
def test_a_managers_answer_without_a_list_is_a_failure(answer):
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)])
    fake.managers = answer
    fake.domains = {"old.requester": [{"id": 230, "name": "t.example"}]}  # an old server: no group/own
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _ready_list(page, 1)
        assert "Could not load the Keitaro managers." in page.evaluate(KT_MSG)
        page.fill("[data-keitaro-domain]", "t.example")
        assert page.evaluate(NOTE) == ""  # an old answer without groups is the manager's own
        assert not errors, errors
        browser.close()


def test_domains_failure_only_shows_a_keitaro_message():
    """R10: the box stays editable, Generate stays enabled, nothing is sent for unknown text."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)])
    fake.domains_status = 502
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _settle(page, f"{KT_MSG}.includes('Keitaro is unreachable')")
        assert page.locator("[data-keitaro-domain]").is_editable()
        assert page.locator("[data-lqa-go]").is_enabled()
        page.fill("[data-keitaro-domain]", "tkr.lions.example")
        _go(page)
        _settle(page, f"{KT_MSG} !== ''")
        assert fake.linked == []
        assert not errors, errors
        browser.close()


def test_no_manager_chosen_says_so_and_sends_nothing():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)], logged_as="", requester="")
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _settle(page, f"{KT_MSG} === 'Choose a Campaign Manager.'")
        assert page.locator("[data-keitaro-manager]").input_value() == ""
        assert fake.domain_calls == []
        page.fill("[data-keitaro-domain]", "tkr.lions.example")
        _go(page)
        _settle(page, f"{KT_MSG} === 'Choose a Campaign Manager.'")
        assert fake.linked == []
        assert page.locator("[data-keitaro-manager]").is_enabled()
        assert not errors, errors
        browser.close()


def test_choosing_the_empty_option_clears_the_domains():
    """B6: "Choose…" clears the list and says so; choosing a manager again loads it."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _ready_list(page)
        page.select_option("[data-keitaro-manager]", "")
        _settle(page, f"{OPTIONS}.length === 0 && {KT_MSG} === 'Choose a Campaign Manager.'")
        page.select_option("[data-keitaro-manager]", "1101")
        _ready_list(page)
        assert page.evaluate(KT_MSG) == ""
        assert fake.domain_calls == [("1101", "1"), ("1101", "1")]
        assert not errors, errors
        browser.close()


def test_a_repaint_keeps_the_manager_choice():
    """B5: reopening the panel repaints the same record; the choice and the list stay, managers load once."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _ready_list(page)
        page.select_option("[data-keitaro-manager]", "1005")
        _settle(page, f"{OPTIONS}[0] === 'tkr.wolves.example'")
        before = fake.lists
        _reopen(page)
        for _ in range(100):
            if fake.lists > before:
                break
            page.wait_for_timeout(20)
        page.wait_for_timeout(300)
        assert fake.lists > before
        assert page.locator("[data-keitaro-manager]").input_value() == "1005"
        assert fake.managers_calls == ["old.requester"]
        assert not errors, errors
        browser.close()


def test_done_link_shows_manager_and_locks_select():
    """ACL-3177: the record's link is shown; Create stays off for its landings, "Create a new link" is offered,
    and other landings typed in the box turn Create on again."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY, keitaro={**LINK, "name": "Campaign name", "manager": "Manager B"})])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        assert "Manager: Manager B" in page.locator("[data-keitaro-result]").inner_text()
        _ready_list(page)
        assert page.locator("[data-keitaro-go]").is_disabled()
        assert page.locator("[data-keitaro-new]").is_visible()
        page.fill("[data-keitaro-urls]", "https://root.example/b")
        assert page.locator("[data-keitaro-go]").is_enabled()
        assert page.locator("[data-keitaro-source]").inner_text() == "Typed by hand"
        assert fake.linked == []
        assert not errors, errors
        browser.close()


def test_old_done_link_without_manager_shows_nothing_extra():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY, keitaro={**LINK, "name": "Campaign name"})])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        assert "Manager:" not in page.locator("[data-keitaro-result]").inner_text()
        assert not errors, errors
        browser.close()


def test_link_created_here_shows_the_manager_and_a_new_record_unlocks():
    """B7: after a link the select is locked; a newer ready record without a link unlocks it."""
    sync_api = pytest.importorskip("playwright.sync_api")
    first = _run(**READY)
    fake = Fake([first])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _ready_list(page)
        page.fill("[data-keitaro-domain]", "tkr.lions.example")
        _go(page)
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        assert "Manager: Manager B" in page.locator("[data-keitaro-result]").inner_text()
        # ACL-3177: the same inputs again would return the same link: Create is off, the inputs stay usable
        assert page.locator("[data-keitaro-go]").is_disabled() and page.locator("[data-keitaro-manager]").is_enabled()
        second = _run(rid=str(uuid.uuid4()), **{**READY, "result_urls": ["https://root.example/second"]},
                      created_at="2026-12-06T12:05:00+00:00")
        fake.rows = [second, {**first, "keitaro": {**LINK, "name": "Campaign name"}}]
        _reopen(page)
        _settle(page, "document.querySelector('[data-keitaro-urls]').value === 'https://root.example/second'")
        _settle(page, "document.querySelector('[data-keitaro-manager]').value === '1101'")
        assert page.locator("[data-keitaro-go]").is_enabled()
        assert page.locator("[data-keitaro-result]").inner_text() == ""
        assert fake.managers_calls == ["old.requester", "old.requester"]
        assert not errors, errors
        browser.close()


def test_manager_name_renders_as_text():
    """R8: names from the server are text, never HTML."""
    sync_api = pytest.importorskip("playwright.sync_api")
    evil = "<img src=x onerror=window.__pwned=1>"
    fake = Fake([_run(**READY)], managers=[{"id": "1101", "name": evil, "team": "<b>Lions</b>"}])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _ready_list(page)
        assert evil in page.locator("[data-keitaro-manager]").inner_text()
        assert page.evaluate("document.querySelectorAll('[data-keitaro] img, [data-keitaro] b').length") == 0
        page.fill("[data-keitaro-domain]", "tkr.lions.example")
        _go(page)
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        fake.rows = [_run(**READY, keitaro={**LINK, "name": "n", "manager": evil})]
        _reopen(page)
        _settle(page, f"document.querySelector('[data-keitaro-result]').textContent.includes({json.dumps(evil)})")
        assert page.evaluate("document.querySelectorAll('[data-keitaro] img, [data-keitaro] b').length") == 0
        assert page.evaluate("window.__pwned") is None
        assert not errors, errors
        browser.close()


def test_newer_failed_request_still_shows_earlier_keitaro_with_select():
    sync_api = pytest.importorskip("playwright.sync_api")
    done = _run(**READY, created_at="2026-12-06T07:57:00+00:00")
    failed = _run(rid=str(uuid.uuid4()), status="failed", requester_id="newer.requester",
                  created_at="2026-12-06T07:59:00+00:00", error="Newer request failed.")
    fake = Fake([failed, done])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _ready_list(page)
        assert page.locator("[data-keitaro-manager]").input_value() == "1101"
        assert fake.managers_calls == ["old.requester"]  # the record the link is for
        assert page.locator("[data-keitaro-urls]").input_value() == "https://root.example/a"  # R6
        page.get_by_role("button", name="Generate").click()  # the Generate panel still shows the failure
        _settle(page, "document.querySelector('[data-lqa-result]').innerText.includes('Failed')")
        assert fake.managers_calls == ["old.requester"]
        assert not errors, errors
        browser.close()


def test_late_managers_answer_for_old_record_is_ignored():
    """R7: an answer for the previous record does not repaint the select of the shown one."""
    sync_api = pytest.importorskip("playwright.sync_api")
    first = _run(**READY)
    second = _run(rid=str(uuid.uuid4()), **{**READY, "requester_id": "new.requester"},
                  created_at="2026-12-06T12:05:00+00:00")
    fake = Fake([first])
    fake.hold_managers = lambda who: who == "old.requester"
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _settle(page, "true")
        page.wait_for_timeout(200)
        assert len(fake.held_managers) == 1
        fake.rows = [second, first]
        fake.managers = {"managers": MANAGERS[:1], "logged_as": "1005", "requester": ""}
        _reopen(page)
        _settle(page, "document.querySelector('[data-keitaro-manager]').value === '1005'")
        held = fake.held_managers.pop()
        held.fulfill(content_type="application/json",
                     body=json.dumps({"managers": MANAGERS, "logged_as": "1101", "requester": ""}))
        page.wait_for_timeout(300)
        assert page.locator("[data-keitaro-manager]").input_value() == "1005"
        assert page.evaluate("document.querySelectorAll('[data-keitaro-manager] option').length") == 2
        assert all(c[0] == "1005" for c in fake.domain_calls)
        assert not errors, errors
        browser.close()


# ── Q8-A: the tracking domain is typed, pasted or picked ──

def test_domain_can_be_typed_or_pasted_and_resolves_to_id():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _ready_list(page)
        page.fill("[data-keitaro-domain]", "  HTTPS://Tkr.Lions.Example/some/path?x=1 ")
        assert page.evaluate(NOTE) == ""
        _go(page)
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        assert fake.linked == [{"brand": "Ecopetrol", "domain_id": "4", "requester_id": "1101"}]
        assert not errors, errors
        browser.close()


def test_unknown_domain_text_shows_error_and_sends_nothing():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _ready_list(page)
        page.fill("[data-keitaro-domain]", "nosuch.example")
        assert page.evaluate(NOTE) == "No active Keitaro domain named nosuch.example"
        assert page.locator("[data-keitaro-domain-note]").evaluate("e => e.classList.contains('cb-lqa-bad')")
        _go(page)
        _settle(page, f"{KT_MSG} === 'No active Keitaro domain named nosuch.example.'")
        assert fake.linked == []
        page.fill("[data-keitaro-domain]", "")
        assert page.evaluate(NOTE) == ""
        _go(page)
        _settle(page, f"{KT_MSG} === 'Enter the asset and choose a tracking domain.'")
        assert fake.linked == []
        assert not errors, errors
        browser.close()


def test_other_group_domain_shows_note_and_sends():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _ready_list(page)
        page.fill("[data-keitaro-domain]", "tkr.wolves.example")
        assert page.evaluate(NOTE) == "Another team's domain (Wolves)"
        assert not page.locator("[data-keitaro-domain-note]").evaluate("e => e.classList.contains('cb-lqa-bad')")
        _go(page)
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        assert fake.linked == [{"brand": "Ecopetrol", "domain_id": "1", "requester_id": "1101"}]
        assert not errors, errors
        browser.close()


def test_own_group_listed_first():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)])
    fake.domains = {"1101": [{"id": 1, "name": "tkr.wolves.example", "group": "Wolves", "own": False},
                             {"id": 4, "name": "tkr.lions.example", "group": "Lions", "own": True}]}
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _ready_list(page)
        assert page.evaluate(OPTIONS) == ["tkr.lions.example", "tkr.wolves.example"]
        labels = page.evaluate("[...document.querySelectorAll('[data-keitaro-domains] option')].map(o => o.label)")
        assert labels == ["tkr.lions.example · Lions", "tkr.wolves.example · Wolves"]
        assert not errors, errors
        browser.close()


def test_domain_name_with_markup_renders_as_text():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)])
    fake.domains = {"1101": [{"id": 9, "name": "<b>x</b>.example", "group": "<i>G</i>", "own": False}]}
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _ready_list(page, 1)
        page.fill("[data-keitaro-domain]", "<b>x</b>.example")
        assert page.evaluate(NOTE) == "Another team's domain (<i>G</i>)"
        assert page.evaluate("document.querySelectorAll('[data-lqa] b, [data-lqa] i').length") == 0
        assert not errors, errors
        browser.close()


def test_two_blocks_have_distinct_datalists():
    sync_api = pytest.importorskip("playwright.sync_api")
    other = str(uuid.uuid4())
    fake = Fake([_run(**READY), _run(rid=other, account="Demo2", **READY)])
    fake.domains = {"1101": [{"id": 4, "name": "tkr.lions.example", "group": "Lions", "own": True}]}
    row2 = ROW.replace('data-landings-account="Demo"', 'data-landings-account="Demo2"')
    assert row2 != ROW
    body = f"<div id='a'>{ROW}</div><div id='b'>{row2}</div>"
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, body=body)
        ids = page.evaluate("[...document.querySelectorAll('[data-keitaro-domain]')]"
                            ".map(i => [i.getAttribute('list'), i.list && i.list.id,"
                            " i.closest('[data-keitaro]').querySelector('[data-keitaro-domains]').id])")
        assert len(ids) == 2 and ids[0][0] != ids[1][0]
        assert all(a and a == b == c for a, b, c in ids), ids
        page.locator("#a").get_by_role("button", name="Generate").click()
        _settle(page, "document.querySelectorAll('#a [data-keitaro-domains] option').length === 1")
        assert page.evaluate("document.querySelectorAll('#b [data-keitaro-domains] option').length") == 0
        assert not errors, errors
        browser.close()


# ── review fixes (silent-failure-hunter) ──

def test_failed_domains_load_is_asked_again():
    """A Keitaro hiccup on the list is not final: pressing Create retries, and so does reopening."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)])
    fake.domains_status = 502
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _settle(page, f"{KT_MSG}.includes('Keitaro is unreachable')")
        _settle(page, "document.querySelector('[data-keitaro-urls]').value !== ''")
        fake.domains_status = 200
        fake.hold_domains = lambda who: True  # keep the retry's answer until the message is checked
        page.fill("[data-keitaro-domain]", "tkr.lions.example")
        _go(page)
        _settle(page, f"{KT_MSG} === 'The tracking domains could not be loaded. Trying again…'")
        for _ in range(100):
            if fake.held_domains:
                break
            page.wait_for_timeout(20)
        assert fake.linked == [] and len(fake.held_domains) == 1
        fake.hold_domains = None
        fake.held_domains.pop().fulfill(content_type="application/json",
                                        body=json.dumps({"domains": DOMAINS["1101"]}))
        _ready_list(page)
        _go(page)
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        assert fake.linked == [{"brand": "Ecopetrol", "domain_id": "4", "requester_id": "1101"}]
        assert not errors, errors
        browser.close()


def test_failed_domains_load_retries_on_reopen():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)])
    fake.domains_status = 502
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _settle(page, f"{KT_MSG}.includes('Keitaro is unreachable')")
        fake.domains_status = 200
        _reopen(page)
        _ready_list(page)
        assert page.locator("[data-keitaro-manager]").input_value() == "1101"
        assert not errors, errors
        browser.close()


def test_managers_failure_without_record_requester_says_how_to_retry():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**{**READY, "requester_id": ""})])
    fake.managers_status = 500
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _settle(page, f"{KT_MSG} === 'Could not load the Keitaro managers. (boom) Reopen the panel to retry.'")
        assert fake.domain_calls == []
        fake.managers_status = 200
        _reopen(page)
        _settle(page, "document.querySelector('[data-keitaro-manager]').value === '1101'")
        _ready_list(page)
        assert page.evaluate(KT_MSG) == ""
        assert fake.managers_calls == ["", ""]
        assert not errors, errors
        browser.close()


def test_create_without_any_manager_says_reopen_not_trying_again():
    """Review N5: managers failed and the record has no requester: Create cannot retry by itself."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**{**READY, "requester_id": ""})])
    fake.managers_status = 500
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _settle(page, f"{KT_MSG}.indexOf('Reopen the panel to retry.') >= 0")
        page.fill("[data-keitaro-domain]", "tkr.lions.example")
        _go(page)
        _settle(page, f"{KT_MSG} === 'Could not load the Keitaro managers. Reopen the panel to retry.'")
        assert fake.domain_calls == [] and fake.linked == []
        assert not errors, errors
        browser.close()


def test_inputs_are_locked_while_the_link_is_created():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)])
    held = []
    real = fake.route

    def route(r):
        if r.request.url.endswith("/tracking-link") and not held:
            held.append(r)
            return
        return real(r)

    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, route, scripts=PROD)
        _open(page)
        _ready_list(page)
        page.fill("[data-keitaro-domain]", "tkr.lions.example")
        _go(page)
        _settle(page, f"{KT_MSG} === 'Creating…'")
        for sel in ("[data-keitaro-manager]", "[data-keitaro-domain]", "[data-keitaro-brand]", "[data-keitaro-go]"):
            assert page.locator(sel).is_disabled(), sel
        held[0].fulfill(status=502, content_type="application/json", body=json.dumps({"error": "Keitaro said no."}))
        _settle(page, f"{KT_MSG} === 'Keitaro said no.'")
        for sel in ("[data-keitaro-manager]", "[data-keitaro-domain]", "[data-keitaro-brand]", "[data-keitaro-go]"):
            assert page.locator(sel).is_enabled(), sel
        assert not errors, errors
        browser.close()


def test_page_without_the_new_keitaro_markup_still_generates():
    """Version skew: a block without the datalist turns only the Keitaro step off; Generate still sends."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([])
    fake.posted = _run(status="running")
    sent = []
    real = fake.route

    def route(r):
        if r.request.url.endswith("/api/limited-qa/requests") and r.request.method == "POST":
            sent.append(json.loads(r.request.post_data))
        return real(r)

    row = ROW.replace("<datalist data-keitaro-domains></datalist>", "")
    assert row != ROW
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, route, scripts=PROD, body=f"<div>{row}</div>")
        page.get_by_role("button", name="Generate").click()
        page.wait_for_function("document.querySelector('[data-lqa-urls]').value !== ''")
        page.click("[data-lqa-go]")
        page.wait_for_function("document.querySelector('[data-lqa-msg]').textContent === 'Request sent.'")
        assert len(sent) == 1
        assert not errors, errors
        browser.close()


@pytest.mark.parametrize("late", ["list", "error"])
def test_late_domains_answer_for_previous_manager_is_ignored(late):
    """R7, domains half: a slow list of the previous manager neither replaces nor clears the current one."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)])
    fake.hold_domains = lambda who: who == "1101"
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _settle(page, "document.querySelector('[data-keitaro-manager]').value === '1101'")
        for _ in range(100):
            if fake.held_domains:
                break
            page.wait_for_timeout(20)
        page.select_option("[data-keitaro-manager]", "1005")
        _settle(page, f"{OPTIONS}[0] === 'tkr.wolves.example'")
        held = fake.held_domains.pop()
        if late == "list":
            held.fulfill(content_type="application/json",
                         body=json.dumps({"domains": [{"id": 99, "name": "late.example", "group": "Lions", "own": True}]}))
        else:
            held.fulfill(status=502, content_type="application/json", body=json.dumps({"error": "late failure"}))
        page.wait_for_timeout(300)
        assert page.evaluate(OPTIONS) == ["tkr.wolves.example", "tkr.lions.example"]
        assert "Could not load" not in page.evaluate(KT_MSG) and "late failure" not in page.evaluate(KT_MSG)
        page.fill("[data-keitaro-domain]", "late.example")
        assert page.evaluate(NOTE) == "No active Keitaro domain named late.example"
        _go(page)
        _settle(page, f"{KT_MSG} === 'No active Keitaro domain named late.example.'")
        assert fake.linked == []
        assert not errors, errors
        browser.close()


def test_empty_domains_list_keeps_box_editable_and_generate_enabled():
    """R10, empty half."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)])
    fake.domains = {"1101": []}
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _settle(page, f"{KT_MSG} === 'No active tracking domains.'")
        assert page.locator("[data-keitaro-domain]").is_editable()
        assert page.locator("[data-lqa-go]").is_enabled()
        page.fill("[data-keitaro-domain]", "tkr.lions.example")
        _go(page)
        _settle(page, f"{KT_MSG} === 'No active tracking domains.'")
        assert fake.linked == [] and fake.domain_calls == [("1101", "1")]
        assert not errors, errors
        browser.close()


# ── Review R1208D F1: "Logged as" comes before the record's requester ──

def test_logged_as_wins_over_a_different_record_requester():
    """The live bug: the record was stored with the wrong manager; the Keitaro select must start at Logged as."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**{**READY, "requester_id": "1005"})], logged_as="1101", requester="1005")
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _settle(page, "document.querySelector('[data-keitaro-manager]').value === '1101'")
        _ready_list(page)
        assert fake.domain_calls == [("1101", "1")]
        page.fill("[data-keitaro-domain]", "tkr.lions.example")
        _go(page)
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        assert [x["requester_id"] for x in fake.linked] == ["1101"]
        assert not errors, errors
        browser.close()


def test_logged_as_outside_the_list_falls_back_to_the_record_requester():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**{**READY, "requester_id": "1005"})], logged_as="9999", requester="1005")
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _settle(page, "document.querySelector('[data-keitaro-manager]').value === '1005'")
        _ready_list(page)
        assert fake.domain_calls == [("1005", "1")]
        assert not errors, errors
        browser.close()


# ── Review R1208D F2: the Keitaro step never stops the request lines or Generate ──

OLD_KEITARO = """<div class="cb-lqa" data-keitaro hidden>
              <div class="cb-lqa-field">
                <label>Asset (as named in JCloud)</label>
                <input type="text" class="cb-input cb-input-url" data-keitaro-brand placeholder="Asset name">
              </div>
              <div class="cb-lqa-field">
                <label>Tracking domain</label>
                <select class="cb-input" data-keitaro-domain><option value="">Choose…</option></select>
              </div>
              <div class="cb-landings-actions">
                <button type="button" class="cb-field-save-btn" data-keitaro-go>Create tracking link</button>
                <span class="cb-field-status" data-keitaro-msg></span>
              </div>
              <div class="cb-lqa-result" data-keitaro-result></div>
            </div>"""
PAINT_FAILED = "ACL-3111: painting the Keitaro step failed"
OFFER_FAILED = "ACL-3177: the ready request was not offered"


def _old_markup_row():
    """ROW with the Keitaro block as main served it before ACL-3111 (a cached page after an update)."""
    start = ROW.index('<div class="cb-lqa" data-keitaro hidden>')
    end = ROW.index('<div class="cb-lqa-result" data-keitaro-result></div>', start)
    end = ROW.index("</div>", end + len('<div class="cb-lqa-result" data-keitaro-result></div>')) + len("</div>")
    row = ROW[:start] + OLD_KEITARO + ROW[end:]
    assert "data-keitaro-manager" not in row and "<select class=\"cb-input\" data-keitaro-domain>" in row
    return f"<div>{row}</div>"


def _generate_still_sends(sync_api, pw, fake, body=None, before=None):
    fake.posted = _run(rid=str(uuid.uuid4()), status="running")
    sent = []
    real = fake.route

    def route(r):
        if r.request.url.endswith("/api/limited-qa/requests") and r.request.method == "POST":
            sent.append(json.loads(r.request.post_data))
        return real(r)

    browser, page, errors = _panel_page(sync_api, pw, route, scripts=PROD, body=body)
    warnings = []
    page.on("console", lambda m: warnings.append(m.text) if m.type == "warning" else None)
    if before:
        page.evaluate(before)
    page.get_by_role("button", name="Generate").click()
    # the ready record's lines are painted after the Keitaro step
    _settle(page, "document.querySelector('[data-lqa-result]').textContent.indexOf('https://root.example/a') >= 0")
    page.wait_for_function("document.querySelector('[data-lqa-urls]').value !== ''")
    page.click("[data-lqa-go]")
    page.wait_for_function("document.querySelector('[data-lqa-msg]').textContent === 'Request sent.'")
    assert len(sent) == 1
    return browser, page, errors, warnings


def test_old_markup_with_a_ready_record_turns_only_keitaro_off():
    """Version skew with a ready record: `if (!ktOn) return;` keeps paintKeitaro from touching missing inputs."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)])
    with sync_api.sync_playwright() as pw:
        browser, page, errors, warnings = _generate_still_sends(sync_api, pw, fake, body=_old_markup_row())
        assert page.locator("[data-keitaro]").is_hidden()
        assert fake.managers_calls == [] and fake.domain_calls == []
        assert not any(PAINT_FAILED in w for w in warnings), warnings
        assert not errors, errors
        browser.close()


def test_a_throwing_keitaro_paint_keeps_request_lines_and_generate():
    """ACL-3177: the Keitaro block failing on the offered landings never stops the Generate panel."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)])
    broken = ("() => { Object.defineProperty(document.querySelector('[data-keitaro-urls]'), 'value', {"
              " get: function () { return ''; },"
              " set: function () { throw new Error('broken Keitaro URL box'); } }); }")
    with sync_api.sync_playwright() as pw:
        browser, page, errors, warnings = _generate_still_sends(sync_api, pw, fake, before=broken)
        assert any(OFFER_FAILED in w for w in warnings), warnings
        assert not errors, errors
        browser.close()

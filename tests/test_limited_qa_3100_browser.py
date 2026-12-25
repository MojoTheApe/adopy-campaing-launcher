"""ACL-3100: the Generate panel and the /limited-qa page show the Jira task and why a request failed.

Fake ACL routes only (Playwright ``page.route``); every ``requests`` call raises (R7).
"""
from __future__ import annotations

from datetime import datetime, timezone

import uuid

import pytest

# ACL-3164: Keitaro and DEV Campaign Manager names come from the generic BI map of tests/conftest.py.
pytestmark = pytest.mark.usefixtures("generic_cm_map")
import requests

from tests.test_keitaro_link_3045 import ANNOUNCED, PROD, RESULT, RID, T0, Panel, _panel_page, _run, _settle
from tests.test_limited_qa import _page_rows, _standalone

ATLASSIAN = "https://example.atlassian.net/browse/MAR-49625"
NO_REASON = ("The automation did not give a reason. Check Jira task MAR-49625 (In Progress) "
             f"or ask the landing team with request {RID[:8]}.")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(self, *args, **kwargs):
        raise AssertionError("ACL-3100 tests must not reach the network")
    for name in ("request", "get", "post", "send"):
        monkeypatch.setattr(requests.Session, name, refuse)


def _failed(**changes):
    """Like request 7db93cb5 on DEV: failed, no reason, Jira still In Progress."""
    row = _run(status="failed", estimate=None, jira_issue_key="MAR-49625", jira_issue_url=ATLASSIAN,
               jira_status="In Progress", error=None,
               result_items=[{"index": 0, "url": None, "state": "failed"}])
    row.update(changes)
    return row


def _open_panel(pw, sync_api, rows, scripts=PROD):
    fake = Panel(rows)
    browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=scripts, clock_time=T0)
    page.get_by_role("button", name="Generate").click()
    return fake, browser, page, errors


def _jira_links(page):
    return page.evaluate(
        "[...document.querySelectorAll('[data-lqa-result] a')].filter(a => a.textContent.includes('MAR-'))"
        ".map(a => [a.textContent, a.getAttribute('href'), a.target, a.rel])")


def test_failed_request_shows_the_jira_task_and_no_reason_text():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as pw:
        _fake, browser, page, errors = _open_panel(pw, sync_api, [_failed()])
        _settle(page, f"{RESULT}.startsWith('Failed')")
        text = page.evaluate(RESULT)
        assert "Jira: MAR-49625 · In Progress" in text
        assert NO_REASON in text
        assert "Contact support" not in text
        assert "Not created for source #1" in text
        assert _jira_links(page) == [["MAR-49625", ATLASSIAN, "_blank", "noopener noreferrer"]]
        assert not errors, errors
        browser.close()


def test_failed_request_shows_the_reason_per_source_and_overall():
    sync_api = pytest.importorskip("playwright.sync_api")
    rows = [_failed(error="Two of the sources failed.", result_items=[
        {"index": 0, "url": None, "state": "failed", "error": "Source page not reachable"},
        {"index": 1, "url": None, "state": "failed"},
        {"index": 2, "url": "https://root.example/c", "state": "ready"}])]
    with sync_api.sync_playwright() as pw:
        _fake, browser, page, errors = _open_panel(pw, sync_api, rows)
        _settle(page, f"{RESULT}.startsWith('Failed')")
        text = page.evaluate(RESULT)
        assert "Not created for source #1: Source page not reachable" in text
        assert "Not created for source #2" in text and "#2:" not in text
        assert "Two of the sources failed." in text
        assert "did not give a reason" not in text
        assert not errors, errors
        browser.close()


def test_running_request_shows_one_jira_link_in_the_steps():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as pw:
        _fake, browser, page, errors = _open_panel(pw, sync_api, [_run(jira_issue_url=ATLASSIAN.replace("49625", "1"))])
        _settle(page, f"{RESULT}.includes('elapsed')")
        assert len(_jira_links(page)) == 1
        assert page.locator("[data-lqa-jira]").count() == 0
        assert not errors, errors
        browser.close()


@pytest.mark.parametrize("scripts", [
    ("account_landings.js", "account_limited_qa.js"),
    ("account_landings.js", "window.aclLqaProgress = {render: function () { throw new Error('broken'); },"
                            " nextPollDelay: function () { return 15000; }};", "account_limited_qa.js"),
], ids=["no-progress-module", "broken-progress-module"])
def test_running_request_without_steps_shows_the_jira_line(scripts):
    sync_api = pytest.importorskip("playwright.sync_api")
    url = ATLASSIAN.replace("49625", "1")
    with sync_api.sync_playwright() as pw:
        _fake, browser, page, errors = _open_panel(pw, sync_api, [_run(jira_issue_url=url)], scripts=scripts)
        _settle(page, f"{RESULT}.includes('Jira: MAR-1 · In Progress')")
        assert _jira_links(page) == [["MAR-1", url, "_blank", "noopener noreferrer"]]
        assert not errors, errors
        browser.close()


@pytest.mark.parametrize("url", [None, "javascript:alert(1)", "https://evil.example/browse/MAR-49625",
                                 "http://example.atlassian.net/browse/MAR-49625",
                                 "http://example.atlassian.net/browse/MAR-49625"])
def test_jira_key_without_a_safe_link_is_plain_text(url):
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as pw:
        _fake, browser, page, errors = _open_panel(pw, sync_api, [_failed(jira_issue_url=url)])
        _settle(page, f"{RESULT}.startsWith('Failed')")
        assert "Jira: MAR-49625 · In Progress" in page.evaluate(RESULT)
        assert _jira_links(page) == []
        assert not errors, errors
        browser.close()


def test_n8n_texts_are_never_html():
    sync_api = pytest.importorskip("playwright.sync_api")
    evil = '<img src=x onerror="window.pwned=1">'
    rows = [_failed(error=evil, jira_status=evil, jira_issue_key="MAR-49625",
                    result_items=[{"index": 0, "url": None, "state": "failed", "error": evil}])]
    with sync_api.sync_playwright() as pw:
        _fake, browser, page, errors = _open_panel(pw, sync_api, rows)
        _settle(page, f"{RESULT}.startsWith('Failed')")
        page.wait_for_timeout(100)
        assert page.evaluate("document.querySelectorAll('[data-lqa-result] img').length") == 0
        assert page.evaluate("window.pwned === undefined")
        assert page.evaluate(RESULT).count(evil) == 3
        assert not errors, errors
        browser.close()


def test_a_failed_newer_request_keeps_the_earlier_keitaro_step():
    sync_api = pytest.importorskip("playwright.sync_api")
    import uuid
    older = _run(rid=str(uuid.uuid4()), status="succeeded", estimate=None, result_urls=["https://root.example/a"],
                 created_at="2026-12-06T10:00:00+00:00")
    with sync_api.sync_playwright() as pw:
        _fake, browser, page, errors = _open_panel(pw, sync_api, [_failed(), older])
        _settle(page, f"{RESULT}.includes('Earlier request')")
        # ACL-3177: the earlier ready landings are still offered to the Keitaro link block
        assert older["request_id"] in page.evaluate(ANNOUNCED)
        assert NO_REASON in page.evaluate(RESULT)
        assert not errors, errors
        browser.close()


# ── /limited-qa page ─────────────────────────────────────────────────────────────────────────

PAGE_T0 = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)
LIST = "document.getElementById('request-list').innerText"


def _page_failed(**changes):
    values = {"status": "failed", "estimate": None, "jira_issue_key": "MAR-49625", "jira_issue_url": ATLASSIAN,
              "jira_status": "In Progress", "error": None,
              "result_items": [{"index": 0, "url": None, "state": "failed"}]}
    return _page_rows(PAGE_T0, **{**values, **changes})


def _page_links(page):
    return page.evaluate(
        "[...document.querySelectorAll('#request-list a')].filter(a => a.textContent.includes('MAR-'))"
        ".map(a => [a.textContent, a.getAttribute('href'), a.target, a.rel])")


def test_page_shows_the_jira_task_and_no_reason_text(monkeypatch):
    row = _page_failed()
    page, _state, errors, close = _standalone(monkeypatch, lambda: [row], t0=PAGE_T0)
    try:
        _settle(page, f"{LIST}.includes('Failed')")
        text = page.evaluate(LIST)
        assert "Jira: MAR-49625 · In Progress" in text
        assert "Internal task" not in text
        assert ("The automation did not give a reason. Check Jira task MAR-49625 (In Progress) "
                f"or ask the landing team with request {row['request_id'][:8]}.") in text
        assert "Not created for source #1" in text
        assert _page_links(page) == [["MAR-49625", ATLASSIAN, "_blank", "noopener noreferrer"]]
        assert not errors, errors
    finally:
        close()


def test_page_shows_reasons_and_never_html(monkeypatch):
    evil = '<img src=x onerror="window.pwned=1">'
    row = _page_failed(error=evil, jira_status=evil, result_items=[
        {"index": 0, "url": None, "state": "failed", "error": "Source page not reachable"},
        {"index": 1, "url": None, "state": "failed", "error": evil}])
    page, _state, errors, close = _standalone(monkeypatch, lambda: [row], t0=PAGE_T0)
    try:
        _settle(page, f"{LIST}.includes('Failed')")
        text = page.evaluate(LIST)
        assert "Not created for source #1: Source page not reachable" in text
        assert "Not created for source #2: " + evil in text
        assert "did not give a reason" not in text
        assert page.evaluate("document.querySelectorAll('#request-list img').length") == 0
        assert page.evaluate("window.pwned === undefined")
        assert text.count(evil) == 3
        assert not errors, errors
    finally:
        close()


@pytest.mark.parametrize("url", [None, "javascript:alert(1)", "https://evil.example/browse/MAR-49625",
                                 "http://example.atlassian.net/browse/MAR-49625",
                                 'https://example.atlassian.net/browse/MAR-49625" onmouseover="x'])
def test_page_jira_key_without_a_safe_link_is_plain_text(monkeypatch, url):
    row = _page_failed(jira_issue_url=url)
    page, _state, errors, close = _standalone(monkeypatch, lambda: [row], t0=PAGE_T0)
    try:
        _settle(page, f"{LIST}.includes('Failed')")
        assert "Jira: MAR-49625 · In Progress" in page.evaluate(LIST)
        links = _page_links(page)
        if url and url.startswith("https://example.atlassian.net/"):  # quoted, never an attribute
            assert len(links) == 1 and '"' not in links[0][1]
        else:
            assert links == []
        assert page.evaluate("[...document.querySelectorAll('#request-list [onmouseover]')].length") == 0
        assert not errors, errors
    finally:
        close()


# ── review additions ─────────────────────────────────────────────────────────────────────────

BARE = {"jira_issue_key": None, "jira_issue_url": None, "jira_status": None, "error": None}


def test_a_failed_request_with_nothing_in_it_still_says_where_to_ask():
    sync_api = pytest.importorskip("playwright.sync_api")
    row = _failed(**BARE)
    row.pop("result_items")
    with sync_api.sync_playwright() as pw:
        _fake, browser, page, errors = _open_panel(pw, sync_api, [row])
        _settle(page, f"{RESULT}.startsWith('Failed')")
        assert f"The automation did not give a reason. Ask the landing team with request {RID[:8]}." in page.evaluate(RESULT)
        assert page.locator("[data-lqa-jira]").count() == 0
        assert not errors, errors
        browser.close()


def test_mixed_shows_the_overall_reason_and_odd_indexes_use_the_position():
    sync_api = pytest.importorskip("playwright.sync_api")
    row = _failed(status="mixed", error="One source failed.", result_urls=["https://root.example/b"], result_items=[
        {"url": None, "state": "failed", "error": "Down"}, {"index": 1, "url": "https://root.example/b", "state": "ready"}])
    with sync_api.sync_playwright() as pw:
        _fake, browser, page, errors = _open_panel(pw, sync_api, [row])
        _settle(page, f"{RESULT}.startsWith('Partly done')")
        text = page.evaluate(RESULT)
        assert "One source failed." in text and "Not created for source #1: Down" in text and "NaN" not in text
        assert not errors, errors
        browser.close()


def test_page_failed_request_with_nothing_in_it(monkeypatch):
    row = _page_failed(**BARE, result_items=[{"url": None, "state": "failed"}])
    page, _state, errors, close = _standalone(monkeypatch, lambda: [row], t0=PAGE_T0)
    try:
        _settle(page, f"{LIST}.includes('Failed')")
        text = page.evaluate(LIST)
        assert f"Ask the landing team with request {row['request_id'][:8]}." in text
        assert "Waiting for internal task" in text and "Not created for source #1" in text and "NaN" not in text
        assert not errors, errors
    finally:
        close()


def test_page_running_request_has_one_jira_link(monkeypatch):
    row = _page_rows(PAGE_T0, jira_issue_key="MAR-9", jira_issue_url=ATLASSIAN.replace("49625", "9"),
                     jira_status="In Progress")
    page, state, errors, close = _standalone(monkeypatch, lambda: [row], t0=PAGE_T0)
    try:
        _settle(page, f"{LIST}.includes('elapsed')")
        assert "Jira: MAR-9 · In Progress" in page.evaluate(LIST)
        assert len(_page_links(page)) == 1
        assert not errors, errors
    finally:
        close()


# ── review round 2 (F2, N2, N3) ─────────────────────────────────────────────────────────────────

SOURCE_REASONS = [{"index": 0, "url": None, "state": "failed", "error": "Source blocked"},
                  {"index": 1, "url": None, "state": "failed"}]


def test_source_reasons_are_not_followed_by_the_no_reason_line():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as pw:
        _fake, browser, page, errors = _open_panel(pw, sync_api, [_failed(result_items=SOURCE_REASONS)])
        _settle(page, f"{RESULT}.startsWith('Failed')")
        text = page.evaluate(RESULT)
        assert "Not created for source #1: Source blocked" in text and "Not created for source #2" in text
        assert "did not give a reason" not in text
        assert "Jira: MAR-49625 · In Progress" in text
        assert not errors, errors
        browser.close()


def test_page_source_reasons_are_not_followed_by_the_no_reason_line(monkeypatch):
    row = _page_failed(result_items=SOURCE_REASONS)
    page, _state, errors, close = _standalone(monkeypatch, lambda: [row], t0=PAGE_T0)
    try:
        _settle(page, f"{LIST}.includes('Failed')")
        text = page.evaluate(LIST)
        assert "Not created for source #1: Source blocked" in text and "Not created for source #2" in text
        assert "did not give a reason" not in text
        assert "Jira: MAR-49625 · In Progress" in text
        assert not errors, errors
    finally:
        close()


ODD_INDEXES = [{"index": True, "url": None, "state": "failed", "error": "A"},
               {"index": None, "url": None, "state": "failed", "error": "B"},
               {"index": "", "url": None, "state": "failed", "error": "C"},
               {"index": "7", "url": None, "state": "failed", "error": "D"}]


def test_non_number_indexes_use_the_position():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as pw:
        _fake, browser, page, errors = _open_panel(pw, sync_api, [_failed(result_items=ODD_INDEXES)])
        _settle(page, f"{RESULT}.startsWith('Failed')")
        text = page.evaluate(RESULT)
        for no, reason in ((1, "A"), (2, "B"), (3, "C"), (4, "D")):
            assert f"Not created for source #{no}: {reason}" in text
        assert not errors, errors
        browser.close()


def test_page_non_number_indexes_use_the_position(monkeypatch):
    row = _page_failed(result_items=ODD_INDEXES)
    page, _state, errors, close = _standalone(monkeypatch, lambda: [row], t0=PAGE_T0)
    try:
        _settle(page, f"{LIST}.includes('Failed')")
        text = page.evaluate(LIST)
        for no, reason in ((1, "A"), (2, "B"), (3, "C"), (4, "D")):
            assert f"Not created for source #{no}: {reason}" in text
        assert not errors, errors
    finally:
        close()


def test_page_running_request_with_broken_steps_links_jira_in_the_header(monkeypatch):
    url = ATLASSIAN.replace("49625", "9")
    row = _page_rows(PAGE_T0, jira_issue_key="MAR-9", jira_issue_url=url, jira_status="In Progress")
    page, _state, errors, close = _standalone(monkeypatch, lambda: [row], module="broken", t0=PAGE_T0)
    try:
        _settle(page, f"{LIST}.includes('Jira: MAR-9')")
        assert _page_links(page) == [["MAR-9", url, "_blank", "noopener noreferrer"]]
    finally:
        close()


# ── review round 3 (N6) ─────────────────────────────────────────────────────────────────────────

LATE_STEPS = """window.aclLqaProgress = {
  nextPollDelay: function () { return 15000; },
  render: function (node, row) {
    if (row.jira_issue_key === 'MAR-2' && !window.lateSteps) { node.replaceChildren(); node.hidden = true; return false; }
    node.hidden = false;
    node.innerHTML = '<a href="https://example.atlassian.net/browse/' + row.jira_issue_key + '">' + row.jira_issue_key + '</a>';
    return true;
  }};"""


def _key_links(page, key):
    return page.evaluate(f"[...document.querySelectorAll('#request-list a')].filter(a => a.textContent === '{key}').length")


def test_page_steps_drawn_by_a_later_tick_leave_one_jira_link(monkeypatch):
    """Review N6: a row whose steps appear on a later tick drops the header link, and gets it back if they go."""
    rows = [_page_rows(PAGE_T0, request_id=str(uuid.uuid4()), jira_issue_key=key,
                       jira_issue_url=ATLASSIAN.replace("49625", key[4:]), jira_status="In Progress")
            for key in ("MAR-1", "MAR-2")]
    page, _state, errors, close = _standalone(monkeypatch, lambda: rows, module="broken", t0=PAGE_T0)
    try:
        _settle(page, f"{LIST}.includes('Jira: MAR-2')")
        page.evaluate(LATE_STEPS)
        page.clock.run_for(15_500)  # the next poll redraws with the new module: MAR-1 steps, MAR-2 header
        _settle(page, "document.querySelectorAll('[data-progress]:not([hidden])').length === 1")
        assert _key_links(page, "MAR-1") == 1 and _key_links(page, "MAR-2") == 1
        page.evaluate("window.lateSteps = true")
        page.clock.run_for(1_000)  # a tick draws MAR-2's steps
        _settle(page, "document.querySelectorAll('[data-progress]:not([hidden])').length === 2")
        assert _key_links(page, "MAR-1") == 1 and _key_links(page, "MAR-2") == 1
        page.evaluate("window.lateSteps = false")
        page.clock.run_for(1_000)  # and a tick that cannot draw them puts the header link back
        _settle(page, "document.querySelectorAll('[data-progress]:not([hidden])').length === 1")
        assert _key_links(page, "MAR-2") == 1
    finally:
        close()

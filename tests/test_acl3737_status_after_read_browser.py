"""ACL-3737: a read that ends shows the account's new status in Company traffic without a page reload.

Offline browser and in-process app, invented data."""
from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from playwright.sync_api import expect

from src.web import account_links, account_state, app as web
from tests import _acl3554_home_site as site
from tests.test_acl3630_account_actions_browser import Stand as ActionsStand, feed, line  # noqa: F401
from tests.test_builder_duplicate_buttons import browser  # noqa: F401

ACCOUNT = "Demo_AM02"


def unread(view):
    for block in view["countries"]:
        for row in block.get("rows") or []:
            if row["account"] == ACCOUNT:
                row["status"], row["has_data"], row["spend"] = {}, False, None
                row["state"] = account_state.account_state(row)
    return view


class Queue(ActionsStand):
    """The queue of status reads: `reading` is in it, `rows` is what it says about finished lists."""
    reading, failed = False, False

    def route(self, r):
        url = urlparse(r.request.url)
        if url.path == "/account-refresh/state":
            queued = [{"account": ACCOUNT}] if self.reading else []
            return r.fulfill(json={"running": False, "queued": queued, "rows": dict(self.rows), "holds": {}})
        if url.path == "/api/company-traffic/own":
            self.asked_lines.append(parse_qs(url.query)["account"])
        if url.path in ("/account-map", "/api/company-traffic"):
            self.whole.append(url.path)
        return super().route(r)


@pytest.fixture
def reads(feed, monkeypatch):  # noqa: F811
    import tests.test_acl3630_account_actions_browser as actions

    monkeypatch.setattr(actions, "Stand", Queue)

    def setup(served):
        served.rows, served.asked_lines, served.whole = {}, [], []

    page = feed(adjust=unread, setup=setup)
    return page


def ask(page):
    page.evaluate("window.aclAccountRefresh.load()")


def status(page):
    return line(page, ACCOUNT, "Colombia").locator(".ct-dot").first


def start(page):
    expect(status(page)).to_have_attribute("data-state", "unknown")
    page.served.reading = True
    ask(page)
    page.served.whole.clear()


def end(page):
    page.served.adjust, page.served.reading = (lambda view: view), False
    ask(page)


def test_a_finished_read_shows_the_new_status_and_keeps_the_page_as_it_was(reads):
    page = reads
    start(page)
    page.locator("#ct-search").fill("Demo_AM0")
    page.locator('[data-ct-market="Latam"]').click()
    row = line(page, ACCOUNT, "Colombia")
    row.locator("[data-ct-account], [data-f^='account:']").first.click()
    page.set_viewport_size({"width": 1440, "height": 400})
    page.evaluate("scrollTo(0, 150)")
    before = page.evaluate("""() => [scrollY, document.getElementById('ct-search').value,
        Array.from(document.querySelectorAll('#ct-root [aria-expanded="true"]'), n => n.dataset.f || n.id),
        Array.from(document.querySelectorAll('#ct-root [aria-pressed="true"]'), n => n.dataset.f || n.textContent)]""")
    assert before[0] > 0 and any(str(x).startswith("account:") for x in before[2]), before
    end(page)
    expect(status(page)).not_to_have_attribute("data-state", "unknown")
    after = page.evaluate("""() => [scrollY, document.getElementById('ct-search').value,
        Array.from(document.querySelectorAll('#ct-root [aria-expanded="true"]'), n => n.dataset.f || n.id),
        Array.from(document.querySelectorAll('#ct-root [aria-pressed="true"]'), n => n.dataset.f || n.textContent)]""")
    assert after == before
    assert page.served.asked_lines == [[ACCOUNT]] and page.served.whole == []    # one line, no whole list
    ask(page)
    page.wait_for_timeout(500)
    assert len(page.served.asked_lines) == 1 and not page.errors, page.errors


def test_a_read_that_ran_between_two_questions_is_seen_by_its_newer_list(reads):
    page = reads
    page.served.rows = {ACCOUNT: {"list_at": "2026-03-01T10:00:00", "state": "ok", "error": ""}}
    page.reload()                                        # what stood before the page was opened asks nothing
    expect(status(page)).to_have_attribute("data-state", "unknown")
    ask(page)
    page.wait_for_timeout(300)
    assert page.served.asked_lines == []
    page.served.adjust = lambda view: view
    page.served.rows = {ACCOUNT: {"list_at": "2026-03-01T11:00:00", "state": "ok", "error": ""}}
    ask(page)
    expect(status(page)).not_to_have_attribute("data-state", "unknown")
    assert page.served.asked_lines == [[ACCOUNT]] and not page.errors, page.errors


def test_a_failed_read_leaves_the_line_as_it_is(reads):
    page = reads
    start(page)
    was = line(page, ACCOUNT, "Colombia").inner_html()
    page.served.rows = {ACCOUNT: {"list_at": "", "state": "failed", "error": "The read was interrupted."}}
    end(page)
    page.wait_for_timeout(700)
    assert line(page, ACCOUNT, "Colombia").inner_html() == was
    assert page.served.asked_lines == [] and not page.errors, page.errors


def test_the_own_line_route_answers_as_the_account_map_and_reads_only_the_asked_account(monkeypatch, tmp_path):
    view = site.amap(monkeypatch, tmp_path)
    whole = web._ct_own_accounts(view)["items"]
    assert len({i["account"] for i in whole}) > 1
    monkeypatch.setattr(web, "get_cached_report", lambda *a, **k: ({"countries": []}, None, []))
    looked = []
    monkeypatch.setattr(web, "_account_status", lambda account: looked.append(account) or {})
    answer = TestClient(web.app, client=("127.0.0.1", 1), base_url="http://localhost").get(
        "/api/company-traffic/own", params={"account": ACCOUNT})
    assert answer.status_code == 200, answer.text
    items = answer.json()["items"]
    assert [(i["account"], i["country"], i["slug"]) for i in items] == \
        [(i["account"], i["country"], i["slug"]) for i in whole if i["account"] == ACCOUNT]
    assert set(looked) == {ACCOUNT}
    assert account_links.accounts_for("country", "Peru")                   # the map itself is unchanged

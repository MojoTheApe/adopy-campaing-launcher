"""ACL-3759: opening an own account in Company traffic asks for a read of its campaigns. Offline, invented data."""
from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import expect

from src.analysis_agent import account_refresh as ar
from tests import test_acl3629_account_tabs_browser as tabs
from tests.test_acl2063_endpoints import world as queue_world  # noqa: F401
from tests.test_acl3628_account_contents import _no_kept_history, ad, campaign, ok, own_list  # noqa: F401
from tests.test_acl3555_home_actions import adset, world  # noqa: F401
from tests.test_acl3629_account_tabs_browser import account, feed, inside, opened, rows_of  # noqa: F401
from tests.test_builder_duplicate_buttons import browser  # noqa: F401
from tests.test_company_traffic import env, stats  # noqa: F401

OWN, OTHER, REQUEST = "Demo_AM01", "Demo_BO11", "/account-refresh/request"


class Reads(tabs.Stand):
    """The queue of reads: what was asked stays queued until the test empties `queue`."""

    def __init__(self, *args):
        super().__init__(*args)
        self.posted, self.queue, self.rows, self.named = [], [], {}, False
        self.answers[OWN] = self.saved_or_not

    def saved_or_not(self, data):
        if self.named:
            return {**data, "listed": True}
        data = {**data, "listed": False}
        for level in ("campaigns", "ads"):
            data[level] = [{**x, "name": None} for x in data[level]]
        return data

    def route(self, r):
        path = urlparse(r.request.url).path
        if path == REQUEST:
            body = r.request.post_data
            self.posted.append("retry" if "retry" in body else "attention")
            assert OWN in body
            self.queue = [{"account": OWN}]
            return r.fulfill(json={"ok": True, "queued": True, "reason": "queued"})
        if path == "/api/company-traffic/own":                     # the lines of the map, asked again after a read
            return r.fulfill(json={"items": []})
        if path == "/account-map":
            return r.fulfill(status=404, body="")
        if path == "/account-refresh/state":
            return r.fulfill(json={"ok": True, "queued": self.queue, "rows": self.rows, "holds": {}})
        return super().route(r)


@pytest.fixture
def reads(feed, monkeypatch):  # noqa: F811
    monkeypatch.setattr(tabs, "Stand", Reads)
    return feed


def said(box):
    return box.locator("td > p.ct-note")


def test_one_read_for_an_opened_own_account_and_its_names_come_in_place(reads):
    page = reads()
    box = opened(page, OWN, "Peru")
    expect(said(box)).to_have_text("Reading the campaigns of this account…")
    account(page, OWN).click()                                     # closed and opened again while it is read
    account(page, OWN).click()
    expect(said(box)).to_have_text("Reading the campaigns of this account…")
    assert page.served.posted == ["attention"]
    expect(rows_of(box).first).to_contain_text("Campaign name not known")
    first = rows_of(box).first.get_attribute("data-key")
    expect(rows_of(box)).to_have_count(4)                          # the nameless campaigns stand opened
    shown = 4
    page.evaluate("window.notReloaded = 1")
    page.served.named, page.served.queue = True, []
    expect(rows_of(box).first).to_contain_text("Demo Campaign", timeout=9000)
    expect(said(box)).to_have_count(0)
    expect(rows_of(box)).to_have_count(shown)
    expect(box.locator(f'tr.ct-it[data-key="{first}"] button.ct-branch')).to_have_attribute("aria-expanded", "true")
    assert page.evaluate("window.notReloaded") == 1 and page.served.posted == ["attention"] and not page.errors, page.errors


def test_nothing_but_opening_asks(reads):
    page = reads()
    page.locator('#ct-body [data-ct-fold="open"]').click()
    page.locator("#ct-search").fill("Demo")
    for view in ("board", "compact", "list"):
        page.locator(f'[data-ct-view="{view}"]').click()
    page.locator('#ct-body [data-ct-advice="stop"]').click()
    page.locator('#ct-body [data-ct-advice="stop"]').click()
    page.evaluate("document.dispatchEvent(new Event('acl:report-refreshed'))")
    page.wait_for_timeout(500)
    assert page.served.posted == []


def test_another_buyers_account_asks_for_no_read(reads):
    page = reads()
    box = opened(page, OTHER, "Peru")
    expect(said(box)).to_have_count(0)
    assert page.served.posted == [] and not page.errors, page.errors


def test_without_a_list_it_says_so_with_retry_and_a_failed_read_says_why(reads):
    page = reads()
    box = opened(page, OWN, "Peru")
    page.served.queue = []                                          # over, and still no list
    expect(said(box)).to_contain_text("The campaigns of this account are not read yet.", timeout=9000)
    retry = said(box).get_by_role("button")
    retry.click()
    expect(said(box)).to_have_text("Reading the campaigns of this account…")
    page.served.rows = {OWN: {"state": "failed", "error": "Multilogin did not answer.\nmore", "list_at": ""}}
    page.served.queue = []
    expect(said(box)).to_contain_text("The campaigns were not read: Multilogin did not answer.", timeout=9000)
    expect(said(box)).not_to_contain_text("more")
    expect(retry).to_be_enabled()
    assert page.served.posted == ["attention", "retry"] and not page.errors, page.errors


def test_spend_without_an_ad_set_name_says_so_on_its_row(reads):
    page = reads()

    def unnamed(data):
        data["adsets"] = [{**data["adsets"][0], "key": "s:unknown", "name": None}]
        return {**data, "listed": True}
    page.served.answers[OWN] = unnamed
    box = opened(page, OWN, "Peru")
    box.get_by_role("tab", name="Ad sets ").click()
    expect(rows_of(box).first).to_contain_text("The statistics do not name the ad set of this spend.")


@pytest.mark.parametrize("fresh, held, reason", [(True, False, "fresh"), (False, True, "profile_held")])
def test_a_recently_read_account_and_a_held_profile_are_not_read(queue_world, monkeypatch, fresh, held, reason):  # noqa: F811
    _web, client, q, reads_, _starts = queue_world
    monkeypatch.setattr(ar, "is_fresh", lambda *a, **k: fresh)
    monkeypatch.setattr(ar, "_held_blocks", lambda *a: held)
    answer = client.post(REQUEST, data={"account": "A", "trigger": "attention"}).json()
    assert (answer["queued"], answer["reason"]) == (False, reason)
    q._drain_once()
    assert reads_ == []


def test_the_contents_say_whether_an_own_list_is_saved_and_only_for_an_own_account(world):  # noqa: F811
    assert ok()["listed"] is False
    assert "listed" not in ok(buyer="Bob")
    own_list(world, adset(), campaigns=[campaign()], ads=[ad("101", "1_a")])
    assert ok()["listed"] is True

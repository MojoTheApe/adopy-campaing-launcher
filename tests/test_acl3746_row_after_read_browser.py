"""ACL-3746: after a read the line and the Manage row show an open profile, and a note saved meanwhile stays.

Offline browser, invented data."""
from __future__ import annotations

from urllib.parse import urlparse

from playwright.sync_api import expect

from tests.test_acl3630_account_actions_browser import feed, line  # noqa: F401
from tests.test_acl3737_status_after_read_browser import ACCOUNT, Queue, ask, end, reads, start  # noqa: F401
from tests.test_builder_duplicate_buttons import browser  # noqa: F401

# Строка Manage той же разметки, что строит feed_manage.js.
MANAGE_ROW = """a => { const t = document.createElement('table'); t.className = 'amap-grid'; t.id = 'demo-manage';
  t.innerHTML = '<tbody><tr><td class="amap-acc"></td><td class="amap-list" data-account="' + a + '"></td></tr></tbody>';
  document.body.appendChild(t); return window.aclWarmRefresh(); }"""


def own_line(page):
    return line(page, ACCOUNT, "Colombia")


def test_a_profile_the_read_left_open_is_shown_open_in_the_feed_and_in_manage(reads):  # noqa: F811
    page = reads
    start(page)
    page.evaluate(MANAGE_ROW, ACCOUNT)
    expect(page.locator("#demo-manage .warm-act")).to_have_text("Open")
    expect(own_line(page).locator(".ct-open")).to_be_visible()
    page.served.warm[ACCOUNT] = "open"                   # the read started the profile and kept the window
    end(page)
    expect(own_line(page).locator(".ct-opened")).to_be_visible()
    expect(own_line(page).locator(".ct-open")).to_be_hidden()
    expect(page.locator("#demo-manage .warm-act")).to_have_text("Close")
    assert page.served.whole == [] and not page.errors, page.errors


def test_a_note_saved_while_the_line_is_on_its_way_stays(reads):  # noqa: F811
    page = reads
    start(page)
    held, answer = [], page.served.route

    def route(r):
        if urlparse(r.request.url).path == "/api/company-traffic/own":
            held.append(r)
            return None
        return answer(r)

    page.served.route = route
    page.unroute("**/*")
    page.route("**/*", route)
    end(page)
    page.wait_for_timeout(500)
    assert len(held) == 1
    page.evaluate("""a => document.dispatchEvent(new CustomEvent('acl:note-state',
      { detail: { kind: 'account', key: a, text: 'Fresh note', error: '' } }))""", ACCOUNT)
    expect(own_line(page).locator(".ct-notef")).to_contain_text("Fresh note")
    answer(held[0])                                      # the answer was built before the save
    expect(own_line(page).locator(".ct-dot").first).not_to_have_attribute("data-state", "unknown")
    expect(own_line(page).locator(".ct-notef")).to_contain_text("Fresh note")
    assert not page.errors, page.errors

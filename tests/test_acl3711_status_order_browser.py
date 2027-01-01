"""ACL-3711: a late answer to an older status request never replaces the newer state of an account.

The order of the answers is set by the test itself. Offline browser, invented data."""
from __future__ import annotations

from pathlib import Path

import pytest
from playwright.sync_api import expect

from tests.test_acl3554_home_browser import FONTS  # noqa: F401
from tests.test_acl3630_account_actions_browser import acts
from tests.test_acl3635_team_feed_browser import TEAM, feed  # noqa: F401
from tests.test_builder_duplicate_buttons import browser  # noqa: F401

PARTIAL = Path(__file__).resolve().parents[1] / "src/web/templates/_buyer_hold.html"

# fetch that answers only when the test says so: `asked[n]` is the n-th request of the page.
STAND = """() => {
  window.asked = [];
  window.fetch = url => new Promise((answer, fail) => asked.push({url: String(url), answer, fail}));
  window.ok = (n, accounts) => asked[n].answer({ok: true, json: () => Promise.resolve({accounts})});
  window.slot = name => document.body.appendChild(aclBuyerHold.slot(name));
  window.held = {known: true, held: true, by: 'Lead', until: '18:00'};
  window.free = {known: true, held: false};
}"""


@pytest.fixture
def partial(browser):  # noqa: F811
    page = browser.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.set_content("<!doctype html><body>" + PARTIAL.read_text(encoding="utf-8") + "</body>")
    page.evaluate(STAND)
    yield page
    assert not errors, errors
    page.close()


@pytest.mark.parametrize("older", ["ok(0, {A: free})", "asked[0].answer({ok: false})", "asked[0].fail(new Error('x'))"],
                         ids=["answer", "error status", "no answer"])
def test_a_late_older_answer_does_not_replace_the_newer_one(partial, older):
    got = partial.evaluate("""async older => {
      slot('A');
      const first = aclBuyerHold.refresh(), second = aclBuyerHold.refresh();
      ok(1, {A: held}); await second;
      eval(older); await first;
      return [aclBuyerHold.states.A.held, document.querySelector('.acl-bh-slot').textContent];
    }""", older)
    assert got[0] is True and "with buyer Lead until 18:00" in got[1], got


def test_an_account_that_only_the_older_request_asked_for_gets_its_state(partial):
    got = partial.evaluate("""async () => {
      slot('A'); slot('B');
      const first = aclBuyerHold.refresh();
      document.querySelector('[data-bh-account="B"]').remove();
      const second = aclBuyerHold.refresh();
      ok(1, {A: held}); await second;
      ok(0, {A: free, B: free}); await first;
      return [aclBuyerHold.states.A.held, aclBuyerHold.states.B];
    }""")
    assert got == [True, {"known": True, "held": False}]


def test_an_answer_sent_before_return_does_not_undo_it(partial):
    partial.evaluate("""async () => {
      slot('A');
      const first = aclBuyerHold.refresh();
      ok(0, {A: {...held, mine: true}}); await first;
      window.late = aclBuyerHold.refresh();
      aclBuyerHold.act(document.querySelector('.acl-bh-slot'), 'return');
    }""")
    partial.wait_for_function("() => asked.some(a => a.url.endsWith('/return'))")
    got = partial.evaluate("""async () => {
      const post = asked.find(a => a.url.endsWith('/return'));
      post.answer({json: () => Promise.resolve({ok: true})});
      await new Promise(done => setTimeout(done, 0));
      ok(1, {A: held}); await late;
      return document.querySelector('.acl-bh-slot').textContent;
    }""")
    assert "on the server" in got, got


def test_the_lead_opens_a_team_account_on_the_laptop_with_a_delayed_older_answer(feed):  # noqa: F811
    page = feed()
    waiting = []
    page.route("**/api/buyer-holds?*", waiting.append)
    box = acts(page, TEAM, "Peru")
    box.get_by_role("button", name="Open on my laptop").click()
    for _ in range(100):                       # the click's own read, then the one for the new slot
        if len(waiting) >= 2:
            break
        page.wait_for_timeout(50)
    assert len(waiting) == 2
    stale = {"accounts": {TEAM: {"known": True, "held": False}}}
    waiting[0].fulfill(json=stale)             # the lead takes the profile on this answer
    chip = box.locator(".acl-bh-slot")
    expect(chip).to_contain_text("with buyer Lead until 18:00")
    with page.expect_response("**/api/buyer-holds?*"):
        waiting[1].fulfill(json=stale)         # sent before Take, answers after it
    page.wait_for_timeout(200)
    expect(chip).to_contain_text("with buyer Lead until 18:00", timeout=1)
    assert page.served.taken == [TEAM] and not page.errors, page.errors

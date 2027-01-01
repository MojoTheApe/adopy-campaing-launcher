"""ACL-3255: the builder rail judges an account with blocks in several countries by each country's own link.

The real page, two country blocks of one made-up account, every request a stub.
"""
from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlparse

import pytest

from tests.test_acl3225_builder_render import LA, LB, _render

pw_sync = pytest.importorskip("playwright.sync_api")
STATIC = Path(__file__).resolve().parents[1] / "src/web/static"
READY = {"missing_map_fields": [], "has_map_entry": True}
#: Mexico has a saved link; Germany has a saved Jira task link instead of one.
TWO = {**READY, "link": "", "link_status": "tracking", "account_link_status": "empty",
       "links": {"MX": LA, "DE": LB}, "links_status": {"MX": "tracking", "DE": "jira"}}


@pytest.fixture(scope="module")
def browser():
    with pw_sync.sync_playwright() as pw:
        b = pw.chromium.launch(executable_path=os.environ.get("ACL_BROWSER_EXECUTABLE") or None)
        yield b
        b.close()


def _states(browser, pf, countries, rows=None):
    """{country: (state class, why)} of the account's rows in the rail, one campaign in every country block.

    ``rows``, when given, is filled with {country: exact outerHTML of that account row}."""
    html = _render(pf, countries)
    page = browser.new_page(viewport={"width": 1400, "height": 800})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    def route(r):
        path = urlparse(r.request.url).path
        if r.request.resource_type == "document":
            r.fulfill(content_type="text/html", body=html)
        elif path.startswith("/static/") and (STATIC / path[len("/static/"):]).is_file():
            r.fulfill(path=str(STATIC / path[len("/static/"):]))
        else:
            r.fulfill(json={"files": [], "texts": [], "rows": [], "profiles": [], "waiting": False, "docs": {}})

    page.route("**/*", route)
    page.goto("http://acl.test/")
    page.evaluate("""() => document.querySelectorAll('form.open-account-form').forEach(f => {
      cbAddSlot(f); f.dispatchEvent(new Event('input', {bubbles: true})); })""")
    page.wait_for_function("n => document.querySelectorAll('.cbd-acc').length === n", arg=len(countries), polling=100)
    states = page.evaluate("""() => Object.fromEntries(Array.from(document.querySelectorAll('.cbd-acc'), box => {
      const dot = box.querySelector('.cbd-acc-state');
      return [box.dataset.acc.split('|')[0], [dot.className.split('cbd-acc-st-')[1], dot.title]];
    }))""")
    if rows is not None:
        rows.update(page.evaluate("""() => Object.fromEntries(Array.from(document.querySelectorAll('.cbd-acc'),
          box => [box.dataset.acc.split('|')[0], box.querySelector('.cbd-account').outerHTML]))"""))
    shot = os.environ.get("ACL_3255_SCREENSHOT")
    if shot and len(countries) > 1:
        page.evaluate("cbDrawer.open()")
        page.wait_for_timeout(500)
        page.screenshot(path=shot)
    assert not errors, errors
    page.close()
    return states


def test_two_countries_in_different_states_show_both(browser):
    states = _states(browser, TWO, ("Mexico", "Germany"))
    assert states["mexico"] == ["ok", "Account is configured"]
    assert states["germany"] == ["warn", "Needs setup: tracking link"]


def test_a_country_without_its_own_link_uses_the_account_link(browser):
    pf = {**READY, "link": LA, "link_status": "tracking", "account_link_status": "tracking",
          "links": {"DE": LB}, "links_status": {"DE": "jira"}}
    states = _states(browser, pf, ("Mexico", "Germany"))
    assert states["mexico"][0] == "ok" and states["germany"][0] == "warn", states


def test_a_country_without_its_own_link_needs_setup_when_the_account_has_none(browser):
    pf = {**READY, "link": "", "link_status": "tracking", "account_link_status": "empty",
          "links": {"DE": LB}, "links_status": {"DE": "tracking"}}
    states = _states(browser, pf, ("Mexico", "Germany"))
    assert states["mexico"] == ["warn", "Needs setup: tracking link"], states
    assert states["germany"] == ["ok", "Account is configured"], states


def _main_row(state: str, why: str, sign: str) -> str:
    """The account row of a one-country account as main rendered it before ACL-3255 (captured at 8abf18568).

    Nothing in this row is dynamic, so it is compared as is. The three states differ only in the mark."""
    return (
        '<div class="cbd-account"><label class="cbd-tick cbd-acc-tick" title="Select every campaign of Acct One">'
        '<input type="checkbox" class="cbd-acc-tick-box" aria-label="Select all campaigns of Acct One"></label>'
        '<button type="button" class="cbd-acc-toggle" data-act="acc-toggle" data-key="germany|Acct One" '
        'aria-expanded="true" aria-label="Collapse account Acct One" title="Collapse this account">▾</button>'
        '<span class="cbd-acc-name" title="Acct One">Acct One</span>'
        f'<span class="cbd-ind cbd-acc-state cbd-acc-st-{state}" title="{why}"><span>{sign}</span></span>'
        '<span class="cbd-acc-count">1</span><button type="button" class="cbd-acc-add" data-act="add-here" '
        'data-country="germany" data-account="Acct One" title="Add a campaign to Acct One" '
        'aria-label="Add a campaign to Acct One">+</button></div>')


ONE = {**READY, "link": LA, "link_status": "tracking", "account_link_status": "tracking", "links": {},
       "links_status": {}}
CONFIGURED = ("ok", "Account is configured", "✓")


@pytest.mark.parametrize("pf,mark", [
    (ONE, CONFIGURED),
    ({**ONE, "missing_map_fields": ["profile_id"]}, ("warn", "Needs setup: profile_id", "!")),
    ({**ONE, "link": "", "link_status": "empty", "account_link_status": "empty"},
     ("warn", "Needs setup: tracking link", "!")),
    # this country's own link differs from the account state: one country still shows the account state
    (TWO, CONFIGURED),
], ids=["configured", "needs-setup", "no-link", "own-link-differs"])
def test_a_single_country_account_row_is_byte_identical_to_main(browser, pf, mark):
    rows: dict[str, str] = {}
    _states(browser, pf, ("Germany",), rows)
    assert rows == {"germany": _main_row(*mark)}

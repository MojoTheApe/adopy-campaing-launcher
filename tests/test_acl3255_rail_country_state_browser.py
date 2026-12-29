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


def _states(browser, pf, countries):
    """{country: (state class, why)} of the account's rows in the rail, one campaign in every country block."""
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


def test_a_single_country_account_keeps_the_account_state(browser):
    """One block: the account-level state as before, even where this country's own link differs."""
    assert _states(browser, TWO, ("Germany",))["germany"] == ["ok", "Account is configured"]

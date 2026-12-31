"""ACL-3636: Home has one feed. The second list of the person's accounts is gone; what stood beside it works.

Offline browser, invented data."""
from __future__ import annotations

import pytest
from playwright.sync_api import expect

from tests import _acl3554_home_site as site
from tests.test_acl3554_home_browser import home  # noqa: F401
from tests.test_acl3555_home_actions_browser import duplicate_their_mexico_launch
from tests.test_acl3555_home_actions_browser import home as acting  # noqa: F401
from tests.test_acl3630_account_actions_browser import feed, menu as menu_country  # noqa: F401
from tests.test_builder_duplicate_buttons import browser  # noqa: F401


@pytest.mark.parametrize("role", ["buyer", "team_lead", "admin"])
def test_one_feed_and_the_blocks_below(home, role):
    page = home(role)
    expect(page.locator("#ct-root")).to_have_count(1)
    expect(page.locator("#aov, .amap-head, #amap-search-all, #amap-new-country, #amap-slot table")).to_have_count(0)
    expect(page.locator("#view-home")).not_to_contain_text("My campaigns")
    available = page.locator("#amap-slot .amap-available")
    expect(available).to_have_count(1)
    available.locator(":scope > summary").click()
    assert available.get_attribute("open") is not None
    for block in ("#ual-root", "#mb-root"):
        expect(page.locator("#amap-slot " + block)).to_have_count(1)
    assert page.evaluate("""() => !!(document.getElementById('ct-root')
        .compareDocumentPosition(document.querySelector('#amap-slot .amap-available')) & Node.DOCUMENT_POSITION_FOLLOWING)""")
    assert not page.errors, page.errors


def test_manage_of_the_country_menu_opens_that_countrys_page(acting):
    page = acting()                                     # the sidebar of this stand has the Mexico pages
    menu_country(page, "Mexico").get_by_role("menuitem", name="Manage").click()
    expect(page.locator(".view-panel.active")).to_have_id("view-country-mexico-manage")
    assert not page.errors, page.errors


def test_a_duplicate_opens_in_the_builder_block_of_its_country(acting):
    page = acting()
    duplicate_their_mexico_launch(page).locator(".dp-go").click()
    expect(page.locator(".cb-slot")).to_have_count(1)
    slug = page.evaluate("window.aclCompanyTraffic.builderSlug('Demo_AM07', 'Mexico')")
    assert slug == "mexico"
    row = page.locator(f'#manage-builder-{slug} .cb-acc-row[data-acc-label="Demo_AM07"], '
                       f'#cbd-root .cb-acc-row[data-acc-label="Demo_AM07"]')
    assert row.count() >= 1
    assert not page.errors, page.errors


def test_the_old_saved_choices_of_the_removed_list_do_no_harm(home):
    page = home()
    page.evaluate("""() => { for (const [k, v] of [['acl.aov.view', 'compact'], ['acl.aov.open', '{"Peru":false}'],
        ['acl.home.campaigns', 'closed'], ['acl.amap.buyers.open', '1']]) localStorage.setItem(k, v); }""")
    page.reload()
    expect(page.locator("#ct-body .ct-tiles")).to_have_count(1)
    expect(page.locator("#amap-slot .amap-available")).to_have_count(1)
    site.open_accounts(page)
    expect(page.locator("#ct-body tr.ct-row").first).to_be_visible()
    assert not page.errors, page.errors


def test_a_period_comparison_still_draws_its_numbers():
    from src.web.app import templates
    from tests.test_acl110_missing_rows import fixtures

    _report, amap, compare = fixtures()
    html = templates.env.get_template("_account_map.html").render(amap=amap, compare=compare, mlx={})
    assert 'class="amap-head"' in html and 'id="amap-search-all"' in html and 'class="amap-grid-head"' in html
    assert 'id="amap-totals"' in html and 'class="amap-country' in html and "cmp-" in html

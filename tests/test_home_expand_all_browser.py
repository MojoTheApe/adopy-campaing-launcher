"""My campaigns on Home: Expand all and Collapse all. Offline browser, invented data."""
from __future__ import annotations

import pytest
from playwright.sync_api import expect

from tests import _acl3554_home_site as site
from tests.test_acl3554_home_browser import home  # noqa: F401
from tests.test_builder_duplicate_buttons import browser  # noqa: F401

SHOWN = "#aov tr.ct-launch:visible"


def fold_button(page, name):
    """Of My campaigns: Company traffic has a pair with the same names (ACL-3629)."""
    return page.locator("button[data-aov-fold]").filter(has_text=name)


def fold(page, name):
    fold_button(page, name).click()


def test_collapse_all_hides_every_campaign_and_expand_all_shows_them_again(home):
    page = home()
    total = page.locator(SHOWN).count()
    assert total > 1
    fold(page, "Collapse all")
    expect(page.locator(SHOWN)).to_have_count(0)
    assert page.locator('#aov .ct-toggle[aria-expanded="true"]').count() == 0
    assert page.locator("#aov tr.aov-row:visible").count() == len(site.MY_ACCOUNTS)     # the accounts themselves stay
    fold(page, "Expand all")
    expect(page.locator(SHOWN)).to_have_count(total)
    assert not page.errors, page.errors


def test_one_account_still_opens_and_closes_by_itself(home):
    page = home()
    row = page.locator("#aov tr.aov-row", has_text="Demo_AM01")
    fold(page, "Collapse all")
    row.locator(".ct-toggle").click()
    expect(page.locator(SHOWN)).to_have_count(2)            # its own two campaigns only
    row.locator(".ct-toggle").click()
    expect(page.locator(SHOWN)).to_have_count(0)


def test_the_choice_survives_a_reload(home):
    page = home()
    fold(page, "Collapse all")
    page.reload()
    expect(page.locator("#aov .ct-toggle").first).to_be_visible()
    expect(page.locator(SHOWN)).to_have_count(0)
    fold(page, "Expand all")
    page.reload()
    expect(page.locator(SHOWN).first).to_be_visible()


def test_neither_button_asks_for_an_account_read_and_collapse_closes_the_ads_list(home):
    page = home()
    asked = []
    page.on("request", lambda r: asked.append(r.url) if r.method == "POST" else None)
    fold(page, "Collapse all")
    fold(page, "Expand all")
    assert asked == []
    caret = page.locator("#aov .amap-caret").first
    if not caret.count():
        pytest.skip("the campaign tree is off on this page")
    caret.click()
    expect(page.locator("#aov tr.amap-open")).to_have_count(1)
    fold(page, "Collapse all")
    expect(page.locator("#aov tr.amap-open")).to_have_count(0)


def test_compact_view_has_no_fold_buttons(home):
    page = home()
    page.locator('[data-aov-view="compact"]').click()
    expect(fold_button(page, "Collapse all")).to_be_hidden()


def test_the_buttons_work_from_the_keyboard_and_keep_the_focus(home):
    page = home()
    button = fold_button(page, "Collapse all")
    button.focus()
    page.keyboard.press("Enter")
    expect(page.locator(SHOWN)).to_have_count(0)
    expect(button).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(fold_button(page, "Expand all")).to_be_focused()
    page.keyboard.press("Space")
    expect(page.locator(SHOWN).first).to_be_visible()


def test_on_a_phone_the_buttons_fit_and_work(home):
    page = home(width=390)
    fold(page, "Collapse all")
    expect(page.locator(SHOWN)).to_have_count(0)
    for name in ("Expand all", "Collapse all"):
        box = fold_button(page, name).bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= 390
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_without_browser_storage_the_buttons_still_work(home):
    page = home()
    page.add_init_script("""for (const m of ['getItem', 'setItem']) {
      const real = Storage.prototype[m];
      Storage.prototype[m] = function (key) {
        if (key === 'acl.home.campaigns') throw new DOMException('denied', 'SecurityError');
        return real.apply(this, arguments);
      };
    }""")
    page.reload()
    expect(page.locator(SHOWN).first).to_be_visible()       # nothing remembered: opened, as before
    fold(page, "Collapse all")
    expect(page.locator(SHOWN)).to_have_count(0)
    fold(page, "Expand all")
    expect(page.locator(SHOWN).first).to_be_visible()
    assert not page.errors, page.errors

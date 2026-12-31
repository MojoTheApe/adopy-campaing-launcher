"""ACL-3626: Home shows Raise, Stop and Check only. Offline browser, invented data."""
from __future__ import annotations

import pytest
from playwright.sync_api import expect

from tests import _acl3554_home_site as site
from tests.test_acl3554_home_browser import FONTS, TILES, home  # noqa: F401
from tests.test_builder_duplicate_buttons import browser  # noqa: F401

# CPL above the limit of the country: the viewer's (Mexico, limit $25), another buyer's (Chile, limit $30),
# and a seven-digit one. Peru has no limit.
CHECKS = [(0, "Mexico", "Demo_AM06", 1, 130, 4, 0), (1, "Chile", "Demo_NV23", 1, 190, 3, 1),
          (3, "Ecuador", "Demo_BO14", 1, 170, 2, 0)]
REASONS = {"MX_Demo_Offer_1": "CPL $33 is above the $25 limit", "CL_Demo_Offer_1": "CPL $64 is above the $30 limit",
           "EC_Demo_Offer_1": "CPL $85 is above the $20 limit"}


def traffic() -> dict:
    return site.answer(site.frame([*site.LAUNCHES, *CHECKS]))


def marked(data, advice) -> list:
    return [r for r in data["rows"] if r["advice"] == advice]


def test_buttons_count_the_rows_they_show_and_a_second_click_clears(home):
    data = traffic()
    page = home(traffic=data)
    buttons = page.locator("#ct-body [data-ct-advice]")
    counts = {a: len(marked(data, a)) for a in ("raise", "stop", "check")}
    assert counts["check"] == 3 and all(counts.values())
    expect(buttons).to_have_text([f"All campaigns {len(data['rows'])}", f"Raise {counts['raise']}",
                                  f"Stop {counts['stop']}", f"Check {counts['check']}"])
    everything = page.locator("#ct-body tr.ct-row").count()
    for advice, number in counts.items():
        button = page.locator(f'[data-ct-advice="{advice}"]')
        button.click()
        expect(button).to_have_attribute("aria-pressed", "true")
        expect(page.locator("#ct-body tr.ct-row")).to_have_count(number)
        button.click()
        expect(button).to_have_attribute("aria-pressed", "false")
        expect(page.locator('[data-ct-advice=""]')).to_have_attribute("aria-pressed", "true")
        expect(page.locator("#ct-body tr.ct-row")).to_have_count(everything)
    assert not page.errors, page.errors


def test_check_is_on_the_card_of_the_buyer_on_the_row_and_on_the_board(home):
    page = home(traffic=traffic())
    cards = {t["who"]: t["text"] for t in page.evaluate(TILES)}
    assert "1 check" in cards["alex moor"] and "3 check" in cards[""] and "check" not in cards["mira stone"]
    page.locator('[data-ct-advice="check"]').click()
    chips = page.locator("#ct-body tr.ct-row .ct-chk")
    expect(chips).to_have_text(["Check CPL"] * 3)
    assert sorted(chips.evaluate_all("els => els.map(e => e.title)")) == sorted(REASONS.values())
    page.locator('[data-ct-advice=""]').click()
    words = [page.locator("#ct-body").inner_text()]
    page.locator('[data-ct-view="board"]').click()
    assert [t.rsplit(None, 1)[0] for t in page.locator("#ct-body .ct-col h3").all_inner_texts()] == [
        "Raise my budget", "Stop", "Check", "Duplicate from others"]
    check = page.locator('#ct-body [data-column="check"] .ct-item')
    expect(check).to_have_count(3)
    assert "ct-mine" in check.first.get_attribute("class"), "own campaigns come first"
    got = check.evaluate_all("els => els.map(e => [e.querySelector('b').textContent, e.querySelector('.ct-chk').textContent])")
    assert dict(got) == REASONS
    words.append(page.locator("#ct-body").inner_text())
    for text in words:
        assert "Too early" not in text and "Keep" not in text
    assert not page.errors, page.errors


# Marks and buttons that stick out of their cell or card.
OUT = """() => [...document.querySelectorAll('#ct-body :is(.ct-chk, .ct-act, .ct-row .ct-actions button, .ct-item button, .ct-tile span)')]
  .filter(e => { const box = e.closest('td, .ct-item, .ct-tile, .ct-acts'); if (!box || !e.offsetParent) return false;
    const a = e.getBoundingClientRect(), b = box.getBoundingClientRect(); return a.left < b.left - 1 || a.right > b.right + 1; })
  .map(e => e.textContent)"""


@pytest.mark.parametrize("font", FONTS)
@pytest.mark.parametrize("width,theme", [(1600, "light"), (1440, "light"), (1366, "dark"), (390, "light")])
def test_the_screen_fits_with_check(home, width, theme, font):
    page = home(width=width, traffic=traffic(), font=font)
    page.evaluate("theme => document.documentElement.setAttribute('data-theme', theme)", theme)
    for view in ("list", "board"):
        page.locator(f'[data-ct-view="{view}"]').click()
        if view == "list":
            page.locator('[data-ct-advice="check"]').click()
            expect(page.locator("#ct-body tr.ct-row .ct-chk")).to_have_count(3)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (view, "sideways page scroll")
        assert page.evaluate(OUT) == [], view
    assert not page.errors, page.errors

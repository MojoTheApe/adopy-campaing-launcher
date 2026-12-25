"""ACL-3535: меню страны и вкладки Workbench вместо прежних разделов."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_acl1799_workbench_browser import browser  # noqa: E402,F401
import test_acl3528_layout_browser as LAYOUT  # noqa: E402

BENCH = "#view-country-costa-rica-workbench"


@pytest.fixture(scope="module")
def html():
    row = {"spend": 10.0, "leads": 5, "deposits": 1, "net": 5.0}

    fixture = LAYOUT.workbench_fixture

    def full():
        report, *rest = fixture()
        report["countries"][0].update(
            asset_summary=[{"offer": a, **row} for a in ("Alpha", "Aramco Form")],
            asset_variants=[{"offer": "Alpha", "variant": "LP1", **row}],
            variants=[{"variant": "LP1", "is_untagged": False, **row}], targeting=[{"interest": "FX", **row}])
        return (report, *rest)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(LAYOUT, "workbench_fixture", full)
        return LAYOUT._render(compare=False)


def _open(browser, html, view, width=1280, theme="dark"):  # noqa: F811
    ctx = browser.new_context(viewport={"width": width, "height": 900}, color_scheme=theme)
    p = ctx.new_page()
    p.route("**/*", lambda r: r.fulfill(content_type="text/html", body=html) if r.request.resource_type == "document"
            else r.fulfill(json={"files": [], "texts": [], "rows": [], "profiles": [], "waiting": False}))
    p.goto("http://acl.test/#" + view)
    return p


def test_the_open_country_is_framed_with_a_line_and_plain_items(browser, html):  # noqa: F811
    p = _open(browser, html, "home")
    p.click('.sidebar-country-btn[data-country="costa-rica"]')
    block = p.locator('.sidebar-country.expanded')
    assert block.locator('.sidebar-link').all_text_contents() == ITEMS
    look = block.evaluate("""e => ({ frame: getComputedStyle(e).borderTopWidth + getComputedStyle(e).borderTopStyle,
      line: getComputedStyle(e.querySelector('.sidebar-sections')).borderLeftWidth })""")
    assert look == {"frame": "1pxsolid", "line": "2px"}
    assert p.locator('.sidebar-country .sb-ftd-country').count() == 1       # «You / Everyone» у страны остаётся
    p.context.close()


ITEMS = ["Workbench", "Best builds", "Accounts"]


@pytest.mark.parametrize("old,tab,folded", [
    ("assets", "assets", False), ("landings", "landings", True), ("trend", "trend", False), ("combos", "setups", True),
    ("targeting", "targets", True), ("creatives", "creatives", True), ("optimization", "optimization", False)])
def test_an_old_address_opens_its_tab_with_the_whole_table(browser, html, old, tab, folded):  # noqa: F811
    p = _open(browser, html, "country-costa-rica-" + old)
    p.wait_for_selector(f"{BENCH}.active")
    assert p.locator(f"{BENCH} [data-cw-tab][aria-selected=true]").get_attribute("data-cw-tab") == tab
    part = p.locator(f"#view-country-costa-rica-{old}")
    assert part.is_visible()
    assert part.evaluate("e => e.tagName === 'DETAILS'") is folded
    if folded:
        assert part.evaluate("e => e.open")
    assert p.locator(f"{BENCH} [data-cw-part]:visible").count() == 1
    if folded:                                   # из меню та же вкладка открывается со свёрнутой таблицей
        p2 = _open(browser, html, "country-costa-rica-workbench")
        p2.click(f'{BENCH} [data-cw-tab="{tab}"]')
        p2_part = p2.locator(f"#view-country-costa-rica-{old}")
        assert p2_part.is_visible() and not p2_part.evaluate("e => e.open")
        p2.context.close()
    p.context.close()


def test_trend_keeps_its_address_and_follows_the_asset(browser, html):  # noqa: F811
    p = _open(browser, html, "country-costa-rica-workbench")
    p.click(f'{BENCH} [data-cw-tab="trend"]')
    assert p.evaluate("location.hash") == "#country-costa-rica-trend"
    part = p.locator("#view-country-costa-rica-trend")
    assert part.locator("tr[data-offer]:visible").count() == 1
    p.reload()
    assert part.is_visible()
    p.click(f'{BENCH} [data-cw-asset="Alpha"]')           # у ассета Alpha строк в Trend нет
    assert part.locator("tr[data-offer]:visible").count() == 0
    assert part.get_by_text("No trend for this asset.").is_visible()
    p.click(f'{BENCH} [data-cw-asset=""]')
    assert part.locator("tr[data-offer]:visible").count() == 1
    p.click(f'{BENCH} [data-cw-tab="buyers"]')
    assert p.evaluate("location.hash") == "#country-costa-rica-workbench" and not part.is_visible()
    p.context.close()


def test_optimization_says_it_is_the_whole_country(browser, html):  # noqa: F811
    p = _open(browser, html, "country-costa-rica-optimization")
    assert "Whole country, all assets" in p.locator("#view-country-costa-rica-optimization").inner_text()
    p.context.close()


def test_the_tabs_work_with_the_keyboard(browser, html):  # noqa: F811
    p = _open(browser, html, "country-costa-rica-workbench")
    p.focus(f'{BENCH} [data-cw-tab="trend"]')
    p.keyboard.press("Enter")
    assert p.evaluate("document.activeElement.dataset.cwTab") == "trend"
    p.context.close()


def test_the_assets_tab_shows_the_chosen_asset_and_its_landings(browser, html):  # noqa: F811
    p = _open(browser, html, "country-costa-rica-assets")
    part = p.locator("#view-country-costa-rica-assets")
    assert part.locator("tr.asset-row:visible").count() == 2 and part.locator('a[href="/export/assets"]').is_visible()
    p.click(f'{BENCH} [data-cw-asset="Alpha"]')
    assert part.locator("tr.asset-row:visible").count() == 1
    part.locator("tr.asset-row:visible").click()
    assert "LP1" in part.locator(".asset-variant-detail").inner_text()
    p.context.close()

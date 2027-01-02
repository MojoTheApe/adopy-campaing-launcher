"""ACL-3738: the buyer-hold label is readable in both themes (window "Rules and history", Company traffic)."""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from tests import _acl3554_home_site as site
from tests.test_acl3554_home_browser import market  # noqa: F401
from tests.test_acl3629_account_tabs_browser import inside
from tests.test_acl3631_manage_in_feed_browser import ACC, Stand, bar, own  # noqa: F401
from tests.test_builder_duplicate_buttons import browser  # noqa: F401
from tests.test_web_home import EMAIL
from src.web.app import templates

# Every visible text of the node against what is painted under it (translucent layers are blended), WCAG ratio.
LOW = r"""root => {
  const ink = document.createElement('canvas').getContext('2d', {willReadFrequently: true});
  const rgba = c => { ink.clearRect(0, 0, 1, 1); ink.fillStyle = c; ink.fillRect(0, 0, 1, 1); const d = ink.getImageData(0, 0, 1, 1).data; return [d[0], d[1], d[2], d[3] / 255]; };
  const over = (top, under) => under.map((v, i) => top[i] * top[3] + v * (1 - top[3]));
  const lum = c => c.reduce((s, v, i) => { v /= 255; return s + [0.2126, 0.7152, 0.0722][i] * (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4); }, 0);
  const bad = [], seen = [];
  [root, ...root.querySelectorAll('*')].forEach(e => {
    const text = [...e.childNodes].filter(n => n.nodeType === 3).map(n => n.textContent).join('').trim();
    if (!text || !e.checkVisibility({opacityProperty: true, visibilityProperty: true}) || e.closest('[disabled], [aria-hidden="true"]')) return;
    const chain = [];
    for (let n = e; n; n = n.parentElement) chain.unshift(rgba(getComputedStyle(n).backgroundColor));
    const back = chain.reduce((under, top) => over(top, under), [255, 255, 255]);
    const a = lum(over(rgba(getComputedStyle(e).color), back)), b = lum(back);
    const ratio = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
    seen.push(text);
    if (ratio < 4.5) bad.push(e.className + ' | ' + text + ' | ' + ratio.toFixed(2));
  });
  return {bad, seen};
}"""

HOLDS = {
    "server": {"known": True, "held": False},
    "held": {"known": True, "held": True, "mine": True, "by": "Demo Buyer", "until": "18:00"},
    "coordinated": {"known": True, "coordinated": True, "handoff": "server", "note": "on the server", "buttons": []},
}


@pytest.fixture
def window_of(browser, monkeypatch, tmp_path):  # noqa: F811
    contexts = []

    def make(theme, hold):
        monkeypatch.setitem(templates.env.globals, "web_storage_ns", lambda: "demo")   # the label is on the website only
        view = site.amap(monkeypatch, tmp_path, site.MY_ACCOUNTS)
        served = Stand(site.render(monkeypatch, tmp_path, view, "", EMAIL), site.answer())
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        contexts.append(context)
        page = context.new_page()
        page.route("**/*", served.route)
        page.route("**/api/buyer-holds?*", lambda r: r.fulfill(json={"accounts": {ACC: HOLDS[hold]}}))
        # the account's own row stands in the window only when its list was not read
        page.route("**/account-refresh/state*", lambda r: r.fulfill(json={"ok": True, "queued": [], "rows": {}, "accounts": {}, "needs_api": False,
            "holds": {ACC: {"kind": "checkpoint", "at": 1_800_000_000.0, "reason": "Meta asks to confirm this account.", "next": "Then press Retry."}}}))
        page.goto("https://acl.test/")
        expect(page.locator("#ct-body .ct-tiles")).to_have_count(1)
        page.evaluate("t => document.documentElement.setAttribute('data-theme', t)", theme)
        bar(own(page)).get_by_role("button", name="Rules and history").click()
        tools = page.locator("dialog.ct-fm-window")
        expect(tools.locator(".hc-table")).to_contain_text("Demo Alpha")
        expect(tools.locator(".ct-fm-history li")).to_have_count(1)
        expect(tools.locator(".acl-bh-chip")).to_be_visible()
        return page, tools
    yield make
    for context in contexts:
        context.close()


@pytest.mark.parametrize("hold", list(HOLDS))
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_label_and_the_rest_of_the_window_are_readable(window_of, theme, hold):
    page, tools = window_of(theme, hold)
    if os.environ.get("ACL_SHOTS"):
        tools.screenshot(path=str(Path(os.environ["ACL_SHOTS"]) / f"window-{hold}-{theme}.png"))
    checked = tools.evaluate(LOW)
    assert tools.locator(".acl-bh-chip").inner_text() in checked["seen"]
    assert checked["bad"] == []

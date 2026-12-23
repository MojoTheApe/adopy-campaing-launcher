"""A click on the text or the icon of a menu button must load the section, not only open it."""
import sys
from pathlib import Path
from urllib.parse import urlparse

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_acl1819_preflight_browser import _page_html
from test_builder_duplicate_buttons import browser  # noqa: F401

STATIC = Path(__file__).resolve().parents[1] / "src" / "web" / "static"
SECTIONS = {
    "targets": "/api/targeting-profiles",
    "ad-texts": "/api/ad-texts",
    "forms": "/api/form-templates",
    "accounts": "/api/accounts",
}


@pytest.mark.parametrize("part", ["span", "svg"])
@pytest.mark.parametrize("view", SECTIONS)
def test_click_inside_the_menu_button_loads_the_section(browser, view, part):  # noqa: F811
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    html, asked = _page_html("api"), []

    def answer(route):
        path = urlparse(route.request.url).path
        if route.request.resource_type == "document":
            return route.fulfill(content_type="text/html", body=html)
        if path.startswith("/static/") and (STATIC / Path(path).name).is_file():
            return route.fulfill(path=str(STATIC / Path(path).name))
        if route.request.resource_type == "script":
            return route.fulfill(content_type="application/javascript", body="")
        asked.append(path)
        return route.fulfill(json={"ok": True})

    page.route("**/*", answer)
    page.goto("https://acl.test/")
    page.wait_for_timeout(400)
    asked.clear()
    page.locator(f'.sidebar-link[data-view="{view}"] > {part}').first.click()
    page.wait_for_timeout(400)
    page.close()
    assert any(p.startswith(SECTIONS[view]) for p in asked), asked

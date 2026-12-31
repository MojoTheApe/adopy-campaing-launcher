"""Real Home templates: responsive disclosures preserve their native interaction."""
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from src.web import account_links as links
from tests import _home_overview_site as site
from tests._retry_once import launch_chromium

TEMPLATES = Path(__file__).resolve().parents[1] / "src" / "web" / "templates"
REPORT = (TEMPLATES / "report.html").read_text(encoding="utf-8")
#: the page's own rules: everything up to the first </style>, without the Jinja lines
CSS = "\n".join(line for line in REPORT[REPORT.index("<style>") + 7: REPORT.index("</style>")].splitlines()
                if "{%" not in line and "{{" not in line)
TOKENS = (TEMPLATES / "adopy-tokens.css").read_text(encoding="utf-8")


@pytest.fixture
def amap(monkeypatch, tmp_path):
    from src.web import app as web

    monkeypatch.setattr(links, "get_local_config_dir", lambda: str(tmp_path))
    monkeypatch.setattr(links, "get_ad_account_map_path", lambda: str(tmp_path / "nope.csv"))
    monkeypatch.setattr(web, "get_ad_account_map_path", lambda: str(tmp_path / "nope.csv"))
    return site.build_amap(web, links, monkeypatch, {"Peru": [("Demo_AM01", 40, "", "", 0)]})


@pytest.fixture
def open_page(amap):
    """The account map of Home with the page's styles; the cards open natively, without scripts."""
    from src.web.app import templates

    with sync_playwright() as pw:
        browser = launch_chromium(pw)

        def make(width):
            body = templates.env.get_template("_account_map.html").render(amap=amap, compare=None, mlx={})
            html = ("<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
                    f"<style>{TOKENS}</style><style>{CSS}</style></head>"
                    f"<body style='margin:16px;font-family:system-ui,sans-serif'><div id='amap-slot'>{body}</div></body></html>")
            page = browser.new_context(viewport={"width": width, "height": 900}).new_page()
            page.route("**/*", lambda route: route.fulfill(content_type="text/html", body=html))
            page.goto("http://acl.test/")
            return page

        yield make
        browser.close()


def test_home_cards_pack_expand_and_stack(open_page, amap):
    amap["cm_section"] = [{"country": "Peru", "spend": 10, "leads": 2, "deposits": 1,
                           "cpl": 5, "cpa": 10, "cr": 50, "rows": []}]
    pg = open_page(width=1280)
    # The authenticated role APIs own visibility; expose their real rendered sections as an admin response does.
    pg.evaluate("document.querySelectorAll('#la-root,#mb-root').forEach(e => e.hidden=false)")
    cards = pg.locator(".amap-account-cards > details:visible")
    assert cards.count() == 4
    boxes = [cards.nth(i).bounding_box() for i in range(4)]
    assert abs(boxes[0]["y"] - boxes[1]["y"]) < 2
    assert abs(boxes[2]["y"] - boxes[3]["y"]) < 2
    assert boxes[1]["x"] > boxes[0]["x"]
    for i in range(4):
        summary = cards.nth(i).locator(":scope > summary")
        summary.press("Enter")
        assert cards.nth(i).get_attribute("open") is not None
        assert cards.nth(i).bounding_box()["width"] > boxes[i]["width"] * 1.8
        summary.click()
        assert cards.nth(i).get_attribute("open") is None
    pg.set_viewport_size({"width": 390, "height": 900})
    # ACL-3526: the call above returns before the page is laid out at the new width, and four separate
    # bounding_box() calls could then mix the old layout with the new one. Wait for the width and a drawn frame,
    # then measure all four at once.
    pg.wait_for_function("innerWidth === 390")
    pg.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
    tops = cards.evaluate_all("cards => cards.map(card => card.getBoundingClientRect().top)")
    assert len(tops) == 4 and all(tops[i + 1] > tops[i] for i in range(3)), tops
    assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")
    pg.evaluate("document.querySelectorAll('#la-root,#mb-root').forEach(e => e.hidden=true)")
    assert cards.count() == 2
    assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")

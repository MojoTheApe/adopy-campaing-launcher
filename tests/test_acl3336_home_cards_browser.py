"""Real Home templates: responsive disclosures preserve their native interaction."""
from tests.test_home_overview_browser import amap, open_page  # noqa: F401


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

"""Whole dashboard, isolated requests and synthetic account metadata."""
from tests.test_acl3152_connect_keeps_country_browser import (  # noqa: F401
    Page, _local_dir, _no_network, browser, render, web,
)
from tests.test_web_drill import _MOCK_REPORT, _render_html


def test_first_connection_and_reuse(browser, monkeypatch):
    monkeypatch.setitem(web.templates.env.globals, "shared_builder_enabled", lambda: True)
    monkeypatch.setitem(web.templates.env.globals, "web_storage_ns", lambda: "test")
    tab = Page(browser, _render_html({**_MOCK_REPORT, "countries": []}))
    page = tab.page
    page.set_default_timeout(4000)
    page.set_viewport_size({"width": 360, "height": 630})
    calls = []
    account = "Synthetic968"
    assigned = {"name": account, "ref": "current"}

    def hub(route):
        req = route.request
        if req.method == "GET":
            return route.fulfill(json={"accounts": [assigned] if calls else []})
        data = req.post_data_json
        calls.append(data)
        if req.url.endswith("/accounts"):
            return route.fulfill(json={"ok": True})
        if data["action"] == "confirm":
            tab.html = render((account,))
            return route.fulfill(json={"ok": True})
        if len(calls) > 2:
            return route.fulfill(json={"existing": assigned})
        return route.fulfill(json={"ref": "a"*64, "country": "CL", "account_name": account,
                                   "meta_suffix": "6801", "target": "buyer@example.test"})

    page.route("**/api/builder/*", hub)
    tab.goto()
    trigger = page.locator("#cbd-panel [data-builder-connect]")
    page.wait_for_function("""() => document.querySelector("#cbd-panel [data-builder-connect]")
                           .getBoundingClientRect().right <= innerWidth""")
    box = trigger.bounding_box()
    assert box and 0 <= box["x"] < box["x"] + box["width"] <= 360
    trigger.click()
    dialog = page.locator("#builder-account-dialog")
    dialog.get_by_label("Builder country").select_option("Chile")
    dialog.get_by_label("Find account").fill("968")
    dialog.locator("[data-add]").click()
    dialog.get_by_text("Meta ID ending 6801", exact=False).wait_for()
    assert len(calls) == 1
    with page.expect_navigation():
        dialog.get_by_text("Confirm and use").click()
    assert calls[-1] == {"country":"Chile", "query":"968", "ref":"a"*64, "action":"confirm"}
    tab.open_drawer()
    assert tab.foot()["account"] == account
    page.evaluate("cbDrawer.close()")
    page.goto("http://acl.test/#accounts")
    page.locator("#web-onboarding [data-builder-connect]").click()
    dialog.get_by_label("Builder country").select_option("Chile")
    dialog.get_by_label("Find account").fill(account)
    dialog.locator("[data-add]").click()
    with page.expect_navigation():
        dialog.locator("[data-use]").click()
    assert calls[-1] == {"country":"Chile", "ref":"current"}
    tab.ctx.close()

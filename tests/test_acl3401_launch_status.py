"""Device reports are fixture events, never simulated provider opens on a live machine."""
from playwright.sync_api import expect

from tests.test_acl1819_preflight_browser import browser  # noqa: F401


def test_coordinated_legacy_slot_cannot_offer_overlapping_manual_start(monkeypatch, browser):
    from src.web import buyer_hold_api, web_child
    from tests.test_acl3173_api_ui import render, BUYER

    monkeypatch.setenv(web_child.USER_ENV, BUYER)
    monkeypatch.setenv("ACL_PROFILE_COORDINATION", "1")
    state = buyer_hold_api.account_state("Fixture")
    assert state == {"known": False, "coordinated": True, "account": "Fixture"}
    script = render(monkeypatch, BUYER)
    context = browser.new_context()
    try:
        page = context.new_page()

        def route(req):
            if req.request.resource_type == "document":
                req.fulfill(content_type="text/html", body="<html><head>" + script + "</head><body></body></html>")
            else:
                req.fulfill(json={"accounts": {"Fixture": state}})
        page.route("**/*", route)
        page.goto("https://acl.test/")
        page.evaluate("document.body.append(window.aclBuyerHold.slot('Fixture', ''))")
        expect(page.locator(".acl-bh-slot")).to_contain_text("The server coordinates this profile")
        expect(page.locator("[data-bh-act]")).to_have_count(0)
    finally:
        context.close()

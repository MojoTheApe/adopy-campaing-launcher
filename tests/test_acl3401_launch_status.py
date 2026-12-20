"""Device reports are fixture events, never simulated provider opens on a live machine."""
from playwright.sync_api import expect

from tests.test_acl3370_operational_feed_browser import browser, opened, payload  # noqa: F401


def scenario():
    data = payload("buyer")
    row = data["groups"][0]["people"][0]["accounts"][0]
    row.update(handoff="server", transfer={"epoch": 1}, managed_launch="available")
    row["actions"]["take"] = True
    return data, row


def test_managed_confirmation_and_return_need_current_receipts(browser):
    data, row = scenario()
    context, page, _, calls, errors = opened(browser, 390, data)
    try:
        def transfer(route):
            body = route.request.post_data_json
            calls.append(body)
            if body["action"] == "take":
                row.update(handoff="local", status="held_locally", managed_launch="pending",
                           transfer={"epoch": 3}, actions={"open_profile": False, "send_back": True})
            elif body["action"] == "send_back":
                row.update(handoff="returning", status="verifying", managed_launch="closing",
                           transfer={"epoch": 4}, actions={"open_profile": False})
            else:
                row.update(handoff="server", status="ready", managed_launch="available",
                           transfer={"epoch": 5}, actions={"open_profile": True, "take": True})
            route.fulfill(json={"ok": True, "message": "Misleading old success message"})

        page.route("**/api/operational-handoff", transfer)
        note = page.locator(".opf-handoff")
        refresh = page.locator("#opf-refresh")
        launch = page.get_by_role("button", name="Open on my PC", exact=True)
        expect(note).to_contain_text("Automatic launch available")
        launch.click()
        expect(note).to_contain_text("Waiting for launch confirmation")
        assert calls[0]["managed"] is True and calls[0]["epoch"] == 1
        assert "Misleading" not in page.locator("#opf-status").inner_text()
        for mode, expected in [("opened", "Launch confirmed by your enrolled PC"),
                               ("offline", "Launch unconfirmed"), ("failed", "Local launch failed"),
                               ("attention", "Local status uncertain"), ("closed", "Device reported closure")]:
            row["managed_launch"] = mode
            refresh.click()
            expect(note).to_contain_text(expected)
            expect(launch).to_have_count(0)
            expect(page.locator('[data-opf-action="open_profile"]')).to_be_disabled()
            assert "manual use" not in note.inner_text()
        page.locator('[data-opf-action="send_back"]').click()
        expect(note).to_contain_text("Waiting for trusted device closure")
        assert "managed" not in calls[1] and calls[1]["epoch"] == 3
        row["managed_launch"] = "closed"
        refresh.click()
        expect(page.locator('[data-opf-action="open_profile"]')).to_be_disabled()
        assert len(calls) == 2
        row.update(handoff="receipt", transfer={"epoch": 5}, actions={"open_profile": False, "verify": True})
        refresh.click()
        page.locator('[data-opf-action="verify"]').click()
        expect(launch).to_be_enabled()
        expect(page.locator("#opf-status")).to_contain_text("Verified return to server")
        assert [c["action"] for c in calls] == ["take", "send_back", "verify"]
        assert not errors
    finally:
        context.close()


def test_manual_fallback_and_lost_reply_never_trigger_another_launch(browser):
    data, row = scenario()
    row["managed_launch"] = "offline"
    context, page, _, calls, errors = opened(browser, 1280, data)
    try:
        def lost(route):
            calls.append(route.request.post_data_json)
            row.pop("managed_launch")
            row.update(handoff="local", transfer={"epoch": 3}, status="held_locally",
                       actions={"open_profile": False, "send_back": True})
            route.abort()

        page.route("**/api/operational-handoff", lost)
        expect(page.locator(".opf-handoff")).to_contain_text("Manual reservation only")
        page.get_by_role("button", name="Open on my PC (manual)", exact=True).click()
        expect(page.locator(".opf-handoff")).to_contain_text("No automatic launch")
        expect(page.locator("#opf-status")).to_contain_text("Transfer unconfirmed")
        assert len(calls) == 1 and "managed" not in calls[0]
        assert not errors
    finally:
        context.close()


def test_unavailable_state_and_inconsistent_grant_never_confirm_open(browser):
    data, row = scenario()
    row["managed_launch"] = "opened"
    context, page, _, calls, errors = opened(browser, 390, data)
    try:
        expect(page.locator(".opf-handoff")).to_contain_text("Local status uncertain")
        expect(page.locator('[data-opf-action="take"]')).to_be_disabled()
        data["sync"] = {"state_available": False}
        row.update(handoff="local", actions={"send_back": True})
        page.locator("#opf-refresh").click()
        expect(page.locator(".opf-handoff")).to_contain_text("Device status unavailable")
        expect(page.locator('[data-opf-action="send_back"]')).to_be_disabled()
        assert not errors and not calls
    finally:
        context.close()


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
        expect(page.locator(".acl-bh-slot")).to_contain_text("Account Feed")
        expect(page.locator("[data-bh-act]")).to_have_count(0)
    finally:
        context.close()

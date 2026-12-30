"""ACL-3600: a buyer on the Web renews from the banner and reads the result next to the button. Offline."""
import time
from pathlib import Path
from urllib.parse import urlparse

import pytest
from playwright.sync_api import expect

from tests.test_acl3526_home_ui_browser import page_of  # noqa: F401
from tests.test_builder_duplicate_buttons import browser  # noqa: F401


def _serve(page, state, answer):
    """Fake /multilogin-* answers of the server; everything else stays with the page fixture."""
    def route(r):
        path = urlparse(r.request.url).path
        if path == "/multilogin-token-expiry":
            slot = {"instance": "A", "state": state[0], "expires_epoch": time.time() + state[1]}
            return r.fulfill(json={"ok": True, "warn_seconds": 3600, "slots": [slot]})
        if path == "/multilogin-token-status":
            alive = state[0] == "ok" and not state[2]
            if state[2]:
                state[0] = "refused"
            return r.fulfill(json={"ok": True, "has_token": True, "alive": alive,
                                   **({} if alive else {"reason": "expired"})})
        if path == "/multilogin-signin":
            page.posts.append(r.request.post_data_json)
            if answer["ok"]:
                state[:] = ["ok", 2592000, False]
            return r.fulfill(json=answer)
        if path == "/multilogin-slots-repair":
            return r.fulfill(status=403, json={"ok": False})
        return r.fallback()
    page.route("**/multilogin-*", route)
    page.reload()


@pytest.mark.parametrize("role", ["buyer", "team_lead"])
@pytest.mark.parametrize("answer, said", [
    ({"ok": True, "token_saved": True, "workspace": "Team", "workspaces": []}, "Connected"),
    ({"ok": False, "error": "This login leads to a different Multilogin workspace. Nothing was changed."},
     "different Multilogin workspace"),
])
def test_the_banner_offers_sign_in_and_tells_the_result(page_of, role, answer, said):  # noqa: F811
    page = page_of(role)
    _serve(page, ["expired", -60, False], answer)
    banner = page.locator("#mlx-expiry-banner")
    expect(banner).to_contain_text("until you sign in again")
    banner.get_by_role("button", name="Sign in again").click()
    form = page.locator("#view-accounts .amap-ml-signin")
    expect(form).to_be_visible()
    assert form.locator(".amap-ml-token").count() == 0
    assert page.locator(".amap-ml-logout").count() == 0
    assert form.get_by_role("button").all_inner_texts() == ["Connect"]
    form.locator(".amap-ml-email").fill("invented@example.test")
    form.locator(".amap-ml-pass").fill("invented-password")
    form.get_by_role("button", name="Connect").click()
    expect(banner.locator("#mlx-expiry-result")).to_contain_text(said)
    expect(banner).to_be_visible()
    assert page.locator(".amap-ml-ws").count() == 0 and not page.errors, page.errors


def test_a_refused_sign_in_brings_the_banner_after_a_refresh(page_of):  # noqa: F811
    page = page_of("buyer")
    _serve(page, ["ok", 2592000, True], {"ok": True, "token_saved": True})
    banner = page.locator("#mlx-expiry-banner")
    expect(banner).to_contain_text("no longer accepts")
    expect(banner.get_by_role("button", name="Sign in again")).to_be_visible()
    assert not page.errors, page.errors

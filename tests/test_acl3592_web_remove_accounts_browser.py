"""ACL-3592: the Accounts page removes another person's account from the person's countries, and says why when refused."""
import os
from urllib.parse import urlparse

import pytest
from playwright.sync_api import expect, sync_playwright

from tests.acl_dialog_capture import capture_dialogs
from tests.test_builder_per_account import _render

WHY = "This account is outside your current operational scope."
ROWS = [("Own", True, True), ("Mate", True, False), ("Mate unfinished", False, False)]


@pytest.fixture(scope="module")
def html(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("ACL_CONFIG_DIR", str(tmp_path_factory.mktemp("cfg")))
        yield _render({"Demo": []})


@pytest.fixture
def opened(html):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("ACL_BROWSER_EXECUTABLE") or None)
        page = browser.new_page()
        page.posts, page.errors, page.refuse = [], [], False
        page.on("pageerror", lambda error: page.errors.append(str(error)))
        capture_dialogs(page, [])

        def route(r):
            path = urlparse(r.request.url).path
            if r.request.resource_type == "document":
                return r.fulfill(content_type="text/html", body=html)
            if path == "/api/accounts-overview":
                return r.fulfill(json={"ok": True, "open_profiles": [], "suggestions": [], "accounts": [
                    {"label": label, "connected": connected, "assigned": assigned, "local_only": False, "missing": [],
                     "country": "", "ad_account_id": "1", "profile_id": "", "hidden": False}
                    for label, connected, assigned in ROWS]})
            if path in ("/api/accounts-hidden", "/account-map-remove"):
                page.posts.append((path, r.request.post_data_json))
                if page.refuse:
                    return r.fulfill(status=403, json={"detail": WHY})
                return r.fulfill(json={"ok": True})
            return r.fulfill(json={"ok": True, "files": [], "texts": [], "profiles": [], "waiting": False, "plan": []})

        page.route("**/*", route)
        page.goto("http://acl.test/")
        page.evaluate("window.ACL_WEB = true; location.hash = '#accounts'")
        expect(page.locator("#ac-list tbody tr")).to_have_count(3)
        yield page
        assert not page.errors, page.errors
        browser.close()


def drop(page, label):
    return page.locator(f'tr[data-label="{label}"] .ac-drop')


@pytest.mark.parametrize("label", ["Mate", "Mate unfinished"])
def test_one_account_of_another_person_also_leaves_the_countries(opened, label):
    drop(opened, label).click()
    expect(opened.locator("#ac-msg")).to_contain_text("Removed from ACL")
    assert opened.posts == [("/account-map-remove", {"account_name": label, "also_unlink": True})]


def test_an_assigned_account_is_removed_as_before(opened):
    drop(opened, "Own").click()
    expect(opened.locator("#ac-msg")).to_contain_text("Removed from ACL")
    assert opened.posts == [("/account-map-remove", {"account_name": "Own"})]


def test_bulk_removal(opened):
    opened.locator("#ac-check-all").check()
    opened.locator("#ac-bulk-drop").click()
    expect(opened.locator("#ac-msg")).to_contain_text("removed: 3")
    assert sorted(opened.posts, key=str) == sorted([
        ("/account-map-remove", {"account_names": ["Mate", "Mate unfinished"], "also_unlink": True}),
        ("/account-map-remove", {"account_names": ["Own"]})], key=str)


def test_a_refusal_is_shown_next_to_the_button(opened):
    opened.refuse = True
    drop(opened, "Mate").click()
    expect(drop(opened, "Mate").locator("xpath=following-sibling::*[contains(@class,'acl-inline-err')]")).to_have_text(WHY)


def test_a_refused_bulk_removal_says_why_next_to_the_button(opened):
    opened.refuse = True
    opened.locator("#ac-check-all").check()
    opened.locator("#ac-bulk-drop").click()
    expect(opened.locator("#ac-bulk-drop + .acl-inline-err")).to_have_text(WHY)


def test_a_refused_removal_on_home_says_why_next_to_the_button(opened):
    opened.refuse = True
    opened.evaluate("""() => { const b = document.createElement('button'); b.id = 'home-x'; b.textContent = 'x';
        document.body.prepend(b); amapRemoveFromAcl('Mate', b); }""")
    expect(opened.locator("#home-x + .acl-inline-err")).to_have_text(WHY)

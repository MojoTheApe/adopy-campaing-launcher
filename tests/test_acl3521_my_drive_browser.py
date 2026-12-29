"""ACL-3521: Connect Google Drive in the creative picker."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_builder_duplicate_buttons import _open_first, _slot, browser  # noqa: E402,F401
from test_builder_per_account import _render  # noqa: E402
from test_acl1774_builder_browser import _backend  # noqa: E402

FILE = {"filename": "one.png", "rel_path": "Brazil/one.png", "folder": "Brazil", "type": "Image", "size_bytes": 1000,
        "selection": "gdrive:f1.0123456789abcdef/one.png"}


@pytest.fixture
def opened(browser):
    ctx = browser.new_context()
    page = ctx.new_page()
    errors, calls = [], []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    state = {"files": [], "my_drive": "connect"}
    html = _render({"Demo": [], "Other": []})

    def route(r):
        url = r.request.url
        if url.startswith("https://accounts.google.com/"):
            r.fulfill(content_type="text/html", body="Google")
        elif r.request.resource_type == "document":
            r.fulfill(content_type="text/html", body=html)
        elif "/api/creatives" in url:
            r.fulfill(json=state)
        elif "/api/my-drive/" in url:
            calls.append(url.rsplit("/", 1)[1])
            r.fulfill(json={"ok": True, "url": "https://accounts.google.com/o/oauth2/v2/auth?state=x"})
        else:
            r.fulfill(json={"files": [], "texts": [], "rows": [], "profiles": [], "waiting": False})

    ctx.route("**/*", route)
    page.goto("http://acl.test/")
    page.evaluate("cbDrawer.open()")
    _open_first(page, "ad")
    _backend(page, "api")
    page.evaluate("cbRefreshCreatives(0)")
    yield page, state, calls
    assert not errors, errors
    ctx.close()


def picker(page, text=""):
    row = _slot(page).locator(".cb-ad-row").first
    search = row.locator(".cb-creative-search")
    search.fill(text)
    search.evaluate("e => cbCreativeSearch(e)")
    return row


def test_connect_then_pick_then_disconnect(opened):
    page, state, calls = opened
    row = picker(page)
    assert row.locator(".cb-sel-dropdown .cb-my-drive").count() == 0        # beside the field, not inside its list
    button = row.locator(".cb-my-drive:visible")
    assert button.count() == 1 and button.inner_text() == "Connect Google Drive"
    with page.context.expect_page() as popup:
        button.click()
    popup.value.wait_for_url("https://accounts.google.com/**")
    assert popup.value.evaluate("window.opener") is None
    popup.value.close()

    state.update(files=[FILE], my_drive="on")
    page.evaluate("cbRefreshCreatives(0)")
    row = picker(page, "one")
    row.locator(f".cb-sel-opt[data-val='{FILE['selection']}']").first.dispatch_event("mousedown")
    hidden = row.locator("input[type='hidden'][name$='_creative_file']")
    assert hidden.input_value() == FILE["selection"]
    assert row.locator(".cb-creative-search").input_value() == "Brazil/one.png"

    assert page.evaluate("v => cbSameCreativeFile(v, v)", FILE["selection"]) is True

    state.update(files=[], shared_loading=True)       # Drive is slow: the picked file is not "missing"
    page.evaluate("cbRefreshCreatives(0)")
    assert row.locator(".cb-file-missing-note").count() == 0

    row = picker(page, "one")
    assert "Google Drive connected" in row.locator(".my-drive-line:visible").inner_text()
    row.locator(".cb-my-drive:visible").click()
    page.locator(".acl-dlg-primary").click()
    page.wait_for_function("window.CB_CREATIVES_REFRESH_COUNT > 0")
    page.wait_for_timeout(200)
    assert calls == ["connect", "disconnect"]


def test_no_button_where_it_is_not_set_up(opened):
    page, state, _calls = opened
    state.pop("my_drive")
    state["files"] = [FILE]
    page.evaluate("cbRefreshCreatives(0)")
    assert picker(page).locator(".my-drive-line:visible").count() == 0

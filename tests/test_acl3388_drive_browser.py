"""ACL-3388 browser selection preserves the exact shared media identity."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_builder_duplicate_buttons import _open_first, _slot, browser  # noqa: E402,F401
from test_builder_per_account import _render  # noqa: E402
from test_acl1774_builder_browser import _backend  # noqa: E402


def media(folder, marker):
    name = "campaign_123_post.png"
    return {"filename": name, "rel_path": f"{folder}/{name}", "folder": folder,
            "selection": f"drive:{marker * 64}/{name}", "type": "Image", "size_bytes": 1000}


@pytest.fixture
def drive_page(browser):
    ctx = browser.new_context()
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    files = [media("A", "a"), media("B", "b")]
    state = {"files": files, "source": "drive"}
    html = _render({"Demo": [], "Other": []})

    def route(request):
        if request.request.resource_type == "document":
            request.fulfill(content_type="text/html", body=html)
        elif "/api/creatives" in request.request.url:
            request.fulfill(json=state, status=503 if state.get("error") else 200)
        else:
            request.fulfill(json={"files": [], "texts": [], "rows": [], "profiles": [], "waiting": False})

    page.route("**/*", route)
    page.goto("http://acl.test/")
    page.evaluate("cbDrawer.open()")
    _open_first(page, "ad")
    _backend(page, "api")
    page.evaluate("cbRefreshCreatives(0)")
    yield page, state, files
    assert not errors, errors
    ctx.close()


def test_drive_selection_is_exact_and_replacement_requires_reselection(drive_page):
    page, state, files = drive_page
    row = _slot(page).locator(".cb-ad-row").first
    search = row.locator(".cb-creative-search")
    hidden = row.locator("input[type='hidden'][name$='_creative_file']")
    search.fill("campaign_123")
    matches = row.locator(".cb-creative-sel-wrap .cb-sel-opt[data-val]")
    assert matches.count() == 2
    matches.locator(f"xpath=self::*[@data-val='{files[1]['selection']}']").dispatch_event("mousedown")
    assert hidden.input_value() == files[1]["selection"]
    assert search.input_value() == files[1]["rel_path"]
    assert row.evaluate("(r) => { const e = r.querySelector('input[name$=_creative_file]'); return new FormData(r.closest('form')).get(e.name) }") == files[1]["selection"]

    replacement = media("B", "c")
    state["files"] = [files[0], replacement]
    page.evaluate("cbRefreshCreatives(0)")
    assert hidden.input_value() == files[1]["selection"]
    assert row.locator(".cb-file-missing-note").is_visible()

    search.fill("B/campaign_123")
    row.locator(f".cb-sel-opt[data-val='{replacement['selection']}']").dispatch_event("mousedown")
    assert hidden.input_value() == replacement["selection"]
    assert search.input_value() == replacement["rel_path"]
    state.update(files=[], error="unavailable")
    page.evaluate("cbRefreshCreatives(0)")
    assert row.locator(".cb-file-missing-note").is_visible()
    assert hidden.input_value() == replacement["selection"]

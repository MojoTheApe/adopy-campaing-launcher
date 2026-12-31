"""Web Home is the Desktop Home: same blocks for every role, rendered offline in a real Chromium."""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from src.web import operational_auth as auth
from src.web.app import templates
from tests.test_acl1819_preflight_browser import browser  # noqa: F401
from tests.profile_lease_fakes import fake_profile

ROOT = Path(__file__).resolve().parents[1]
EMAIL = "buyer@example.test"


HOME_BLOCKS = ('id="amap-slot"', 'id="aov"', 'id="amap-new-country"', 'onclick="amapAddCountry()"',
               'class="amap-country amap-available"', 'id="la-root"', 'id="ual-root"', 'id="mb-root"', 'id="ct-root"',
               '/static/work_identity.js')


def _hub_scope(monkeypatch, tmp_path):
    """Web shows only what the Hub scope names: the one test account, as this person's own."""
    from config import paths

    profile = fake_profile("own")
    account = {"account_name": "Own account", "user_email": EMAIL, "canonical_id": "101",
               "ad_account_id": "act_101", "profile_id": profile, "folder_id": "folder-test",
               "multilogin_instance": "A", "assignment_ref": "1" * 64, "ready": True}
    amap = tmp_path / "synthetic.csv"
    amap.write_text("account_name,ad_account_id,profile_id,folder_id,multilogin_instance\n"
                    f"Own account,act_101,{profile},folder-test,A\n", encoding="utf-8")
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(paths, "get_ad_account_map_path", lambda: str(amap))
    monkeypatch.setattr(auth.user_accounts, "load_key", lambda: f"{EMAIL}.9999999999." + "a" * 64)
    monkeypatch.setattr(auth.my_buyers, "_transport", lambda: None)

    def call(_http, method, path, key, body=None):
        assert method == "GET" and path == "/v1/operational-scope"
        return 200, {"actor": {"email": EMAIL, "role": "buyer"}, "accounts": [dict(account)], "users": []}

    monkeypatch.setattr(auth.my_buyers, "_call", call)


def _web_report(monkeypatch, tmp_path, **period):
    """The full report with one linked account, so that every Home block has something to render."""
    from src.web import account_links as links, app as web
    from tests._home_overview_site import build_amap
    from test_web_drill import _MOCK_REPORT, _render_html

    monkeypatch.setattr(links, "get_local_config_dir", lambda: str(tmp_path))
    monkeypatch.setattr(links, "get_ad_account_map_path", lambda: str(tmp_path / "synthetic.csv"))
    monkeypatch.setattr(web, "get_ad_account_map_path", lambda: str(tmp_path / "synthetic.csv"))
    if os.environ.get("ACL_WEB_USER"):
        _hub_scope(monkeypatch, tmp_path)
    amap = build_amap(web, links, monkeypatch, {"Mexico":[("Own account",15,"","",0)]})
    amap.update(period,dates=["2026-12-01"] if period else amap.get("dates", []))
    monkeypatch.setitem(templates.env.globals, "account_map", amap)
    monkeypatch.setitem(templates.env.globals, "user_assign_enabled", lambda: False)
    return _render_html(_MOCK_REPORT, fb_backend="api")


def test_web_home_is_the_desktop_home(monkeypatch, tmp_path):
    monkeypatch.delenv("ACL_WEB_USER", raising=False)
    desktop = _web_report(monkeypatch, tmp_path)
    assert 'class="gstrip"' in desktop and 'class="sidebar-link" data-view="rules"' in desktop
    monkeypatch.setenv("ACL_WEB_USER", EMAIL)
    web = _web_report(monkeypatch, tmp_path)
    for block in HOME_BLOCKS:
        assert block in desktop and block in web, block
    for gone in ('operational-feed', 'operational_feed.js', 'id="opf-', 'Team accounts', 'Buyer analytics feed',
                 'id="web-onboarding"', '/static/web_onboarding.js', 'id="opf-add"',
                 'class="sidebar-link" data-view="rules"'):
        assert gone not in web, gone
    # The Web goals strip is the Hub-shared one; accounts are the ordinary view, not onboarding.
    assert 'id="shared-goals"' in web and 'class="gstrip"' not in web
    assert 'id="ac-list"' in web and 'id="mp-box"' in desktop and 'id="mp-box"' not in web
    assert 'id="cbd-root"' in web and 'id="view-home"' in web


@pytest.mark.parametrize("width", [1280, 390])
def test_web_home_renders_in_the_browser_and_search_filters_it(browser, monkeypatch, tmp_path, width):
    monkeypatch.setenv("ACL_WEB_USER", EMAIL)
    html = _web_report(monkeypatch, tmp_path)
    context = browser.new_context(viewport={"width": width, "height": 900})
    page = context.new_page(); errors = []; asked = []
    page.on("pageerror", lambda error: errors.append(str(error.stack)))

    def route(r):
        from urllib.parse import urlparse
        path = urlparse(r.request.url).path
        asked.append(path)
        if r.request.resource_type == "document":
            return r.fulfill(content_type="text/html", body=html)
        if path.startswith("/static/"):
            asset = ROOT / "src/web/static" / Path(path).name
            if asset.is_file():
                return r.fulfill(path=str(asset))
        if r.request.resource_type == "script":
            return r.fulfill(content_type="application/javascript", body="")
        return r.fulfill(json={"files": [], "profiles": [], "rows": [], "accounts": {}, "waiting": False, "running": []})

    try:
        page.route("**/*", route); page.goto("https://acl.test/")
        row = page.locator("#amap-slot #aov tr.aov-row")
        expect(row).to_have_count(1)
        expect(row).to_be_visible() if width > 700 else None
        search = page.locator("#amap-search-all")
        search.fill("own account")
        expect(page.locator("#amap-search-count")).to_contain_text("1 account in 1 country")
        search.fill("nothing like this")
        expect(page.locator("#amap-search-empty")).to_be_visible()
        assert not [path for path in asked if "operational" in path], asked
        assert not errors, errors
        folder = os.environ.get("ACL_WEB_HOME_SHOTS")
        if folder:
            search.fill("")
            Path(folder).mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(Path(folder) / f"web-home-{width}.png"), full_page=True)
    finally:
        context.close()


@pytest.mark.parametrize("web", [True, False], ids=["web", "desktop"])
def test_multilogin_search_waits_for_three_characters_in_web(browser, monkeypatch, tmp_path, web):
    if web:
        monkeypatch.setenv("ACL_WEB_USER", EMAIL)
    else:
        monkeypatch.delenv("ACL_WEB_USER", raising=False)
    html = _web_report(monkeypatch, tmp_path)
    context = browser.new_context(); page = context.new_page(); searched = []
    def route(r):
        url = r.request.url
        if r.request.resource_type == "document":
            return r.fulfill(content_type="text/html", body=html)
        if url.endswith("/multilogin-search"):
            searched.append(r.request.post_data_json["search_text"])
            return r.fulfill(json={"ok": True, "profiles": [], "folders": []})
        if r.request.resource_type == "script":
            return r.fulfill(content_type="application/javascript", body="")
        return r.fulfill(json={"files": [], "profiles": [], "rows": [], "accounts": {}, "waiting": False, "running": []})
    hint = "Type at least 3 characters of the account name."
    try:
        page.route("**/*", route); page.goto("https://acl.test/")
        page.evaluate("""() => { document.body.insertAdjacentHTML('afterbegin',
            '<div class="amap-add" id="t-add"><select class="amap-inst"><option value="A">A</option></select>'
            + '<input class="amap-find"><span class="amap-msg"></span><div class="amap-hits"></div></div>'
            + '<div id="ml-status-t"></div><div id="ml-profiles-t"></div>'); }""")
        def card(text):
            page.evaluate("text => { const i = document.querySelector('#t-add .amap-find'); i.value = text; amapFilter(i); }", text)
            page.wait_for_timeout(400)
            return page.locator("#t-add .amap-msg").inner_text()
        for text in ("", "d", "dq"):
            assert (card(text) == hint) == web
        if web:
            assert searched == []
        page.evaluate("mlListProfiles('t')")
        if web:
            expect(page.locator("#ml-status-t")).to_have_text(hint)
            page.locator("#ml-search-manual-t").fill("dq")
            page.locator("#ml-profiles-t button").click()
            expect(page.locator("#ml-status-t")).to_have_text(hint)
            assert searched == []
            assert card("dq5") != hint
            page.wait_for_timeout(100)
            assert searched == ["dq5"]
        else:
            page.wait_for_timeout(300)
            assert searched == ["d", "dq", ""]
        assert page.locator("#t-add .amap-msg.bad").count() == 0
    finally:
        context.close()


def test_shared_account_is_a_success_with_a_note_in_the_add_dialog(browser, monkeypatch, tmp_path):
    monkeypatch.setenv("ACL_WEB_USER", EMAIL)
    html = _web_report(monkeypatch, tmp_path)
    context = browser.new_context(); page = context.new_page(); errors = []
    page.on("pageerror", lambda error: errors.append(str(error.stack)))
    row = {"state": "add", "added": True, "hub": "sent", "shared_with": "Kai <Kilo>", "input": "Demo7",
           "account_name": "Demo7", "country": "Mexico"}

    def route(r):
        url = r.request.url
        if r.request.resource_type == "document":
            return r.fulfill(content_type="text/html", body=html)
        if url.endswith("/static/user_assign_local.js"):
            return r.fulfill(path=str(ROOT / "src/web/static/user_assign_local.js"))
        if r.request.resource_type == "script":
            return r.fulfill(content_type="application/javascript", body="")
        if url.endswith("/api/user-assign/local-add"):
            return r.fulfill(json={"ok": True, "added": ["Demo7"], "results": [row]})
        if "/account-map?" in url or url.endswith("/account-map"):
            return r.fulfill(status=503, body="")
        return r.fulfill(json={"ok": True, "files": [], "profiles": [], "rows": [], "accounts": {}, "waiting": False, "running": []})

    try:
        page.route("**/*", route); page.goto("https://acl.test/")
        page.locator("#ual-root > summary").click()
        page.locator("#ual-text").fill("Demo7")
        page.locator("#ual-add").click()
        line = page.locator("#ual-results .ua-add")
        expect(line).to_contain_text("Added to Mexico")
        expect(line).to_contain_text("Added. Kai <Kilo> works with it too.")
        expect(page.locator("#ual-msg")).to_have_class("amap-msg")
        assert page.evaluate("aclSharedNote({shared_with: 'Kai'})") == "Added. Kai works with it too."
        assert page.evaluate("aclSharedNote({ok: true})") == ""
        assert not errors, errors
    finally:
        context.close()

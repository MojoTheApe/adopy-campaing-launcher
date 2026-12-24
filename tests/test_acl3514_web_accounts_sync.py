"""ACL-3514: Home and the Web Builder show the same accounts. Synthetic accounts, no network."""
import asyncio
import json
import time
from pathlib import Path

import httpx
import pytest

from src.web import account_links as links, app as web, builder_access as shared, hidden_accounts, user_accounts
from src.web.app import _add_linked_accounts_to_builder, _drop_other_buyers_builder_rows
from tests.test_acl3369_operational_auth import client_call, scoped, ACCOUNT, EMAIL, ASSIGNMENT  # noqa: F401


@pytest.fixture(autouse=True)
def local(scoped, monkeypatch, tmp_path):
    amap = web.get_ad_account_map_path()
    monkeypatch.setattr(links, "get_local_config_dir", lambda: str(tmp_path))
    monkeypatch.setattr(links, "get_ad_account_map_path", lambda: amap)
    monkeypatch.setattr("config.paths.get_local_config_dir", lambda: str(tmp_path))
    monkeypatch.setattr(web, "_accounts_spending_today", lambda accounts: [])


def in_builder():
    report = {"countries": []}
    _add_linked_accounts_to_builder(report)
    _drop_other_buyers_builder_rows(report)
    return {c["country"]: list(c["open_recs"]) for c in report["countries"] if c["open_recs"]}


def on_home():
    return {v: links.accounts_for("country", v) for v in links.all_values("country") if links.accounts_for("country", v)}


def test_an_account_added_in_the_builder_stands_on_home():
    assert shared.select(ASSIGNMENT, "Chile")["ok"]
    assert on_home() == {"Chile": [ACCOUNT]}
    assert in_builder() == {"Chile": [ACCOUNT]}


def test_the_country_group_of_home_is_reused():
    links.add_value("country", "CL")
    shared.select(ASSIGNMENT, "Chile")
    assert on_home() == {"CL": [ACCOUNT]}


def test_an_account_removed_before_is_visible_again_after_a_new_choice():
    hidden_accounts.set_hidden(ACCOUNT, True)
    shared.select(ASSIGNMENT, "Chile")
    assert hidden_accounts._key(ACCOUNT) not in hidden_accounts.load()


@pytest.mark.parametrize("path, body", [
    ("/account-links", {"action": "unlink", "kind": "country", "value": "CL", "account": ACCOUNT}),
    ("/account-links", {"action": "close", "kind": "country", "value": "CL"}),
    ("/account-map-remove", {"account_names": [ACCOUNT], "also_unlink": True}),
])
def test_leaving_home_leaves_the_builder(path, body):
    links.add_value("country", "CL")
    shared.select(ASSIGNMENT, "Chile")
    answer = client_call("POST", path, json=body)
    assert answer.status_code == 200 and answer.json()["ok"], answer.text
    assert on_home() == {} and in_builder() == {} and shared._saved() == {}


def test_leaving_another_country_keeps_the_choice():
    shared.select(ASSIGNMENT, "Chile")
    links.link(ACCOUNT, "country", "Peru")
    assert client_call("POST", "/account-links", json={"action": "unlink", "kind": "country", "value": "Peru",
                                                       "account": ACCOUNT}).json()["ok"]
    assert in_builder() == {"Chile": [ACCOUNT]}


def test_earlier_choices_get_their_country_once(monkeypatch):
    monkeypatch.setattr(user_accounts, "sync", lambda: {"ok": True})
    shared._path().write_text(json.dumps({"actor": EMAIL, "accounts": {
        shared.auth.account_key(ACCOUNT): [ASSIGNMENT, "Chile"]}}), encoding="utf-8")
    shared.refresh()
    assert on_home() == {"Chile": [ACCOUNT]}
    links.unlink(ACCOUNT, "country", "Chile")
    shared.refresh()
    assert on_home() == {}


def test_a_choice_outside_the_scope_is_never_placed(scoped, monkeypatch):
    monkeypatch.setattr(user_accounts, "sync", lambda: {"ok": True})
    shared._path().write_text(json.dumps({"actor": EMAIL, "accounts": {"x": ["9" * 64, "Chile"]}}), encoding="utf-8")
    shared.refresh()
    with pytest.raises(shared.auth.Denied):
        shared.select("9" * 64, "Chile")
    assert on_home() == {}


@pytest.fixture
def page(monkeypatch):
    seen = []
    monkeypatch.setattr(web, "_page_ready", lambda *a: True)
    monkeypatch.setattr(web, "_period_changed", lambda inputs: False)
    monkeypatch.setattr(web, "_render_and_remember", lambda *a, **k: seen.append("page") or web.HTMLResponse("ok"))
    return seen


def test_accounts_come_before_the_page(page, monkeypatch):
    monkeypatch.setattr(shared, "refresh", lambda: page.append("accounts"))
    assert client_call("GET", "/").status_code == 200
    assert page == ["accounts", "page"]
    assert client_call("GET", "/?compare=prev").status_code == 200
    assert page == ["accounts", "page", "page"], "a comparison only reads"


@pytest.mark.parametrize("trouble", ["slow", "error"])
def test_hub_trouble_does_not_hold_the_page(page, monkeypatch, trouble):
    def refresh():
        if trouble == "error":
            raise shared.auth.Denied(503, "down")
        time.sleep(1.5)
    monkeypatch.setattr(web, "ACCOUNTS_WAIT_S", 0.1)
    monkeypatch.setattr(shared, "refresh", refresh)

    async def run():        # the clock stops at the answer: asyncio.run itself waits for the background thread
        started = time.monotonic()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app), base_url="http://127.0.0.1") as client:
            answer = await client.get("/")
        return answer.status_code, time.monotonic() - started
    status, took = asyncio.run(run())
    assert status == 200 and page == ["page"] and took < 1.4


def test_desktop_page_does_not_ask(page, monkeypatch):
    monkeypatch.delenv("ACL_WEB_USER")
    monkeypatch.setattr(shared, "refresh", lambda: page.append("accounts"))
    assert client_call("GET", "/").status_code == 200
    assert page == ["page"]


def test_home_is_redrawn_in_place_when_assignments_change():
    from playwright.sync_api import sync_playwright
    script = Path(web.__file__).with_name("static") / "user_accounts_sync.js"
    with sync_playwright() as p:
        browser = p.chromium.launch()
        tab = browser.new_page()
        tab.route("**/*", lambda route: route.fulfill(content_type="text/html", body="<div id=amap-slot><input id=q></div>"))
        tab.goto("http://acl.test/")
        tab.evaluate("""() => { window.ACL_WEB = true; window.n = 0; window.changed = true;
            window.aclRefreshHomeMap = () => { window.n += 1; };
            window.fetch = async () => ({json: async () => ({ok: true, changed: window.changed})}); }""")
        back = "async () => { document.dispatchEvent(new Event('visibilitychange')); await new Promise(r => setTimeout(r, 30)); return window.n; }"
        tab.add_script_tag(path=str(script))
        tab.wait_for_function("window.n === 1")
        tab.evaluate("window.changed = false")
        assert tab.evaluate(back) == 1
        tab.focus("#q")
        tab.evaluate("window.changed = true")
        assert tab.evaluate(back) == 1, "typing on the map is not interrupted"
        tab.evaluate("window.changed = false; document.getElementById('q').blur()")
        assert tab.evaluate(back) == 2
        browser.close()

"""ACL-3514: Home and the Web Builder show the same accounts. Synthetic accounts, no network."""
import asyncio
import json
import time
from pathlib import Path

import httpx
import pytest

from src.web import account_links as links, app as web, builder_access as shared, builder_hidden, hidden_accounts, user_accounts
from src.web.buyer import get_selected_cm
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
    assert on_home() == {} and in_builder() == {}
    assert shared.picker(), "the account stays allowed, so its drafts can still be saved"
    links.link(ACCOUNT, "country", "Peru")
    assert in_builder() == {"Peru": [ACCOUNT]}, "put back on Home, it is back in the Builder"


def test_leaving_another_country_keeps_the_choice():
    shared.select(ASSIGNMENT, "Chile")
    links.link(ACCOUNT, "country", "Peru")
    assert client_call("POST", "/account-links", json={"action": "unlink", "kind": "country", "value": "Peru",
                                                       "account": ACCOUNT}).json()["ok"]
    assert in_builder() == {"Chile": [ACCOUNT]}


def earlier(country="Chile"):
    """A choice as it was saved before ACL-3514."""
    shared._path().write_text(json.dumps({"actor": EMAIL, "accounts": {
        shared.auth.account_key(ACCOUNT): [ASSIGNMENT, country]}}), encoding="utf-8")


@pytest.fixture
def synced(monkeypatch):
    monkeypatch.setattr(user_accounts, "sync", lambda: {"ok": True})


def test_earlier_choices_get_their_country_once(synced):
    earlier()
    assert in_builder() == {"Chile": [ACCOUNT]}
    shared.refresh()
    assert on_home() == in_builder() == {"Chile": [ACCOUNT]}
    links.unlink(ACCOUNT, "country", "Chile")
    shared.refresh()
    assert on_home() == in_builder() == {}


@pytest.mark.parametrize("path, body", [
    ("/account-links", {"action": "unlink", "kind": "country", "value": "Chile", "account": ACCOUNT}),
    ("/account-links", {"action": "close", "kind": "country", "value": "Chile"}),
    ("/account-map-remove", {"account_names": [ACCOUNT], "also_unlink": True}),
])
def test_a_removal_before_the_first_refresh_is_final(synced, path, body):
    earlier()
    links.link(ACCOUNT, "country", "Chile")
    assert client_call("POST", path, json=body).json()["ok"]
    assert on_home() == in_builder() == {}
    shared.refresh()
    assert on_home() == in_builder() == {}


@pytest.mark.parametrize("remove", [
    lambda: hidden_accounts.set_hidden(ACCOUNT, True),
    lambda: builder_hidden.hide(get_selected_cm(), "Chile", [ACCOUNT])])
def test_an_account_the_person_removed_does_not_come_back(synced, remove):
    remove()
    before = hidden_accounts.load(), builder_hidden.load(get_selected_cm())
    earlier()
    shared.refresh()
    assert on_home() == {}
    assert (hidden_accounts.load(), builder_hidden.load(get_selected_cm())) == before


def test_an_earlier_choice_not_confirmed_yet_is_placed_later(synced, monkeypatch):
    earlier()
    with monkeypatch.context() as down:
        down.setattr(shared, "selected", lambda label=None: {})
        shared.refresh()
    assert on_home() == {}
    shared.refresh()
    assert on_home() == {"Chile": [ACCOUNT]}


def test_a_removal_received_from_the_hub_leaves_the_builder(synced, monkeypatch):
    """Taken out of the country on the person's Desktop; the choice is still an earlier one here."""
    from src.web import user_settings
    earlier()
    links.link(ACCOUNT, "country", "Chile")
    monkeypatch.setattr(user_settings, "load_snapshot", lambda email: {
        "hidden": set(), "links": {user_settings._link_key(ACCOUNT, "country", "Chile")}, "etag": ""})
    empty = lambda method, url, headers, body: (200, {}, {"hidden": [], "links": []})  # noqa: E731
    with user_accounts._lock:       # as inside a sync
        assert user_settings.sync(empty, "k", EMAIL)["changed"]
    shared.refresh()
    assert on_home() == in_builder() == {}


def with_statistics(label=ACCOUNT):
    """The statistics workbook has the account in Chile."""
    report = {"countries": [{"country": "Chile", "open_recs": {label: []}, "account_rows": [{"account_label": label}]}]}
    _add_linked_accounts_to_builder(report)
    _drop_other_buyers_builder_rows(report)
    assert report["countries"][0]["account_rows"], "the country overview keeps its statistics"
    return {c["country"]: list(c["open_recs"]) for c in report["countries"] if c["open_recs"]}


def test_statistics_do_not_keep_an_account_taken_out_on_home():
    assert with_statistics() == {"Chile": [ACCOUNT]}, "never placed or removed: the statistics list it"
    links.link(ACCOUNT, "country", "CL")
    body = {"kind": "country", "value": "CL", "account": ACCOUNT}
    assert client_call("POST", "/account-links", json={**body, "action": "unlink"}).json()["changed"]
    assert with_statistics() == {}
    links.link(ACCOUNT, "country", "Chile")
    assert with_statistics() == {"Chile": [ACCOUNT]}, "put back in any way, it is listed again"


def test_statistics_under_a_longer_name_follow_home_too(scoped, monkeypatch):
    scope = shared.auth.scope()
    short = {**scope, "accounts": [{**scope["accounts"][0], "account_name": "Elf191"}]}
    monkeypatch.setattr(shared.auth, "scope", lambda: short)
    assert with_statistics("Elf191 CO") == {"Chile": ["Elf191 CO"]}
    shared.left_home(["Elf191"], "CL")
    assert with_statistics("Elf191 CO") == {}


def test_remove_from_acl_covers_statistics_only_accounts():
    assert with_statistics() == {"Chile": [ACCOUNT]}
    assert client_call("POST", "/account-map-remove", json={"account_names": [ACCOUNT], "also_unlink": True}).json()["ok"]
    assert with_statistics() == {}


def test_the_revision_follows_the_team(monkeypatch):
    first = shared.revision()
    scope = shared.auth.scope()
    more = {**scope, "accounts": scope["accounts"] + [{**scope["accounts"][0], "account_name": "Team account",
                                                       "assignment_ref": "7" * 64}]}
    monkeypatch.setattr(shared.auth, "scope", lambda: more)
    assert shared.revision() not in ("", first)

    def down():
        raise shared.auth.Denied(503, "down")
    monkeypatch.setattr(shared.auth, "scope", down)
    assert shared.revision() == "", "unknown is not a change"


def test_removing_does_not_wait_for_a_running_sync():
    shared.select(ASSIGNMENT, "Chile")
    with user_accounts._lock:
        answer = client_call("POST", "/account-links", json={"action": "unlink", "kind": "country", "value": "Chile",
                                                             "account": ACCOUNT})
    assert answer.json()["changed"] and in_builder() == {}


def test_one_country_is_not_listed_twice():
    links.link("Another account", "country", "CL")
    links.link(ACCOUNT, "country", "Chile")
    shared.select(ASSIGNMENT, "Chile")
    assert links.values_for(ACCOUNT, "country") == ["Chile"]


def test_the_revision_follows_the_accounts():
    first = shared.revision()
    assert shared.revision() == first
    shared.select(ASSIGNMENT, "Chile")
    assert shared.revision() != first


def test_the_tab_gets_the_revision_even_while_a_sync_runs(monkeypatch):
    with user_accounts._lock:
        answer = client_call("POST", "/api/user-accounts/sync", json={}).json()
    assert answer["status"] == "busy" and answer["revision"] == shared.revision()
    monkeypatch.delenv("ACL_WEB_USER")
    monkeypatch.setattr(user_accounts, "sync", lambda: {"ok": True})
    assert client_call("POST", "/api/user-accounts/sync", json={}).json() == {"ok": True}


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


def test_home_is_redrawn_in_place_when_accounts_differ():
    from playwright.sync_api import sync_playwright
    static = Path(web.__file__).with_name("static")
    with sync_playwright() as p:
        browser = p.chromium.launch()
        tab = browser.new_page()
        tab.route("**/*", lambda route: route.fulfill(content_type="text/html", body=
                  "<div id=amap-slot><input id=q><input id=c type=checkbox><input class=amap-avail-show-inactive type=checkbox>"
                  "<select class=amap-known><option value=''><option value=x></select></div>"))
        tab.goto("http://acl.test/")
        tab.evaluate("""() => { window.ACL_WEB = true; window.ACL_ACCOUNTS_REVISION = 'a'; window.rev = 'b'; window.n = 0;
            window.during = () => {};
            window.fetch = async (url) => String(url).startsWith('/account-map')
              ? (window.n += 1, window.during(), {ok: true, headers: new Headers({'X-Accounts-Revision': window.mapRev === undefined ? window.rev : window.mapRev}), text: async () => '<input id=q><input id=c type=checkbox><i>' + window.rev + '</i>'})
              : {json: async () => ({ok: true, changed: false, revision: window.rev})}; }""")
        back = """async () => { document.dispatchEvent(new Event('visibilitychange'));
            await new Promise(r => setTimeout(r, 60));
            return [window.n, (document.querySelector('#amap-slot i') || {}).textContent, document.getElementById('q').value]; }"""
        tab.check(".amap-avail-show-inactive")      # a remembered view setting, ticked by a script
        tab.select_option(".amap-known", "x")
        tab.evaluate("document.activeElement.blur()")
        tab.add_script_tag(path=str(static / "user_assign_local.js"))
        tab.add_script_tag(path=str(static / "user_accounts_sync.js"))
        assert tab.evaluate(back)[0] == 0, "a chosen account stays"
        tab.select_option(".amap-known", "")
        tab.evaluate("document.activeElement.blur()")
        assert tab.evaluate(back) == [1, "b", ""]
        assert tab.evaluate(back) == [1, "b", ""], "nothing new: no second redraw"
        tab.fill("#q", "Per")
        tab.evaluate("document.activeElement.blur(); window.rev = 'c'")
        assert tab.evaluate(back) == [1, "b", "Per"], "typed text stays, focus or not"
        tab.fill("#q", "")
        tab.check("#c")
        tab.evaluate("document.activeElement.blur()")
        assert tab.evaluate(back) == [1, "b", ""], "a tick stays"
        tab.uncheck("#c")
        tab.evaluate("document.activeElement.blur(); window.during = () => { document.getElementById('q').value = 'Chi'; }; 0")
        assert tab.evaluate(back) == [2, "b", "Chi"], "typed while the map was loading"
        tab.evaluate("window.during = () => {}; document.getElementById('q').value = ''")
        assert tab.evaluate(back) == [3, "c", ""]
        tab.evaluate("window.rev = 'd'; window.mapRev = ''; 0")
        assert tab.evaluate(back) == [4, "c", ""], "a map drawn without the Hub is not shown"
        tab.evaluate("window.mapRev = undefined; 0")
        assert tab.evaluate(back) == [5, "d", ""]
        browser.close()

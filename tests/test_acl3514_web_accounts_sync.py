"""ACL-3514: Home and the Web Builder show the same accounts. Synthetic accounts, no network."""
import asyncio
import json
import time
from pathlib import Path

import httpx
import pytest

from src.web import account_links as links, app as web, builder_access as shared, builder_hidden, user_accounts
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

    def no_hub(*a):
        raise OSError("tests have no Hub")

    monkeypatch.setattr(user_accounts, "_urllib_http", no_hub)


def removed(name):
    """The person removed this account (ACL-3601); the Hub has not answered yet."""
    user_accounts.remove_accounts([name])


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
    removed(ACCOUNT)
    shared.select(ASSIGNMENT, "Chile")
    assert not user_accounts.is_removed(ACCOUNT)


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
    lambda: removed(ACCOUNT),
    lambda: builder_hidden.hide(get_selected_cm(), "Chile", [ACCOUNT])])
def test_an_account_the_person_removed_does_not_come_back(synced, remove):
    remove()
    before = user_accounts.removed_keys(), builder_hidden.load(get_selected_cm())
    earlier()
    shared.refresh()
    assert on_home() == {}
    assert (user_accounts.removed_keys(), builder_hidden.load(get_selected_cm())) == before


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


# ── one account under several names ──────────────────────────────────────

PAIRS = [("KLD B90", "KLD B90 CO"), ("FacebookDoc120 - Erik", "FacebookDoc120"), ("Elf191", "Elf191 CO")]


def person_has(monkeypatch, *names):
    """The person's scope and map hold these accounts, each with its own profile and ad account."""
    from tests.profile_lease_fakes import fake_profile
    scope = shared.auth.scope()
    rows = [{**scope["accounts"][0], "account_name": name, "canonical_id": str(201 + i), "ad_account_id": f"act_{201 + i}",
             "profile_id": fake_profile(name), "assignment_ref": str(i + 1) * 64 if i < 9 else f"{i:064x}"} for i, name in enumerate(names)]
    Path(web.get_ad_account_map_path()).write_text(
        "account_name,ad_account_id,profile_id,folder_id,multilogin_instance\n"
        + "".join(f"{r['account_name']},{r['ad_account_id']},{r['profile_id']},folder-test,A\n" for r in rows), encoding="utf-8")
    monkeypatch.setattr(shared.auth, "scope", lambda: {**scope, "accounts": rows})


def take_out(how, name, country="Chile"):
    if how == "remove":
        answer = client_call("POST", "/account-map-remove", json={"account_names": [name], "also_unlink": True})
    else:
        answer = client_call("POST", "/account-links", json={"action": how, "kind": "country", "value": country,
                                                             "account": name if how == "unlink" else ""})
    assert answer.status_code == 200 and answer.json()["ok"], answer.text


@pytest.mark.parametrize("how", ["unlink", "close", "remove"])
@pytest.mark.parametrize("home, statistics", PAIRS + [(b, a) for a, b in PAIRS])
def test_taken_out_under_one_name_it_leaves_under_all(monkeypatch, home, statistics, how):
    person_has(monkeypatch, next(hub for hub, other in PAIRS if home in (hub, other)), "KLD B91", "KLD B93")
    links.link(home, "country", "Chile")
    links.link("KLD B93", "country", "Peru")
    assert statistics in with_statistics(statistics)["Chile"]
    take_out(how, home)
    assert "Chile" not in on_home() and "Chile" not in with_statistics(statistics)
    assert with_statistics("KLD B91")["Chile"] == ["KLD B91"], "another account with a similar name stays"
    assert in_builder() == {"Peru": ["KLD B93"]}


@pytest.mark.parametrize("out, back", PAIRS + [(b, a) for a, b in PAIRS])
def test_put_back_under_the_other_name_it_is_in_both(monkeypatch, out, back):
    person_has(monkeypatch, next(hub for hub, other in PAIRS if out in (hub, other)))
    links.link(out, "country", "Chile")
    take_out("unlink", out)
    assert with_statistics(back) == {}
    assert client_call("POST", "/account-links", json={"action": "link", "kind": "country", "value": "CL",
                                                       "account": back}).json()["changed"]
    assert on_home() == {"Chile": [back]}, "the emptied country is still on Home, so it is the one to return to (ACL-3526)"
    assert with_statistics(back) == {"Chile": [back]}
    assert out in with_statistics(out)["Chile"]


def test_two_accounts_of_the_scope_that_differ_in_the_tail_stay_apart(monkeypatch):
    person_has(monkeypatch, "Elf191 PE", "Elf191 CO")
    links.link("Elf191 PE", "country", "Chile")
    links.link("Elf191 CO", "country", "Chile")
    take_out("unlink", "Elf191 PE")
    assert on_home() == in_builder() == {"Chile": ["Elf191 CO"]}
    assert with_statistics("Elf191 PE") == {"Chile": ["Elf191 CO"]}


def test_a_builder_choice_follows_home_under_the_other_name(monkeypatch):
    person_has(monkeypatch, "KLD B90")
    links.link("KLD B90 CO", "country", "Chile")
    shared.select("1" * 64, "Chile")
    assert on_home() == {"Chile": ["KLD B90 CO"]}, "it stands there already: no second row"
    assert "KLD B90" in in_builder()["Chile"], "the chosen name can be worked with"
    take_out("unlink", "KLD B90 CO")
    assert on_home() == in_builder() == with_statistics("KLD B90 CO") == {}


def test_a_new_choice_shows_an_account_removed_under_the_other_name(monkeypatch):
    person_has(monkeypatch, "KLD B90", "KLD B91")
    for name in ("KLD B90 CO", "KLD B91 CO"):
        removed(name)
        builder_hidden.hide(get_selected_cm(), "Chile", [name])
    shared.select("1" * 64, "Chile")
    assert user_accounts.removed_keys() == {"kld b91 co"}
    assert builder_hidden.labels_in(get_selected_cm(), "Chile") == ["KLD B91 CO"]


def test_a_removal_does_not_touch_an_earlier_choice_with_the_same_first_word(synced, monkeypatch):
    person_has(monkeypatch, "KLD B90", "KLD B91")
    shared._path().write_text(json.dumps({"actor": EMAIL, "accounts": {     # saved under the full name and the first word
        "kld b90": ["1" * 64, "Chile"], "kld": ["2" * 64, "Chile"]}}), encoding="utf-8")
    links.link("KLD B90 CO", "country", "Chile")
    with monkeypatch.context() as down:         # the first placement fails
        down.setattr(shared, "selected", lambda label=None: {})
        shared.refresh()
    take_out("unlink", "KLD B90 CO")
    assert in_builder() == {"Chile": ["KLD B91"]}
    shared.refresh()
    assert on_home() == in_builder() == {"Chile": ["KLD B91"]}


def test_an_earlier_choice_waits_while_the_hub_is_silent(synced, monkeypatch):
    earlier()
    with monkeypatch.context() as down:
        down.setattr(shared.auth, "picker_grants", lambda: {})
        shared.refresh()
        assert on_home() == {}
    shared.refresh()
    assert on_home() == {"Chile": [ACCOUNT]}


# ── removed from ACL ─────────────────────────────────────────────────────

@pytest.mark.parametrize("hidden, statistics", [("KLD B90", "KLD B90"), ("KLD B90", "KLD B90 CO"), ("KLD B90 CO", "KLD B90")])
def test_statistics_do_not_list_a_removed_account(monkeypatch, hidden, statistics):
    person_has(monkeypatch, "KLD B90", "KLD B91")
    removed(hidden)
    assert with_statistics(statistics) == {}
    assert with_statistics("KLD B91") == {"Chile": ["KLD B91"]}
    links.link("KLD B90", "country", "Chile")
    assert statistics in with_statistics(statistics)["Chile"], "Home shows it in this country, so does the Builder"


def test_a_former_name_the_hub_removed_does_not_take_the_account_away(monkeypatch):
    person_has(monkeypatch, "KLD B90")
    state = user_accounts.load_state()
    monkeypatch.setattr(user_accounts, "load_state", lambda: {**state, "removed": ["KLD B90 CO"]})
    assert with_statistics("KLD B90") == {"Chile": ["KLD B90"]}


def test_desktop_lists_the_persons_account_until_it_is_removed(monkeypatch):
    monkeypatch.delenv("ACL_WEB_USER")
    links.link(ACCOUNT, "country", "Chile")          # ACL-3601: Desktop lists the person's own accounts
    report = {"countries": [{"country": "Chile", "open_recs": {ACCOUNT: []}}]}
    _drop_other_buyers_builder_rows(report)
    assert list(report["countries"][0]["open_recs"]) == [ACCOUNT]
    monkeypatch.setattr(user_accounts, "removed_keys", lambda: {ACCOUNT.lower()})
    _drop_other_buyers_builder_rows(report)
    assert list(report["countries"][0]["open_recs"]) == []


# ── the revision does not ask the Hub while a page is drawn ──────────────

def test_the_revision_costs_the_map_no_hub_request(monkeypatch):
    asked = []
    scope = shared.auth.scope
    monkeypatch.setattr(shared.auth, "scope", lambda: asked.append(1) or scope())
    assert web._build_account_map_view({"countries": []})["accounts_revision"] == shared.revision()
    assert len(asked) == 2, "one for the map, one for the tab's own question"


def test_a_page_with_a_hanging_hub_waits_no_longer_for_the_revision(monkeypatch):
    """Both draws of the map: the page and the fragment ask the Hub only for the accounts themselves."""
    asked = []

    def hangs():
        asked.append(1)
        raise shared.auth.Denied(503, "timed out")
    monkeypatch.setattr(shared.auth, "scope", hangs)
    monkeypatch.setattr(web, "get_cached_report", lambda: ({"countries": []}, None, []))
    monkeypatch.setattr(web, "resolve_period", lambda df, a, b, c: (a, b))
    monkeypatch.setattr(web, "report_for_period", lambda r, df, a, b: r)
    monkeypatch.setattr(shared, "revision", lambda grants=None: "" if grants is not None else pytest.fail("one more request"))
    answer = client_call("GET", "/account-map")
    assert answer.status_code == 200 and answer.headers["X-Accounts-Revision"] == "" and len(asked) == 1
    for name in ("_load_ref_options", "_load_draft_status", "_build_goals_view", "_installed_release"):
        monkeypatch.setattr(web, name, lambda *a: {})
    page = web._render_report(web.Request({"type": "http", "method": "GET", "path": "/", "headers": [], "query_string": b""}))
    assert page.status_code == 200 and page.context["accounts_revision"] == ""


# ── the cost of a draw ───────────────────────────────────────────────────

def draw_cost(monkeypatch, accounts, countries):
    """How often names are resolved in one draw: every fifth account stands on Home under another name, some have gone."""
    names = sorted({c.title() for c in web._COUNTRY_CODES if len(c) > 3})[:countries]
    person_has(monkeypatch, *(f"KLD B{i}" for i in range(accounts)))
    links._write([{"account_name": f"KLD B{i}" + ("" if i % 5 else " CO"), "kind": "country", "value": names[i % countries]}
                  for i in range(accounts)]
                 + [{"account_name": f"Old Z{i}", "kind": "country", "value": names[i % countries]} for i in range(10)])
    shared.left_home([f"KLD B{i} PE" for i in range(5)])
    report = {"countries": [{"country": c, "open_recs": {f"KLD B{i}": [] for i in range(accounts)}, "account_rows": []}
                            for c in names]}
    done = {"identity": 0, "_number": 0}
    with monkeypatch.context() as counted:
        for name in done:
            def count(*args, real=getattr(shared.auth, name), name=name):
                done[name] += 1
                return real(*args)
            counted.setattr(shared.auth, name, count)
        _add_linked_accounts_to_builder(report)
        _drop_other_buyers_builder_rows(report)
    assert sum(len(c["open_recs"]) for c in report["countries"]) > accounts
    return done


def test_a_draw_resolves_each_name_once(monkeypatch):
    few = draw_cost(monkeypatch, 60, 2)
    many = draw_cost(monkeypatch, 60, 30)
    assert many == few, "the number of countries does not matter"
    names = 60 + 12 + 10 + 5        # Hub names, other names on Home, unknown ones, taken out
    assert few["identity"] <= names
    double = draw_cost(monkeypatch, 120, 30)
    assert double["identity"] <= 2 * names and double["_number"] <= 2 * few["_number"], "linear in accounts"


# ── ACL-3526: a Hub that does not answer is not "no accounts" ─────────────

def hub_is_down(monkeypatch):
    def down():
        raise shared.auth.Denied(503, "timed out")
    monkeypatch.setattr(shared.auth, "scope", down)


@pytest.mark.parametrize("method, path, body", [
    ("GET", "/api/accounts-overview", None),
    ("GET", "/api/account-notes", None),
    ("GET", "/api/builder-state?name=queue", None),
    ("POST", "/api/builder-state", {"name": "queue", "document": {"items": []}, "base": 0}),
    ("GET", "/account-map/available", None),
])
def test_without_the_hub_an_answer_is_an_error_and_never_an_empty_list(monkeypatch, method, path, body):
    links.link(ACCOUNT, "country", "Chile")
    hub_is_down(monkeypatch)
    answer = client_call(method, path, **({"json": body} if body else {}))
    assert answer.status_code == 503, answer.text
    assert on_home() == {"Chile": [ACCOUNT]}, "nothing was written"


def test_home_says_the_accounts_cannot_be_loaded_and_shows_no_zeros(monkeypatch):
    links.link(ACCOUNT, "country", "Chile")
    monkeypatch.setattr(web, "get_cached_report", lambda: ({"countries": []}, None, []))
    monkeypatch.setattr(web, "report_for_period", lambda r, df, a, b: r)
    shown = client_call("GET", "/account-map").text
    assert ACCOUNT in shown and "amap-unavailable" not in shown and "amap-no-accounts" not in shown
    hub_is_down(monkeypatch)
    shown = client_call("GET", "/account-map").text
    assert "Accounts can't be loaded, try again." in shown and ">Try again</button>" in shown
    for wrong in ("All accounts", "not covered", "amap-no-accounts", "Available accounts", "amap-new-country"):
        assert wrong not in shown, wrong


def test_a_person_without_accounts_gets_one_message(monkeypatch):
    monkeypatch.setattr(web, "get_cached_report", lambda: ({"countries": []}, None, []))
    monkeypatch.setattr(web, "report_for_period", lambda r, df, a, b: r)
    assert "You have no accounts yet" not in client_call("GET", "/account-map").text
    person_has(monkeypatch)
    shown = client_call("GET", "/account-map").text
    assert shown.count("You have no accounts yet. Ask your team lead to assign you one, or add it by name.") == 1
    assert "amap-unavailable" not in shown and "All accounts" not in shown


def test_an_account_placed_from_available_accounts_stands_on_home_and_in_the_builder(monkeypatch):
    person_has(monkeypatch, "KLD B1")
    answer = client_call("POST", "/account-links", json={"action": "link", "kind": "country", "value": "Chile", "account": "KLD B1"})
    assert answer.status_code == 200 and answer.json()["ok"], answer.text
    assert on_home() == {"Chile": ["KLD B1"]} and in_builder() == {"Chile": ["KLD B1"]}
    foreign = client_call("POST", "/account-links", json={"action": "link", "kind": "country", "value": "Chile", "account": "Somebody else"})
    assert foreign.status_code == 403 and on_home() == {"Chile": ["KLD B1"]}


# ── ACL-3526: Remove country and Put in country do what Home shows ────────

def not_ready(monkeypatch, *names):
    scope = shared.auth.scope()
    rows = [{**row, "ready": row["account_name"] not in names} for row in scope["accounts"]]
    monkeypatch.setattr(shared.auth, "scope", lambda: {**scope, "accounts": rows})


def home_page(monkeypatch, report=None):
    monkeypatch.setattr(web, "get_cached_report", lambda: (report or {"countries": []}, None, []))
    monkeypatch.setattr(web, "report_for_period", lambda r, df, a, b: r)
    return client_call("GET", "/account-map").text


def window_numbers(page):
    """What the "Remove country" window of the feed is given, per country: accounts, and how many stay elsewhere."""
    island = page.split('id="ct-own-accounts">', 1)[1].split("</script>", 1)[0]
    return {c["country"]: (c["count"], c["elsewhere"]) for c in json.loads(island)["countries"]}


@pytest.mark.parametrize("names", [["KLD B1"], ["KLD B1", "KLD B2"]])
def test_remove_country_takes_every_account_home_shows(monkeypatch, names):
    person_has(monkeypatch, *names)
    not_ready(monkeypatch, "KLD B1")
    for name in [*names, "Someone else's"]:
        links.link(name, "country", "Chile")
    assert window_numbers(home_page(monkeypatch))["Chile"] == (len(names), 0), "the number the window shows"
    answer = client_call("POST", "/account-links", json={"action": "close", "kind": "country", "value": "Chile"}).json()
    assert answer == {"ok": True, "changed": True, "freed": names}
    assert on_home() == {"Chile": ["Someone else's"]}, "an account out of the person's scope is not touched or named"
    again = client_call("POST", "/account-links", json={"action": "close", "kind": "country", "value": "Chile"}).json()
    assert again["changed"] is False and "nothing to remove" in again["reason"]


def test_an_account_of_two_countries_is_counted_as_staying(monkeypatch):
    person_has(monkeypatch, "KLD B1", "KLD B2")
    for name, country in (("KLD B1", "Chile"), ("KLD B2", "Chile"), ("KLD B2", "Peru")):
        links.link(name, "country", country)
    numbers = window_numbers(home_page(monkeypatch))
    assert numbers["Chile"] == (2, 1) and numbers["Peru"] == (1, 1)


def available(monkeypatch):
    import re
    return sorted(set(re.findall(r'amap-avail-pick" value="([^"]*)"', home_page(monkeypatch))))


@pytest.mark.parametrize("names", [["KLD B88", "KLD B91", "KLD B98"], ["Elf191 PE", "Elf191 CO", "Doc120"]])
def test_a_placed_account_hides_no_other_one_in_available(monkeypatch, names):
    person_has(monkeypatch, *names)
    assert available(monkeypatch) == sorted(names)
    assert put(names[0], "Chile")
    assert available(monkeypatch) == sorted(names[1:])
    assert client_call("POST", "/account-map-remove",
                       json={"account_names": names[1:2], "also_unlink": True}).json()["ok"]
    assert available(monkeypatch) == sorted(names[2:])


def test_a_country_total_adds_every_statistics_row_once(monkeypatch):
    """Statistics find a row by the first word, so both rows hold the sum of both: the total takes it once."""
    import pandas as pd
    person_has(monkeypatch, "KLD B88", "KLD B91")
    for name in ("KLD B88", "KLD B91"):
        links.link(name, "country", "Chile")
    frame = pd.DataFrame([{"Account Alias": name, "Country Final": "Chile", "$ Spend": spend, "# Leads": 1, "# FTDs": 0,
                           "Date": pd.Timestamp("2026-12-20"), "CM": "X"} for name, spend in (("KLD B88", 10.0), ("KLD B91", 20.0))])
    country = web._build_account_map_view({"countries": []}, frame, "", "", "all")["countries"][0]
    assert (country["spend"], country["leads"]) == (30.0, 2)


@pytest.mark.parametrize("desktop", [False, True])
def test_available_accounts_say_what_remove_does(monkeypatch, desktop):
    person_has(monkeypatch, "KLD B1")
    if desktop:
        monkeypatch.delenv("ACL_WEB_USER")
    page = home_page(monkeypatch)
    assert "Remove selected" in page and "only hides" not in page and "Add brings them back" in page


def test_an_account_placed_under_its_other_name_is_not_available(monkeypatch):
    person_has(monkeypatch, "KLD B88", "KLD B91")
    links.link("KLD B88 CO", "country", "Chile")
    assert available(monkeypatch) == ["KLD B91"]


def test_an_account_under_both_spellings_does_not_stay_in_another_country(monkeypatch):
    person_has(monkeypatch, "KLD B1")
    for country in ("CL", "Chile"):
        links.link("KLD B1", "country", country)
    page = home_page(monkeypatch)
    assert window_numbers(page)["Chile"] == (1, 1) and "in another country" not in page
    assert client_call("POST", "/account-links", json={"action": "close", "kind": "country", "value": "CL"}).json()["changed"]
    assert on_home() == {"Chile": ["KLD B1"]}, "it stays elsewhere on Home, as the window says"


def test_the_campaign_status_of_a_country_leaves_out_accounts_that_are_not_ready(monkeypatch):
    person_has(monkeypatch, "KLD B1", "KLD B2")
    not_ready(monkeypatch, "KLD B1")
    ask = lambda *names: client_call("GET", "/campaign-inventory/status?" + "&".join("account=" + n for n in names))  # noqa: E731
    answer = ask("KLD B1", "KLD B2")
    assert answer.status_code == 200 and list(answer.json()["accounts"]) == ["KLD B2"], answer.text
    assert ask("KLD B1").json()["accounts"] == ask("KLD B1 CO").json()["accounts"] == {}
    assert ask("KLD B2", "Somebody else").status_code == 403
    hub_is_down(monkeypatch)
    assert ask("KLD B2").status_code == 503


def put(account, country):
    answer = client_call("POST", "/account-links", json={"action": "link", "kind": "country", "value": country, "account": account})
    assert answer.status_code == 200, answer.text
    return answer.json()["changed"]


@pytest.mark.parametrize("asked", ["Chile", "CL", "cl", "chile"])
def test_put_in_country_joins_the_stored_country(monkeypatch, asked):
    person_has(monkeypatch, "KLD B1", "Elf403")
    links.link("KLD B1", "country", "CL")
    assert put("Elf403", asked)
    assert on_home() == {"CL": ["Elf403", "KLD B1"]}


def test_put_in_country_with_both_spellings_adds_no_third_and_no_double(monkeypatch):
    person_has(monkeypatch, "KLD B1", "KLD B2", "Elf403")
    links.link("KLD B1", "country", "CL")
    links.link("KLD B2", "country", "Chile")
    assert put("Elf403", "Chile")
    assert not put("KLD B1", "Chile"), "it already stands in this country"
    assert on_home() == {"CL": ["KLD B1"], "Chile": ["Elf403", "KLD B2"]}


def test_put_in_country_prefers_the_spelling_of_the_persons_own_home(monkeypatch):
    person_has(monkeypatch, "KLD B1", "Elf403")
    links.link("Someone else's", "country", "Chile")
    links.link("KLD B1", "country", "CL")
    assert put("Elf403", "Chile")
    assert on_home() == {"CL": ["Elf403", "KLD B1"], "Chile": ["Someone else's"]}


def test_home_sends_the_stored_key(monkeypatch):
    person_has(monkeypatch, "KLD B1", "Elf403")
    links.link("KLD B1", "country", "CL")
    page = home_page(monkeypatch, {"countries": [{"country": "Chile", "account_rows": [], "my_totals": {}, "my_spend": 0}]})
    assert '"home": [["CL", "Chile"]]' in page and '["Chile", "Chile"]' not in page


def test_without_the_hub_no_country_is_changed(monkeypatch):
    links.link(ACCOUNT, "country", "Chile")
    hub_is_down(monkeypatch)
    for body in ({"action": "close"}, {"action": "link", "account": ACCOUNT}):
        assert client_call("POST", "/account-links", json={"kind": "country", "value": "Chile", **body}).status_code == 503
    assert on_home() == {"Chile": [ACCOUNT]}


# ── ACL-3526: the Hub fails in the middle of one operation ────────────────

def fails_at(monkeypatch, number):
    scope, asked = shared.auth.scope(), []

    def answer():
        asked.append(1)
        if len(asked) == number:
            raise shared.auth.Denied(503, "timed out")
        return scope
    monkeypatch.setattr(shared.auth, "scope", answer)
    return asked


def test_a_hub_that_comes_back_within_one_call_gives_no_partial_list(monkeypatch):
    shared.select(ASSIGNMENT, "Chile")
    assert shared.picker()
    fails_at(monkeypatch, 1)
    assert shared.auth.unavailable(shared.picker())


def archive(monkeypatch):
    from src.web import builder_lifecycle
    saved = []
    monkeypatch.setattr(builder_lifecycle, "change", lambda *a, **k: saved.append(1) or {
        "saved_at": 1, "data": {"v": 1, "forms": {}, "removed": {}, "lifecycle": {f"Chile|{ACCOUNT}#c1": {"state": "archived"}}}})
    body = {"buyer": "", "state": "archived", "campaigns": [{"key": f"Chile|{ACCOUNT}", "id": "c1", "revision": 0}]}
    return saved, client_call("POST", "/api/builder-lifecycle", json=body)


def test_the_archive_answer_says_what_happened(monkeypatch):
    whole = shared.auth.scope
    asked = fails_at(monkeypatch, 0)
    saved, answer = archive(monkeypatch)
    assert saved and answer.json()["ok"] and answer.json()["doc"]["data"]["lifecycle"], answer.text
    for number in range(1, len(asked) + 2):         # a failure at any question: either refused and not saved, or saved and told so
        monkeypatch.setattr(shared.auth, "scope", whole)
        fails_at(monkeypatch, number)
        saved, answer = archive(monkeypatch)
        assert bool(saved) == (answer.status_code == 200), (number, answer.text)

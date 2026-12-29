"""ACL-3592: a Web person can take an account out of their own countries and list, also one not assigned to them.

Invented accounts, a fake Hub, no network."""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.web import account_links as links, app as web, hidden_accounts, operational_auth as auth, user_settings
from tests.test_acl3369_operational_auth import client_call, scoped, ACCOUNT, EMAIL  # noqa: F401
from tests.profile_lease_fakes import fake_profile

#: In the person's country, but assigned to nobody the person can see.
GONE = "Departed account"
#: In the person's scope (a team member's), not assigned to the person.
MATE = "Teammate account"
MATE_EMAIL = "mate@example.test"


@pytest.fixture(autouse=True)
def local(scoped, monkeypatch, tmp_path):
    amap = web.get_ad_account_map_path()
    monkeypatch.setattr(links, "get_local_config_dir", lambda: str(tmp_path))
    monkeypatch.setattr(links, "get_ad_account_map_path", lambda: amap)
    monkeypatch.setattr("config.paths.get_local_config_dir", lambda: str(tmp_path))
    monkeypatch.setattr(web, "_accounts_spending_today", lambda accounts: [])
    scoped["actor"]["role"] = "team_lead"
    scoped["accounts"].append({
        **scoped["accounts"][0], "account_name": MATE, "user_email": MATE_EMAIL, "canonical_id": "202",
        "ad_account_id": "act_202", "profile_id": fake_profile(MATE), "assignment_ref": "2" * 64})
    with open(amap, "a", encoding="utf-8") as fh:
        fh.write(f"{GONE},act_303,{fake_profile(GONE)},folder-test,A\n")
    for name in (ACCOUNT, MATE, GONE):
        links.link(name, "country", "Chile")
    return scoped


def on_home():
    return {name for name, _country in links.all_pairs("country")}


def map_text():
    return Path(web.get_ad_account_map_path()).read_text(encoding="utf-8")


def accounts_tab():
    """The names the Accounts tab lists without «show them»."""
    answer = client_call("GET", "/api/accounts-overview")
    assert answer.status_code == 200, answer.text
    return {row["label"] for row in answer.json()["accounts"] if not row.get("hidden")}


def home_accounts():
    """The names Home shows: in a country or in Available accounts."""
    view = web._build_account_map_view({"countries": []}, None, "", "", "all")
    rows = [r["account"] for c in view["countries"] for r in c["rows"]]
    for bucket in ("available", "available_inactive"):
        rows += [r["account"] for r in view.get(bucket) or []]
    return set(rows)


REMOVALS = {
    "home_one": lambda name: ("/account-map-remove", {"account_name": name, "also_unlink": True}),
    "home_country": lambda name: ("/account-links", {"action": "unlink", "kind": "country", "value": "Chile",
                                                     "account": name}),
    "accounts_bulk": lambda name: ("/account-map-remove", {"account_names": [name], "also_unlink": True}),
    "accounts_hide": lambda name: ("/api/accounts-hidden", {"label": name, "hidden": True}),
}


def remove(how, name):
    path, body = REMOVALS[how](name)
    return client_call("POST", path, json=body)


@pytest.mark.parametrize("how", list(REMOVALS))
def test_an_account_in_my_country_that_is_not_assigned_to_me_can_be_removed(how):
    answer = remove(how, GONE)
    assert answer.status_code == 200 and answer.json()["ok"], answer.text


@pytest.mark.parametrize("how", ["home_one", "home_country", "accounts_bulk"])
def test_it_leaves_my_countries(how):
    assert remove(how, GONE).json()["ok"]
    assert on_home() == {ACCOUNT, MATE}
    assert GONE not in home_accounts() | accounts_tab()


def test_removal_in_accounts_without_unlink_also_leaves_my_countries():
    assert client_call("POST", "/account-map-remove", json={"account_names": [GONE]}).json()["ok"]
    assert GONE not in on_home()


def test_several_at_once():
    answer = client_call("POST", "/account-map-remove", json={"account_names": [GONE, MATE], "also_unlink": True})
    assert answer.status_code == 200, answer.text
    assert on_home() == {ACCOUNT}
    assert home_accounts() == {ACCOUNT} and accounts_tab() == {ACCOUNT}


def test_a_team_members_account_i_removed_leaves_home_and_accounts():
    assert remove("home_one", MATE).json()["ok"]
    assert MATE not in home_accounts(), "not in Available accounts either"
    assert accounts_tab() == {ACCOUNT}
    shown = client_call("GET", "/api/accounts-overview").json()["accounts"]
    assert {r["label"]: (r["assigned"], r["hidden"]) for r in shown} == {ACCOUNT: (True, False), MATE: (False, True)}
    assert client_call("POST", "/api/accounts-hidden", json={"label": MATE, "hidden": False}).json()["ok"]
    assert accounts_tab() == {ACCOUNT, MATE}, "Unhide brings it back"


def test_putting_it_back_in_a_country_shows_it_again():
    assert remove("home_one", MATE).json()["ok"]
    links.link(MATE, "country", "Peru")
    assert MATE in home_accounts() and MATE in accounts_tab()


def fake_hub(rows):
    """The person's own settings on the Hub, as /v1/my-settings keeps them: every write is stamped, reads have an ETag."""
    hub = {"links": {(n, "country", "Chile"): None for n in rows}, "hidden": {}, "posts": [], "written": {}}

    def http(method, url, headers, body):
        assert url.endswith("/v1/my-settings") and headers["Authorization"] == "Bearer k"
        if method == "GET":
            data = {"hidden": [{"account_name": n, "hidden": h, "updated_at": hub["written"].get(n, "0")}
                               for n, h in hub["hidden"].items()],
                    "links": [{"account_name": n, "kind": k, "value": v, "removed_at": r,
                               "updated_at": hub["written"].get((n, k, v), "0")}
                              for (n, k, v), r in hub["links"].items()]}
            etag = str(hash(json.dumps(data, sort_keys=True)))
            if headers.get("If-None-Match") == etag:
                return 304, {"etag": etag}, None
            return 200, {"etag": etag}, data
        data = json.loads(body)
        hub["posts"].append(data)
        for item in data["hidden"]:
            write(hub, item["account_name"], hidden=item["hidden"])
        for item in data["links"]:
            write(hub, (item["account_name"], item["kind"], item["value"]), removed=bool(item.get("removed")))
        return 200, {}, {"ok": True}
    return hub, http


def write(hub, row, *, removed=False, hidden=None):
    """One write on the Hub, from this machine or another one."""
    hub["written"][row] = str(int(hub["written"].get(row, "0")) + 1)
    if hidden is None:
        hub["links"][row] = "now" if removed else None
    else:
        hub["hidden"][row] = hidden


@pytest.mark.parametrize("name", [GONE, MATE])
def test_it_does_not_come_back_after_a_reload_and_a_hub_sync(name):
    hub, http = fake_hub([ACCOUNT, MATE, GONE])
    user_settings.sync(http, "k", EMAIL)
    assert remove("home_one", name).json()["ok"]
    for _ in range(2):
        user_settings.sync(http, "k", EMAIL)
        assert name not in on_home() and name not in home_accounts() | accounts_tab()
    assert hub["links"][(name, "country", "Chile")] == "now" and hub["hidden"][hidden_accounts._key(name)] is True


def test_nothing_of_another_account_or_person_changes(local, monkeypatch):
    hidden_accounts.set_hidden("Somebody hidden earlier", True)
    scope_before = json.dumps(local["accounts"], sort_keys=True)
    monkeypatch.setattr(auth, "change_assignment", lambda *a: pytest.fail("the assignment was changed"))
    monkeypatch.setattr(web, "_accounts_spending_today",
                        lambda names: pytest.fail("read an account outside the scope") if names else [])
    from src.analysis_agent import account_refresh
    monkeypatch.setattr(account_refresh, "forget_accounts", lambda *a: pytest.fail("dropped its stop"))
    map_before = map_text()
    for how in REMOVALS:
        links.link(GONE, "country", "Chile")
        assert remove(how, GONE).status_code == 200
    assert map_text() == map_before, "the workspace map keeps the binding of an account that is not mine"
    assert json.dumps(local["accounts"], sort_keys=True) == scope_before
    assert on_home() - {GONE} == {ACCOUNT, MATE}
    assert hidden_accounts.load() == {hidden_accounts._key(GONE), "somebody hidden earlier"}


@pytest.mark.parametrize("how", list(REMOVALS))
def test_an_account_i_neither_have_nor_see_is_refused(how):
    map_before = map_text()
    for name in ("Unassigned", "Nobody at all"):
        assert remove(how, name).status_code == 403
    assert map_text() == map_before and on_home() == {ACCOUNT, MATE, GONE} and not hidden_accounts.load()


def test_one_stranger_refuses_the_whole_request():
    answer = client_call("POST", "/account-map-remove", json={"account_names": [GONE, "Nobody"], "also_unlink": True})
    assert answer.status_code == 403
    assert GONE in on_home() and not hidden_accounts.load()


@pytest.mark.parametrize("path, body", [
    ("/account-links", {"action": "link", "kind": "country", "value": "Peru", "account": GONE}),
    ("/api/accounts-hidden", {"label": GONE, "hidden": False}),
    ("/api/account-notes", {"account": GONE, "text": "note"}),
    ("/account-link-patch", {"account_name": GONE, "link": "https://example.test"}),
])
def test_only_removal_is_open_outside_the_scope(path, body):
    assert client_call("POST", path, json=body).status_code == 403


@pytest.mark.parametrize("how", list(REMOVALS))
def test_removing_an_assigned_account_works_as_before_on_the_web(how):
    assert remove(how, ACCOUNT).json()["ok"]
    if how == "accounts_hide":
        assert ACCOUNT in on_home()
    else:
        assert ACCOUNT not in on_home()
    assert ACCOUNT in accounts_tab(), "it stays assigned and in the Accounts list"


def test_accounts_removal_of_an_assigned_account_keeps_its_country():
    assert client_call("POST", "/account-map-remove", json={"account_names": [ACCOUNT]}).json()["removed"] == [ACCOUNT]
    assert ACCOUNT in on_home() and f"{ACCOUNT}," not in map_text()


def test_desktop_removal_works_as_before(monkeypatch):
    monkeypatch.delenv("ACL_WEB_USER")
    client = TestClient(web.app, base_url="http://localhost")
    answer = client.post("/account-map-remove", json={"account_names": [GONE]}).json()
    assert answer["removed"] == [GONE] and answer["unlinked"] == []
    assert GONE in on_home() and f"{GONE}," not in map_text()
    assert client.post("/api/accounts-hidden", json={"label": "Sheet only", "hidden": True}).json()["ok"]


# ── the Hub keeps the placement under another spelling than the map row ──

#: (the name in the scope, the map row, the name the Hub keeps the placement under)
SPELLINGS = [("Elf191", "Elf191", "Elf191 - Person"), ("Elf191", "Elf191", "Elf191 CO"),
             ("KLD_BFM_901", "KLD_BFM_901", "FacebookMKTOBFM901"),
             ("FacebookMKTOBFM901", "KLD_BFM_901", "FacebookMKTOBFM901")]


def account(state, scope_name, who, number, *, map_row=None, ready=True):
    state["accounts"].append({
        **state["accounts"][0], "account_name": scope_name, "user_email": who, "canonical_id": number if ready else "",
        "ad_account_id": f"act_{number}" if ready else "", "profile_id": fake_profile(scope_name),
        "assignment_ref": number[0] * 64, "ready": ready})
    if map_row:
        with open(web.get_ad_account_map_path(), "a", encoding="utf-8") as fh:
            fh.write(f"{map_row},act_{number},{fake_profile(scope_name)},folder-test,A\n")


def web_sync(monkeypatch, settings, rounds=1):
    """The whole account sync of a Web workspace: the account list answers 304, then the settings."""
    from src.web import user_accounts

    monkeypatch.setattr(user_accounts, "_ensure_library", lambda *a: None)
    monkeypatch.setattr(user_accounts, "_get_my_accounts", lambda *a: (304, {}, None))

    def http(method, url, headers, body):
        return settings(method, url, {**headers, "Authorization": "Bearer k"}, body)
    for _ in range(rounds):
        assert user_accounts.sync(http, lambda: "")["status"] == "not_modified"


def active(hub):
    return [name for (name, _kind, _value), removed in hub["links"].items() if not removed]


@pytest.mark.parametrize("how", ["home_one", "home_country"])
@pytest.mark.parametrize("who", [EMAIL, MATE_EMAIL])
@pytest.mark.parametrize("scope_name, map_row, hub_name", SPELLINGS)
def test_another_spelling_on_the_hub_stays_removed(local, monkeypatch, scope_name, map_row, hub_name, who, how):
    account(local, scope_name, who, "501", map_row=map_row)
    links.links_path().unlink()
    hub, http = fake_hub([hub_name])
    web_sync(monkeypatch, http)
    [shown] = on_home()
    assert remove(how, shown).json()["ok"]
    web_sync(monkeypatch, http, rounds=3)
    assert not on_home() and not active(hub), "removed on the Hub, so also on another machine"


@pytest.mark.parametrize("scope_name, map_row, hub_name", SPELLINGS)
def test_a_failed_hub_write_is_sent_again(local, monkeypatch, scope_name, map_row, hub_name):
    account(local, scope_name, MATE_EMAIL, "501", map_row=map_row)
    links.links_path().unlink()
    hub, http = fake_hub([hub_name])
    web_sync(monkeypatch, http)
    [shown] = on_home()
    assert remove("home_one", shown).json()["ok"]
    web_sync(monkeypatch, lambda method, *a: (503, {}, None) if method == "POST" else http(method, *a), rounds=2)
    assert not on_home() and active(hub) == [hub_name]
    web_sync(monkeypatch, http, rounds=3)
    assert not on_home() and not active(hub)


def test_two_spellings_of_one_placement_leave_together(local, monkeypatch):
    account(local, "Elf191", MATE_EMAIL, "501", map_row="Elf191")
    links.links_path().unlink()
    hub, http = fake_hub(["Elf191", "Elf191 - Person"])
    web_sync(monkeypatch, http)
    assert remove("home_one", "Elf191").json()["ok"]
    web_sync(monkeypatch, http, rounds=3)
    assert not on_home() and not active(hub)


def test_accounts_with_their_own_rows_stay_apart_on_the_hub(local, monkeypatch):
    account(local, "Elf191", MATE_EMAIL, "501", map_row="Elf191")
    account(local, "Elf191 PE", MATE_EMAIL, "601", map_row="Elf191 PE")
    links.links_path().unlink()
    hub, http = fake_hub(["Elf191", "Elf191 PE"])
    web_sync(monkeypatch, http)
    assert remove("home_one", "Elf191 PE").json()["ok"]
    web_sync(monkeypatch, http, rounds=3)
    assert on_home() == {"Elf191"} and active(hub) == ["Elf191"]


@pytest.mark.parametrize("ready", [True, False])
@pytest.mark.parametrize("scope_name, placed", [("Elf191", "Elf191 CO"), ("Elf191", "Elf191 - Person"),
                                                ("KLD_BFM_901", "FacebookMKTOBFM901")])
def test_removed_under_another_spelling_it_leaves_the_lists(local, scope_name, placed, ready):
    account(local, scope_name, MATE_EMAIL, "501", ready=ready)
    links.link(placed, "country", "Chile")
    assert remove("home_one", placed).json()["ok"]
    assert scope_name not in home_accounts() and scope_name not in accounts_tab()
    assert client_call("POST", "/api/accounts-hidden", json={"label": scope_name, "hidden": False}).json()["ok"]
    assert scope_name in home_accounts() and scope_name in accounts_tab(), "Unhide brings it back"


def test_removing_one_of_two_similar_accounts_keeps_the_other(local):
    account(local, "Elf191 PE", MATE_EMAIL, "501")
    account(local, "Elf191 CO", MATE_EMAIL, "601")
    links.link("Elf191 PE", "country", "Chile")
    assert remove("home_one", "Elf191 PE").json()["ok"]
    assert "Elf191 PE" not in accounts_tab() | home_accounts()
    assert "Elf191 CO" in accounts_tab() and "Elf191 CO" in home_accounts()


# ── removals are sent as asked for, never inferred by the sync ──

PE = "Elf191 PE"
LONG = ("Elf191 - Person", "country", "Peru")


def two_of_one_number(local, hub_rows, *, first="Elf191", second=PE, second_row=None):
    account(local, first, MATE_EMAIL, "501", map_row=first)
    account(local, second, MATE_EMAIL, "601", map_row=second_row)
    links.links_path().unlink()
    return fake_hub(hub_rows)


def offline(http):
    return lambda method, *a: (503, {}, None) if method == "POST" else http(method, *a)


def test_put_back_elsewhere_under_the_longer_name_stays(local, monkeypatch):
    account(local, "Elf191", MATE_EMAIL, "501", map_row="Elf191")
    links.links_path().unlink()
    hub, http = fake_hub(["Elf191 - Person"])
    web_sync(monkeypatch, http)
    assert remove("home_one", "Elf191").json()["ok"]
    web_sync(monkeypatch, http, rounds=2)
    write(hub, LONG)
    for _ in range(5):
        web_sync(monkeypatch, http)
        assert active(hub) == ["Elf191 - Person"] and on_home() == {"Elf191 - Person"}


@pytest.mark.parametrize("order", [["Elf191", PE], [PE, "Elf191"]])
def test_removing_one_leaves_the_similar_account_placed(local, monkeypatch, order):
    hub, http = two_of_one_number(local, order)
    web_sync(monkeypatch, http)
    assert remove("home_one", "Elf191").json()["ok"]
    web_sync(monkeypatch, http, rounds=3)
    assert active(hub) == [PE] and on_home() == {PE}


@pytest.mark.parametrize("removed_first", [True, False])
def test_a_similar_account_placed_later_elsewhere_stays(local, monkeypatch, removed_first):
    hub, http = two_of_one_number(local, ["Elf191"])
    web_sync(monkeypatch, http)
    if removed_first:
        assert remove("home_one", "Elf191").json()["ok"]
        web_sync(monkeypatch, http)
    write(hub, (PE, "country", "Peru"))
    for _ in range(4):
        web_sync(monkeypatch, http)
        assert PE in active(hub)


def test_first_word_names_stay_apart(local, monkeypatch):
    hub, http = two_of_one_number(local, ["KLD", "KLD B90"], first="KLD", second="KLD B90")
    web_sync(monkeypatch, http)
    assert remove("home_one", "KLD").json()["ok"]
    web_sync(monkeypatch, http, rounds=3)
    assert active(hub) == ["KLD B90"]


@pytest.mark.parametrize("name", ["Elf191", "Elf191 - Person", "Elf191 CO"])
@pytest.mark.parametrize("country", ["Chile", "Peru"])
def test_put_back_here_before_the_removal_is_sent(local, monkeypatch, name, country):
    account(local, "Elf191", MATE_EMAIL, "501", map_row="Elf191")
    links.links_path().unlink()
    hub, http = fake_hub(["Elf191 - Person"])
    web_sync(monkeypatch, http)
    assert remove("home_one", "Elf191").json()["ok"]
    answer = client_call("POST", "/account-links",
                         json={"action": "link", "kind": "country", "value": country, "account": name})
    assert answer.json()["ok"], answer.text
    web_sync(monkeypatch, http, rounds=4)
    assert links.all_pairs("country") == [(name, country)]
    assert [row for row, removed in hub["links"].items() if not removed] == [(name, "country", country)]


def test_put_back_on_another_machine_before_the_removal_is_sent(local, monkeypatch):
    account(local, "Elf191", MATE_EMAIL, "501", map_row="Elf191")
    links.links_path().unlink()
    hub, http = fake_hub(["Elf191 - Person"])
    web_sync(monkeypatch, http)
    assert remove("home_one", "Elf191").json()["ok"]
    web_sync(monkeypatch, offline(http))
    write(hub, ("Elf191 - Person", "country", "Chile"))     # removed and added again there
    web_sync(monkeypatch, http, rounds=3)
    assert active(hub) == ["Elf191 - Person"] and on_home() == {"Elf191 - Person"}


def test_a_removal_waits_on_disk_until_the_hub_takes_it(local, monkeypatch):
    account(local, "Elf191", MATE_EMAIL, "501", map_row="Elf191")
    links.links_path().unlink()
    hub, http = fake_hub(["Elf191 - Person"])
    web_sync(monkeypatch, http)
    assert remove("home_one", "Elf191").json()["ok"]
    assert [r[:3] for r in user_settings.load_snapshot(EMAIL)["pending"]] == [["Elf191 - Person", "country", "Chile"]]
    web_sync(monkeypatch, offline(http), rounds=3)
    assert active(hub) == ["Elf191 - Person"] and not on_home()
    web_sync(monkeypatch, http, rounds=2)       # everything it needs is in the files: a restart changes nothing
    assert not active(hub) and not user_settings.load_snapshot(EMAIL)["pending"]


def test_a_removal_made_while_a_sync_is_running_is_not_lost(local, monkeypatch):
    account(local, "Elf191", MATE_EMAIL, "501", map_row="Elf191")
    links.links_path().unlink()
    hub, http = fake_hub(["Elf191 - Person"])
    web_sync(monkeypatch, http)
    write(hub, ("Elf191", "asset", "Page"))     # something to fetch, so the sync is really reading

    def meanwhile(method, url, headers, body):
        answer = http(method, url, headers, body)
        if method == "GET":
            assert remove("home_country", "Elf191").json()["ok"]      # another tab, while the answer travels
        return answer
    web_sync(monkeypatch, meanwhile)
    web_sync(monkeypatch, http, rounds=3)
    assert [row for row, removed in hub["links"].items() if not removed] == [("Elf191", "asset", "Page")]
    assert not links.all_pairs("country")


def test_state_of_an_older_version_still_loads(local, monkeypatch):
    account(local, "Elf191", MATE_EMAIL, "501", map_row="Elf191")
    links.links_path().unlink()
    hub, http = fake_hub(["Elf191 - Person"])
    web_sync(monkeypatch, http)
    path = user_settings._state_path()
    state = json.loads(path.read_text(encoding="utf-8"))
    etag = http("GET", "x/v1/my-settings", {"Authorization": "Bearer k"}, None)[1]["etag"]
    path.write_text(json.dumps({"email": EMAIL, "etag": etag, "hidden": state["hidden"], "links": state["links"]}),
                    encoding="utf-8")
    web_sync(monkeypatch, http)         # reads the Hub rows again instead of answering 304
    assert remove("home_one", "Elf191").json()["ok"]
    web_sync(monkeypatch, http, rounds=3)
    assert not active(hub) and not on_home()


def test_closing_a_country_sends_the_hubs_spelling(local, monkeypatch):
    account(local, "Elf191", MATE_EMAIL, "501", map_row="Elf191")
    links.links_path().unlink()
    hub, http = fake_hub(["Elf191 - Person"])
    web_sync(monkeypatch, http)
    answer = client_call("POST", "/account-links",
                         json={"action": "close", "kind": "country", "value": "Chile", "confirm": True})
    assert answer.json()["ok"], answer.text
    web_sync(monkeypatch, http, rounds=3)
    assert not active(hub) and not on_home()


@pytest.mark.parametrize("map_row", ["Elf191", None])
def test_unhide_sends_every_spelling_the_hub_holds(local, monkeypatch, map_row):
    account(local, "Elf191", MATE_EMAIL, "501", map_row=map_row)
    hub, http = fake_hub([])
    write(hub, "elf191", hidden=True)
    write(hub, "elf191 - person", hidden=True)
    web_sync(monkeypatch, http, rounds=2)
    assert "Elf191" not in home_accounts()
    assert client_call("POST", "/api/accounts-hidden", json={"label": "Elf191", "hidden": False}).json()["ok"]
    web_sync(monkeypatch, offline(http))
    web_sync(monkeypatch, http, rounds=4)
    assert not any(hub["hidden"].values()) and not hidden_accounts.load() and "Elf191" in home_accounts()


def test_hide_again_before_the_unhide_is_sent(local, monkeypatch):
    account(local, "Elf191", MATE_EMAIL, "501", map_row="Elf191")
    hub, http = fake_hub([])
    write(hub, "elf191", hidden=True)
    web_sync(monkeypatch, http)
    for value in (False, True):
        assert client_call("POST", "/api/accounts-hidden", json={"label": "Elf191", "hidden": value}).json()["ok"]
    web_sync(monkeypatch, http, rounds=3)
    assert hub["hidden"] == {"elf191": True} and hidden_accounts.load() == {"elf191"}


def test_the_long_name_leaves_with_its_row_also_beside_a_similar_account(local, monkeypatch):
    hub, http = two_of_one_number(local, ["Elf191 - Person"])
    web_sync(monkeypatch, http)
    assert remove("home_one", "Elf191").json()["ok"]
    web_sync(monkeypatch, http, rounds=3)
    assert not active(hub) and not on_home()
    assert client_call("POST", "/account-links",
                       json={"action": "link", "kind": "country", "value": "Peru", "account": PE}).json()["ok"]
    web_sync(monkeypatch, http, rounds=3)
    assert active(hub) == [PE] and on_home() == {PE}


def test_a_name_with_another_number_is_not_taken_along(local, monkeypatch):
    account(local, "KLD", MATE_EMAIL, "501", map_row="KLD")
    links.links_path().unlink()
    hub, http = fake_hub(["KLD", "KLD B90"])     # "KLD B90" is no longer in the scope here
    web_sync(monkeypatch, http)
    assert remove("home_one", "KLD").json()["ok"]
    web_sync(monkeypatch, http, rounds=3)
    assert active(hub) == ["KLD B90"]

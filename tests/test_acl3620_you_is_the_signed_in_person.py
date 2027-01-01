"""ACL-3620: on Desktop "You" in Company traffic is the signed-in person, not the name saved on the computer.

Two real sign-ins on one temporary computer; the Hub is the double of ACL-3603. Invented data only."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from config import signed_in
from src.analysis_agent import account_names, campaign_inventory as ci, cm_map, connection_settings
from src.web import account_buyer, account_contents as ac, buyer, cache, company_teams, company_traffic as ct
from src.web import goals, home_actions as ha, user_accounts as ua
from tests.test_acl3555_home_actions import adset
from tests.test_acl3603_accounts_follow_the_person import A, B, computer, hub, older_computer, sign_in  # noqa: F401
from tests.test_company_traffic import CODES, REAL_FOR_CM, ROWS, _stats

NAMES = {A: "Ann", B: "Bob"}
GOALS = {"Ann": 11.0, "Bob": 22.0}


@pytest.fixture
def two(hub, computer, monkeypatch):  # noqa: F811
    """A computer set up for Ann (MY_CM_NAME), where Ann and Bob sign in. Saved campaign lists are of the computer."""
    folder = computer()
    monkeypatch.setenv("MY_CM_NAME", "Ann")
    hub.give(A, "AccA", country="Mexico", profile_id="p-a")
    hub.give(B, "AccB", country="Kuwait", profile_id="p-b")
    plain = type(hub).__call__

    def answer(self, method, url, headers, body=None):
        who = ua._email_of(headers.get("Authorization", "").removeprefix("Bearer "))
        if url.endswith("/v1/company-teams"):
            return 200, {}, {"teams": [], "buyers": [{"match": company_teams._match(e), "name": n}
                                                     for e, n in NAMES.items()]}
        if url.endswith("/v1/company-accounts"):
            return 200, {}, {"accounts": []}
        status, head, data = plain(self, method, url, headers, body)
        if url.endswith("/v1/operational-scope"):
            data["actor"] = {"email": who, "role": "buyer"}
        return status, head, data
    monkeypatch.setattr(type(hub), "__call__", answer)
    company_teams.forget()
    ac.forget()
    monkeypatch.setattr(connection_settings, "account_email", lambda fetch=None: signed_in.signed_in())
    monkeypatch.setattr(cm_map, "load_cm_map", lambda path=None: dict(CODES))
    monkeypatch.setattr(cache, "loaded_statistics", lambda: _stats(ROWS))
    monkeypatch.setattr(cache, "cache_built_at", lambda: "2026-03-04T09:00:00")
    monkeypatch.setattr(goals, "for_cm", lambda cm, countries=None: [
        {"country": c, "cpa": GOALS[cm]} for c in ("Mexico", "Kuwait", "France") if cm in GOALS])
    saved = {name: SimpleNamespace(account=name, currency="USD", ads=[], campaigns=[{"id": "1"}],
                                   adsets=[adset(name=adsets, daily=4000)], finished_at_utc="", state="ok")
             for name, adsets in (("AccA", "set-1"), ("AccB", "set-2"))}
    monkeypatch.setattr(ci, "saved_accounts", lambda: list(saved))
    monkeypatch.setattr(ci, "get_snapshot", saved.get)
    return folder


def feed():
    status, data = ct.read("2026-03-01", "2026-03-31")
    assert status == 200, data
    return data


def seen(data):
    return ([b["name"] for b in data["buyers"] if b["me"]],
            sorted(r["adset"] for r in data["rows"] if r["mine"]),
            {r["adset"]: r.get("budget_day") for r in data["rows"] if r.get("budget_day") is not None})


ANN = (["Ann"], ["Unknown", "set-1"], {"set-1": 40.0})
BOB = (["Bob"], ["set-2", "set-3"], {"set-2": 40.0})


def test_you_follows_a_then_b_then_a(two):
    for email, expected in ((A, ANN), (B, BOB), (A, ANN)):
        sign_in(email)
        assert seen(feed()) == expected


def test_goals_and_buttons_follow_the_same_person(two):
    sign_in(A)
    sign_in(B)
    data = feed()
    assert {c["goal_cpa"] if "goal_cpa" in c else c["goal"] for c in data["countries"]} == {GOALS["Bob"]}
    status, answer = ha.target("Kuwait", "AccB", "set-2")
    assert status == 200 and answer["budget"]["amount"] == 40.0, answer
    status, answer = ha.target("Mexico", "AccA", "set-1")                  # Raise budget and Stop of Ann's campaign
    assert status == 403 and "budget" not in answer, answer


def test_the_next_person_sees_no_saved_list_of_an_account_he_does_not_have(two, monkeypatch):
    """The statistics can put a row of the second person on an account name only the first one has."""
    extra = {**ROWS[3], "ACCOUNT_ALIAS": "AccA", "ADSET_NAME": "set-1", "COUNTRY": "Mexico"}
    monkeypatch.setattr(cache, "loaded_statistics", lambda: _stats([*ROWS, extra]))
    sign_in(A)
    sign_in(B)
    data = feed()
    [row] = [r for r in data["rows"] if r["mine"] and r["account"] == "AccA"]
    assert row["budget_day"] is None
    status, answer = ha.target("Mexico", "AccA", "set-1")
    assert status == 200 and answer["ok"] is False and "budget" not in answer, answer
    status, opened = ac.read("AccA", "Bob", "Mexico", "2026-03-01", "2026-03-31")
    assert status == 200 and not [i for i in opened["adsets"] if i["id"]], opened["adsets"]


def test_logged_as_does_not_move_you(two):
    sign_in(A)
    sign_in(B)
    for name in ("Ann", "Cid"):
        buyer.set_selected_cm(name)
        assert buyer.get_selected_cm() == name
        assert seen(feed()) == BOB


def test_signed_out_keeps_the_name_of_the_computer(two):
    sign_in(B)
    ua._forget_key(blocked=True)
    assert not signed_in.signed_in() and buyer.viewer_cm() == "Ann"


def test_a_person_nobody_can_name_is_you_nowhere(two, monkeypatch):
    sign_in(A)
    monkeypatch.setitem(NAMES, B, "")
    sign_in(B)
    assert seen(feed()) == ([], [], {})


def test_the_page_names_the_signed_in_person_before_the_traffic_is_read(two):
    from src.web import app as web

    sign_in(A)
    sign_in(B)
    assert web._ct_own_accounts({"accounts_unavailable": True})["me"] == {"key": "bob", "name": "Bob"}
    assert web._own_accounts_view(None, None, "", "", "") == {}      # the map on screen is already his own


def test_the_second_person_who_signs_in_first_is_not_you_at_the_rows_of_the_computers_name(two):
    sign_in(B)                                    # Bob's files are the settings folder of the computer set up for Ann
    assert not signed_in.tag()
    assert seen(feed()) == BOB
    for adsets, account, country in (("set-1", "AccA", "Mexico"),):
        status, answer = ha.target(country, account, adsets)
        assert status == 403 and "budget" not in answer, answer
    sign_in(A)
    assert seen(feed()) == ANN
    sign_in(B)
    assert seen(feed()) == BOB


def test_the_first_to_sign_in_sees_no_saved_list_of_the_computers_name(two, monkeypatch):
    extra = {**ROWS[3], "ACCOUNT_ALIAS": "AccA", "ADSET_NAME": "set-1", "COUNTRY": "Mexico"}
    monkeypatch.setattr(cache, "loaded_statistics", lambda: _stats([*ROWS, extra]))
    sign_in(B)
    [row] = [r for r in feed()["rows"] if r["mine"] and r["account"] == "AccA"]
    assert row["budget_day"] is None


@pytest.mark.parametrize("hub_name", ["Ann", "Ann Example", ""])
@pytest.mark.parametrize("hub_down", [False, True])
def test_a_person_alone_on_the_own_computer_sees_everything_as_before(two, hub, monkeypatch,  # noqa: F811
                                                                      hub_name, hub_down):
    monkeypatch.setitem(NAMES, A, hub_name)
    monkeypatch.delitem(NAMES, B)
    hub.give(A, "AccB", country="Kuwait", profile_id="p-b2")     # both saved lists are of his own accounts
    sign_in(A)
    company_teams.forget()
    if not hub_down:
        assert seen(feed()) == ANN
    hub.down = hub_down
    assert buyer.viewer_cm() == "Ann"
    assert ct.saved_here() == ["AccA", "AccB"]


def test_the_first_to_sign_in_who_cannot_be_named_sees_no_saved_list_of_another_person(two, monkeypatch):
    monkeypatch.delitem(NAMES, A)
    monkeypatch.delitem(NAMES, B)                 # the Hub knows nobody, so the computer's name stands in
    sign_in(B)
    assert buyer.viewer_cm() == "Ann" and ct.saved_here() == ["AccB"]
    data = feed()
    assert [r["budget_day"] for r in data["rows"] if r["mine"]] == [None, None]
    status, answer = ha.target("Mexico", "AccA", "set-1")
    assert "budget" not in answer, answer


@pytest.mark.parametrize("typed", ["ann", "ANN"])
def test_goals_saved_under_the_computers_name_in_another_case_still_show(two, monkeypatch, typed):
    monkeypatch.setattr(goals, "for_cm", REAL_FOR_CM)
    monkeypatch.setenv("MY_CM_NAME", typed)
    goals.save(typed, [{"country": "Mexico", "cpa": 33}])
    sign_in(A)
    assert buyer.viewer_cm() == "Ann"             # the statistics spelling
    assert {c["goal"] for c in feed()["countries"] if c["name"] == "Mexico"} == {33.0}
    assert goals.has_stored("Ann")
    goals.upsert("Ann", {"country": "Mexico", "cpa": 44})
    assert goals.known_managers() == [typed] and goals.for_cm("Ann")[0]["cpa"] == 44


@pytest.mark.parametrize("signed_in_at_the_update", [True, False])
def test_an_upgraded_computer_does_not_show_the_goals_of_its_name_to_another_person(two, hub, monkeypatch,  # noqa: F811
                                                                                   signed_in_at_the_update):
    """The one-time move copies the goals stored under the computer's name into the next person's folder."""
    monkeypatch.setattr(goals, "for_cm", REAL_FOR_CM)
    older_computer(two, synced_by=A, key_of=B, rows=[{"account_name": "AccA"}])
    goals_file = two / "goals.json"
    goals_file.write_text('{"Ann": [{"country": "Kuwait", "cpa": 33}]}', encoding="utf-8")
    if signed_in_at_the_update:
        ua.sync()
    else:
        ua._forget_key(blocked=True)
        sign_in(B)
    assert signed_in.tag() and '"Ann"' in goals.goals_path().read_text(encoding="utf-8")   # the copy is there
    assert 33.0 not in {c["goal"] for c in feed()["countries"]}
    assert goals_file.is_file() and '"Ann"' in goals.goals_path().read_text(encoding="utf-8")


def test_an_account_the_second_person_added_under_his_own_name_is_his(two):
    sign_in(A)
    sign_in(B)
    assert account_buyer.is_visible("AccNew", "Ann", {"accnew": "Bob"})
    assert not account_buyer.is_visible("AccNew", "Ann", {"accnew": "Cid"})

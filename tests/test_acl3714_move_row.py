"""ACL-3714: moving an account changes only its own map row and countries, also beside a differently spaced name."""
from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from config import paths, signed_in
from src.web import builder_drafts
from src.web import account_links, account_move
from src.web import user_accounts as ua
from tests.profile_lease_fakes import fake_profile
from tests.test_acl3603_accounts_follow_the_person import (  # noqa: F401 - the Hub double and the computers
    A, B, computer, hub, older_computer, shown, sign_in)

EMAIL = "first@example.test"
COLUMNS = ["account_name", "ad_account_id", "profile_id", "proxy_host"]
P1, P2 = fake_profile("acl3714-first"), fake_profile("acl3714-second")
OWN, OTHER, THIRD = "Alpha 1", "Alpha  1", "Alpha   1"


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("META_AD_ACCOUNT_MAP_PATH", raising=False)
    monkeypatch.delenv("ACL_WEB_USER", raising=False)
    monkeypatch.setattr(paths, "AD_ACCOUNT_MAP_DEFAULT", "missing.csv")
    return tmp_path


def row(name, profile="", proxy=""):
    return {"account_name": name, "ad_account_id": "", "profile_id": profile, "proxy_host": proxy}


def put(*rows):
    with open(paths.get_ad_account_map_path(), "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def rows():
    with open(paths.get_ad_account_map_path(), encoding="utf-8-sig", newline="") as f:
        return {r["account_name"]: r for r in csv.DictReader(f)}


def countries():
    return sorted((x["account_name"], x["value"]) for x in account_links.load() if x["account_name"])


@pytest.mark.parametrize("other_first", [False, True])
def test_taking_out_an_account_keeps_the_similar_row_and_its_countries(folder, other_first):
    both = [row(OWN, P1), row(OTHER, P2, "other.example")]
    put(*(both[::-1] if other_first else both))
    account_links.link(OWN, "country", "Peru")
    account_links.link(OTHER, "country", "Chile")

    assert account_move._leave_out("me", [(row(OWN, P1), "Someone")]) == []

    assert rows() == {OTHER: row(OTHER, P2, "other.example")}
    assert countries() == [(OTHER, "Chile")]
    saved = json.loads((folder / account_move.LEFT_FILE).read_text("utf-8"))["entries"]
    assert [(e["row"]["account_name"], [x["value"] for x in e["links"]]) for e in saved] == [(OWN, ["Peru"])]


@pytest.mark.parametrize("label", [OWN.upper(), OTHER])
def test_taking_out_still_works_by_case_or_one_spaced_match(label):
    put(row(OWN, P1), row("Beta 2", P2))
    account_links.link(OWN, "country", "Peru")

    assert account_move._drop([row(label)], account_links.load()) == []

    assert list(rows()) == ["Beta 2"] and countries() == []


def test_two_similar_rows_without_an_exact_one_are_not_removed():
    put(row(OTHER, P1), row(THIRD, P2))
    account_links.link(OTHER, "country", "Peru")

    assert account_move._drop([row(OWN)], account_links.load()) == [OWN]

    assert list(rows()) == [OTHER, THIRD] and countries() == [(OTHER, "Peru")]


def test_an_incoming_account_is_written_into_its_own_row():
    put(row(OTHER, P2), row(OWN, P1))
    before = rows()[OTHER]

    assert account_move._write_rows(COLUMNS, [row(OWN, P1, "own.example")]) == []

    assert rows() == {OTHER: before, OWN: row(OWN, P1, "own.example")}


def test_an_incoming_account_does_not_fill_a_similar_account():
    put(row(OTHER, P2))

    assert account_move._write_rows(COLUMNS, [row(OWN, P1, "own.example")]) == []

    assert rows() == {OTHER: row(OTHER, P2), OWN: row(OWN, P1, "own.example")}


def test_one_spaced_match_of_the_same_connection_stays_one_row_and_repeats():
    put(row(OTHER, P1))

    for _again in range(2):
        assert account_move._write_rows(COLUMNS, [row(OWN, P1, "own.example")]) == []
        assert rows() == {OTHER: row(OTHER, P1, "own.example")}


def test_nothing_is_written_beside_two_similar_rows_and_the_move_says_so():
    put(row(OTHER), row(THIRD))

    assert account_move._write_rows(COLUMNS, [row(OWN, P1, "own.example")]) == [OWN]

    assert rows() == {OTHER: row(OTHER), THIRD: row(THIRD)}


def test_the_kept_data_of_an_account_is_its_own():
    put(row(OWN, P1), row(OTHER, P2))
    account_links.link(OWN, "country", "Peru")
    account_links.link(OTHER, "country", "Chile")
    signed_in.settle(paths.get_local_config_dir(), EMAIL)      # the copy made before the change

    _columns, kept = account_move._kept([OWN])

    assert kept[0]["row"]["profile_id"] == P1
    assert [x["value"] for x in kept[0]["links"]] == ["Peru"]


def test_a_removed_country_of_a_similar_account_stays():
    links = [{"account_name": n, "kind": "country", "value": "Peru"} for n in (OWN, OTHER)]

    assert account_move._still(links, [(OWN, "country", "Peru")]) == links[1:]
    assert account_move._still(links[:1], [(OTHER, "country", "Peru")]) == []


def test_signed_out_accounts_beside_similar_rows_are_said_and_not_removed(monkeypatch):
    put(row(OTHER, P1), row(THIRD, P2))
    signed_in.settle(paths.get_local_config_dir(), "zero@example.test")     # somebody else worked here first
    ua.queue_pending("", [row(OWN)])
    notes = []
    monkeypatch.setattr(ua, "add_notes", lambda _email, found: notes.extend(found))

    account_move.leave_signed_out(EMAIL, {"accounts": []})

    with signed_in.settings_folder():
        assert list(rows()) == [OTHER, THIRD]
    assert {"account_name": OWN, "reason": "similar_names"} in notes


# -- the whole move with two people -----------------------------------------------

MINE_A, MINE_B = OWN, OTHER
TWO = [{"account_name": MINE_A, "profile_id": P1, "proxy_host": "a.example"},
       {"account_name": MINE_B, "profile_id": P2, "proxy_host": "b.example"}]


def work_of_both(where):
    """Drafts, notes and landing links of both accounts, as the older version kept them."""
    forms = {f"pe|{n}": {"saved": 1} for n in (MINE_A, MINE_B)}
    (where / builder_drafts.path().name).write_text(json.dumps(
        {"docs": {"keep": {"saved_at": 1, "data": {"v": 4, "forms": forms}}}}), "utf-8")
    (where / "account_landings.json").write_text(json.dumps({n: [f"{n}-landing"] for n in (MINE_A, MINE_B)}), "utf-8")
    (where / "account_notes.json").write_text(json.dumps({"notes": {n: f"{n}-note" for n in (MINE_A, MINE_B)}}), "utf-8")


def seen(name, moved):
    """What the signed-in person got: rows, countries, drafts, landing links and notes. `moved` - what the computer
    kept was moved to them (the one-time change is for the people who worked on it), not only read from the Hub."""
    got = shown()
    assert list(got) == [name]
    assert got[name]["profile_id"] == (P1 if name == MINE_A else P2)
    assert got[name].get("proxy_host", "") in ("", "a.example" if name == MINE_A else "b.example")
    assert countries() in ([[(name, "Peru" if name == MINE_A else "Chile")]] if moved else [[]])
    if signed_in.label(paths.get_local_config_dir())["person"] == signed_in.person_id(ua._email_of(ua.load_key())):
        return                                               # their own folder keeps its files as they were
    here = Path(paths.person_dir())

    def kept(file, field=None) -> list:
        data = json.loads((here / file).read_text("utf-8")) if (here / file).is_file() else {}
        return list(data.get(field, {}) if field else data)

    own = [name] if moved else []
    assert list(((builder_drafts.load().get("keep") or {}).get("data") or {}).get("forms") or {}) == [
        f"pe|{n}" for n in own]
    assert kept("account_landings.json") == own and kept("account_notes.json", "notes") == own


@pytest.mark.parametrize("order", [(A, B), (B, A)])
def test_two_people_get_only_their_own_accounts_in_both_orders(hub, computer, order):
    where = computer()
    older_computer(where, synced_by=A, key_of=order[0], rows=TWO, links=((MINE_A, "Peru"), (MINE_B, "Chile")))
    work_of_both(where)
    hub.give(A, MINE_A, profile_id=P1)
    hub.give(B, MINE_B, profile_id=P2)
    expect = {A: MINE_A, B: MINE_B}

    ua.sync()
    seen(expect[order[0]], moved=True)
    # The person who was signed in at the update got the change; the owner of the folder always has it.
    for email in (order[1], order[0], order[1]):             # the second person, and both once more
        sign_in(email)
        seen(expect[email], moved=email == A or email == order[0])
    assert hub.names(A) == [MINE_A] and hub.names(B) == [MINE_B]
    assert hub.rows[A][MINE_A]["profile_id"] == P1 and hub.rows[B][MINE_B]["profile_id"] == P2


def test_the_other_account_in_the_own_folder_is_left_out_and_named(hub, computer):
    where = computer()
    older_computer(where, synced_by=A, key_of=A, rows=TWO)
    hub.give(A, MINE_A, profile_id=P1)
    hub.give(B, MINE_B, profile_id=P2)

    ua.sync()

    assert list(shown()) == [MINE_A]
    assert [(n["account_name"], n["reason"], n["like"]) for n in ua.take_attention(A)] == [
        (MINE_B, "not_moved", MINE_A)]
    saved = json.loads((where / account_move.LEFT_FILE).read_text("utf-8"))["entries"]
    assert [(e["row"]["account_name"], e["row"]["proxy_host"]) for e in saved] == [(MINE_B, "b.example")]


def test_two_unassigned_rows_are_not_claimed_and_are_named(hub, computer):
    where = computer()
    older_computer(where, synced_by=A, key_of=A, rows=[{"account_name": OTHER}, {"account_name": THIRD}])

    ua.sync()
    ua.sync()

    assert list(shown()) == [OTHER, THIRD] and hub.names(A) == []
    assert [(n["account_name"], n["reason"]) for n in ua.take_attention(A)] == [
        (OTHER, "similar_names"), (THIRD, "similar_names")]


def test_an_unclear_account_is_neither_given_nor_removed_and_is_named(hub, computer):
    where = computer()
    older_computer(where, synced_by=A, key_of=B, rows=[{"account_name": OTHER}, {"account_name": THIRD}])
    hub.give(B, OWN)

    ua.sync()

    assert hub.names(B) == [OWN] and OTHER not in shown() and THIRD not in shown()
    assert {(OTHER, "similar_names"), (THIRD, "similar_names")} <= {
        (n["account_name"], n["reason"]) for n in ua.take_attention(B)}
    assert list(rows_before(where)) == [OTHER, THIRD]


def rows_before(where):
    with open(where / "ad_account_map.csv", encoding="utf-8-sig", newline="") as f:
        return {r["account_name"]: r for r in csv.DictReader(f)}


# -- one row on the computer, a Hub account spelled differently --------------------

def only_a_row(hub, computer, local_profile, hub_profile, name=MINE_B):
    """A's computer has only A's row with A's work; B, whose Hub account is spelled `name`, signs in first."""
    where = computer()
    older_computer(where, synced_by=A, key_of=B, links=((MINE_A, "Peru"),),
                   rows=[{"account_name": MINE_A, "profile_id": local_profile, "proxy_host": "a.example"}])
    work_of_both(where)
    hub.give(B, name, **({"profile_id": hub_profile} if hub_profile else {}))
    ua.sync()
    return where


def landing_links():
    file = Path(paths.person_dir()) / "account_landings.json"
    return list(json.loads(file.read_text("utf-8"))) if file.is_file() else []


def draft_forms():
    return list(((builder_drafts.load().get("keep") or {}).get("data") or {}).get("forms") or {})


@pytest.mark.parametrize("local, listed", [(P1, P2), ("", P2), (P1, ""), ("", "")])
def test_a_spaced_name_without_the_same_connection_hands_over_nothing(hub, computer, local, listed):
    where = only_a_row(hub, computer, local, listed)

    for _again in range(2):
        got = shown()
        assert MINE_A not in got and got[MINE_B].get("proxy_host", "") == ""
        assert got[MINE_B]["profile_id"] == listed
        assert countries() == [] and draft_forms() == [] and landing_links() == []
        ua.sync()
    assert (MINE_A, "similar_names") in [(n["account_name"], n["reason"]) for n in ua.take_attention(B)]
    assert hub.names(B) == [MINE_B] and rows_before(where)[MINE_A]["proxy_host"] == "a.example"


@pytest.mark.parametrize("name, listed", [(MINE_B, P1), (MINE_A.upper(), P1), (MINE_A.upper(), "")])
def test_the_same_connection_or_another_letter_case_is_the_same_account(hub, computer, name, listed):
    only_a_row(hub, computer, P1, listed, name)

    assert any(r.get("proxy_host") == "a.example" for r in shown().values())
    assert [x["value"] for x in account_links.load() if x["account_name"]] == ["Peru"]
    assert f"pe|{MINE_A}" in draft_forms() and MINE_A in landing_links()

"""ACL-3714: moving an account changes only its own map row and countries, also beside a differently spaced name."""
from __future__ import annotations

import csv
import json

import pytest

from config import paths, signed_in
from src.web import account_links, account_move
from src.web import user_accounts as ua
from tests.profile_lease_fakes import fake_profile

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

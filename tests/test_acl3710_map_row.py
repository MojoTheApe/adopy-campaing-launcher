"""ACL-3710: data of the Hub goes only into the map row of its own account, also beside a differently spaced name."""
from __future__ import annotations

import csv

import pytest

from src.meta_campaign_agent.ad_account_map import load_ad_account_map, resolve_account_entry
from src.web import operational_auth, user_accounts
from tests.profile_lease_fakes import fake_profile

COLUMNS = ["account_name", "ad_account_id", "page_id", "page_name", "country", "multilogin_instance",
           "folder_id", "profile_id", "proxy_host"]
P1, P2 = fake_profile("acl3710-first"), fake_profile("acl3710-second")


def write_map(path, *rows):
    with open(path, "w", encoding="utf-8", newline="") as f:
        out = csv.DictWriter(f, COLUMNS, restval="")
        out.writeheader()
        out.writerows(rows)


def read_map(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return {r["account_name"]: r for r in csv.DictReader(f)}


def row(name, profile="", **more):
    return {"account_name": name, "profile_id": profile, **more}


@pytest.fixture
def merge(tmp_path):
    path = tmp_path / "map.csv"

    def run(rows, *accounts):
        write_map(path, *rows)
        got = user_accounts.merge_into_map(list(accounts), [], map_path=path)
        return got, read_map(path)
    return run


TWO = [row("Blue  Sky", P1, folder_id="one", multilogin_instance="A"), row("Blue Sky")]


@pytest.mark.parametrize("asked", ["Blue Sky", "Blue  Sky"])
def test_only_the_row_of_that_exact_name_changes(merge, asked):
    _got, rows = merge(TWO, row(asked, P2, folder_id="two", multilogin_instance="B"))
    assert (rows[asked]["profile_id"], rows[asked]["folder_id"], rows[asked]["multilogin_instance"]) == (P2, "two", "B")
    other = next(r for name, r in rows.items() if name != asked)
    assert other == {c: "" for c in COLUMNS} | TWO[0 if asked == "Blue Sky" else 1]
    assert len(rows) == 2


def test_the_exact_name_wins_over_a_row_that_differs_in_case(merge):
    _got, rows = merge([row("blue sky", P1), row("Blue Sky")], row("Blue Sky", P2))
    assert (rows["blue sky"]["profile_id"], rows["Blue Sky"]["profile_id"]) == (P1, P2)


def test_two_spaced_rows_and_no_exact_one_write_nothing(merge, tmp_path):
    got, rows = merge([row("Blue  Sky", P1), row("Blue   Sky")], row("Blue Sky", P2, folder_id="two"))
    # not ready: the check before opening a profile finds no row for this name
    assert resolve_account_entry(load_ad_account_map(tmp_path / "map.csv"), "Blue Sky") is None
    assert not got["changed"] and got["names"] == []
    assert [r["profile_id"] for r in rows.values()] == [P1, ""] and len(rows) == 2


@pytest.mark.parametrize("hub", ["Blue Sky", "BLUE  SKY", "blue sky"])
def test_one_row_of_another_spelling_is_still_the_account(merge, hub):
    got, rows = merge([row("Blue  Sky")], row(hub, P2))
    assert list(rows) == ["Blue  Sky"] and rows["Blue  Sky"]["profile_id"] == P2 and got["names"] == ["Blue  Sky"]


def test_a_second_account_of_the_hub_does_not_take_the_row_of_the_first(merge):
    _got, rows = merge([row("Blue  Sky", P1)], row("Blue Sky", P2), row("Blue  Sky", P1))
    assert {name: r["profile_id"] for name, r in rows.items()} == {"Blue  Sky": P1, "Blue Sky": P2}


def test_a_new_account_is_added_as_before(merge):
    _got, rows = merge([row("Blue Sky", P1)], row("Red Sky", P2))
    assert {name: r["profile_id"] for name, r in rows.items()} == {"Blue Sky": P1, "Red Sky": P2}


def test_a_slot_found_for_one_row_does_not_reach_the_other(tmp_path, monkeypatch):
    path = tmp_path / "map.csv"
    write_map(path, row("Blue  Sky", P1, folder_id="one", multilogin_instance="A"),
              row("Blue Sky", P2, folder_id="two"))
    monkeypatch.setattr("config.paths.get_ad_account_map_path", lambda: str(path))
    operational_auth._project_slots({P2: "B"})
    rows = read_map(path)
    assert [(r["profile_id"], r["multilogin_instance"]) for r in rows.values()] == [(P1, "A"), (P2, "B")]

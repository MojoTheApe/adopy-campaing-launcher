"""ACL-3062 task 1: the pure planner that pairs map rows of one account under an explicit name rule.

Names are synthetic (`KLD_BFM_901` = `FacebookMKTOBFM901` under config/account_name_rules.json).
"""
from __future__ import annotations

import socket

import pytest

from src.web import account_collapse as ac


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*_a, **_kw):
        raise AssertionError("ACL-3062 planner must not touch the network")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


def row(name, **cells):
    out = {"account_name": name, "ad_account_id": "", "profile_id": "", "folder_id": "",
           "multilogin_instance": "", "page_id": "", "country": "", "buyer": "",
           "tracking_link": "", "tracking_link_set": ""}
    out.update(cells)
    return out


def names(pairs):
    return [(p["keep"], p["drop"]) for p in pairs]


def reasons(skipped):
    return {tuple(s["names"]): s["reason"] for s in skipped}


def test_rule_equal_rows_same_act_are_one_pair():
    rows = [row("FacebookMKTOBFM901", ad_account_id="act_100000001"),
            row("KLD_BFM_901", ad_account_id="act_100000001", profile_id="p-901", folder_id="f-1")]
    pairs, skipped = ac.plan(rows)
    assert names(pairs) == [("KLD_BFM_901", "FacebookMKTOBFM901")]
    assert skipped == []


def test_act_written_without_prefix_is_the_same_act():
    rows = [row("FacebookMKTOBFM901", ad_account_id="100000001"),
            row("KLD_BFM_901", ad_account_id="act_100000001")]
    pairs, _ = ac.plan(rows)
    assert names(pairs) == [("KLD_BFM_901", "FacebookMKTOBFM901")]


def test_one_row_without_act_still_pairs():
    rows = [row("FacebookMKTOBFM901"), row("KLD_BFM_901", ad_account_id="act_100000001", profile_id="p-901")]
    pairs, _ = ac.plan(rows)
    assert names(pairs) == [("KLD_BFM_901", "FacebookMKTOBFM901")]


def test_kept_is_the_row_with_the_profile():
    rows = [row("FacebookMKTOBFM901", ad_account_id="act_100000001", profile_id="p-901"),
            row("KLD_BFM_901", ad_account_id="act_100000001")]
    pairs, _ = ac.plan(rows)
    assert names(pairs) == [("FacebookMKTOBFM901", "KLD_BFM_901")]


@pytest.mark.parametrize("profiles", [("", ""), ("p-901", "p-901")])
def test_no_or_same_profile_keeps_first_rule_prefix(profiles):
    rows = [row("FacebookMKTOBFM901", profile_id=profiles[0]), row("KLD_BFM_901", profile_id=profiles[1])]
    pairs, _ = ac.plan(rows)
    assert names(pairs) == [("KLD_BFM_901", "FacebookMKTOBFM901")]


@pytest.mark.parametrize("a, b, reason", [
    ({"ad_account_id": "act_100000001"}, {"ad_account_id": "act_100000002"}, "ad_account_id"),
    ({"profile_id": "p-901"}, {"profile_id": "p-902"}, "profile_id"),
    ({"buyer": "Buyer A"}, {"buyer": "Buyer B"}, "buyer"),
    ({"country": "Kuwait"}, {"country": "Chile"}, "country"),
    ({"page_id": "11"}, {"page_id": "12"}, "page_id"),
    ({"extra_col": "x"}, {"extra_col": "y"}, "extra_col"),
])
def test_different_cells_are_skipped(a, b, reason):
    rows = [row("FacebookMKTOBFM901", **a), row("KLD_BFM_901", **b)]
    pairs, skipped = ac.plan(rows)
    assert pairs == []
    got = reasons(skipped)[("FacebookMKTOBFM901", "KLD_BFM_901")]
    assert reason in got


def test_kw_and_kuwait_are_one_country_and_buyer_case_is_folded():
    rows = [row("FacebookMKTOBFM901", country="KW", buyer="buyer a"),
            row("KLD_BFM_901", country="Kuwait", buyer="Buyer A ")]
    pairs, skipped = ac.plan(rows)
    assert names(pairs) == [("KLD_BFM_901", "FacebookMKTOBFM901")] and skipped == []


def test_tracking_link_cleared_vs_set_is_a_conflict():
    rows = [row("FacebookMKTOBFM901", tracking_link="", tracking_link_set="1"),
            row("KLD_BFM_901", tracking_link="https://tkr.example.com/a")]
    pairs, skipped = ac.plan(rows)
    assert pairs == [] and "tracking_link" in reasons(skipped)[("FacebookMKTOBFM901", "KLD_BFM_901")]


def test_unconfigured_link_is_filled_from_the_other_row():
    rows = [row("FacebookMKTOBFM901", tracking_link="https://tkr.example.com/a", tracking_link_set="1"),
            row("KLD_BFM_901", profile_id="p-901")]
    pairs, _ = ac.plan(rows)
    merged = ac.merge(rows[1], rows[0])
    assert names(pairs) == [("KLD_BFM_901", "FacebookMKTOBFM901")]
    assert merged["tracking_link"] == "https://tkr.example.com/a" and merged["tracking_link_set"] == "1"


def test_three_rows_of_one_key_are_left():
    rows = [row("FacebookMKTOBFM901"), row("KLD_BFM_901"), row("facebookmktobfm901")]
    pairs, skipped = ac.plan(rows)
    assert pairs == [] and len(skipped) == 1 and "3" in skipped[0]["reason"]


def test_tail_named_rule_rows_are_left():
    rows = [row("FacebookMKTOBFM901 EC"), row("KLD_BFM_901")]
    pairs, skipped = ac.plan(rows)
    assert pairs == [] and "tail" in skipped[0]["reason"]


def test_names_without_rule_never_pair():
    rows = [row("Alpha 1"), row("alpha 1x"), row("KLD_F92"), row("KLD_F92b"), row("Doc 901")]
    assert ac.plan(rows) == ([], [])


def test_two_accounts_pair_independently_and_order_follows_the_map():
    rows = [row("KLD_BFM_902"), row("FacebookMKTOBFM901"), row("FacebookMKTOBFM902"), row("KLD_BFM_901")]
    pairs, _ = ac.plan(rows)
    assert names(pairs) == [("KLD_BFM_902", "FacebookMKTOBFM902"), ("KLD_BFM_901", "FacebookMKTOBFM901")]


def test_legacy_account_column_counts_as_the_name():
    rows = [{"account": "FacebookMKTOBFM901", "ad_account_id": "act_100000001"},
            {"account": "KLD_BFM_901", "ad_account_id": "act_100000001"}]
    assert names(ac.plan(rows)[0]) == [("KLD_BFM_901", "FacebookMKTOBFM901")]


def test_merged_row_fills_only_empty_cells_and_keeps_extra_columns():
    keep = row("KLD_BFM_901", ad_account_id="act_100000001", profile_id="p-901", folder_id="f-1",
               multilogin_instance="B", page_id="", country="Kuwait", extra_col="")
    drop = row("FacebookMKTOBFM901", ad_account_id="", profile_id="", folder_id="f-other",
               multilogin_instance="A", page_id="11", country="KW", extra_col="kept-extra")
    merged = ac.merge(keep, drop)
    assert merged["account_name"] == "KLD_BFM_901"
    assert merged["ad_account_id"] == "act_100000001" and merged["profile_id"] == "p-901"
    assert merged["folder_id"] == "f-1" and merged["multilogin_instance"] == "B"
    assert merged["page_id"] == "11" and merged["country"] == "Kuwait" and merged["extra_col"] == "kept-extra"
    assert keep["page_id"] == "", "merge never mutates its inputs"


def test_folder_and_instance_come_only_from_the_profile_row():
    keep = row("KLD_BFM_901", profile_id="p-901", folder_id="", multilogin_instance="")
    drop = row("FacebookMKTOBFM901", folder_id="f-other", multilogin_instance="B")
    merged = ac.merge(keep, drop)
    assert merged["folder_id"] == "" and merged["multilogin_instance"] == ""


def test_folder_of_the_profile_row_does_not_conflict_with_the_other_row():
    rows = [row("FacebookMKTOBFM901", folder_id="f-other", multilogin_instance="B"),
            row("KLD_BFM_901", profile_id="p-901", folder_id="f-1", multilogin_instance="A")]
    pairs, skipped = ac.plan(rows)
    assert names(pairs) == [("KLD_BFM_901", "FacebookMKTOBFM901")] and skipped == []

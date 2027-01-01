"""ACL-3582: joining two map rows of one account never moves it to another buyer."""
from __future__ import annotations

import csv

import pytest

from src.web import account_collapse as ac

HEAD = ["account_name", "ad_account_id", "profile_id", "buyer"]
OLD, KEPT = "FacebookMKTOBFM901", "KLD_BFM_901"


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("META_AD_ACCOUNT_MAP_PATH", str(tmp_path / "ad_account_map.csv"))
    monkeypatch.setenv("MY_CM_NAME", "Owner")
    return tmp_path


def _join(cfg, old_tag, kept_tag):
    path = cfg / "ad_account_map.csv"
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(HEAD)
        w.writerow([OLD, "act_100000001", "", old_tag])
        w.writerow([KEPT, "act_100000001", "p-901", kept_tag])
    out = ac.run_once(path)
    with open(path, encoding="utf-8-sig", newline="") as f:
        return out, [(r["account_name"], r["buyer"]) for r in csv.DictReader(f)]


@pytest.mark.parametrize("old_tag, kept_tag", [("1109", ""), ("", "1109"), ("1101", "1109"), ("1109", "Owner")])
def test_rows_of_two_buyers_stay_two_rows(cfg, old_tag, kept_tag):
    out, rows = _join(cfg, old_tag, kept_tag)

    assert rows == [(OLD, old_tag), (KEPT, kept_tag)]
    assert out["done"] == [] and "different buyer" in out["skipped"][0]["reason"]


def test_without_a_default_buyer_a_tagged_and_an_untagged_row_are_not_joined(cfg, monkeypatch):
    monkeypatch.delenv("MY_CM_NAME")

    assert len(_join(cfg, "1109", "")[1]) == 2


@pytest.mark.parametrize("old_tag, kept_tag, joined", [
    ("", "", ""),
    ("1109", "1109", "1109"),
    ("Owner", "", "Owner"),      # the default buyer written out is still the default buyer
    ("", "Owner", "Owner"),
])
def test_rows_of_one_buyer_join_as_before(cfg, old_tag, kept_tag, joined):
    out, rows = _join(cfg, old_tag, kept_tag)

    assert rows == [(KEPT, joined)] and out["skipped"] == []

"""ACL-3062: resume and edge cases of the collapse (coverage review gaps)."""
from __future__ import annotations

import json
import socket

import pytest

from src.web import account_collapse as ac
from tests.test_acl3062_collapse_migration import TWINS, cfg, read_map, snapshot, write_map  # noqa: F401

KEEP, DROP = "KLD_BFM_901", "FacebookMKTOBFM901"
PAIR = {"keep": KEEP, "drop": DROP}


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*_a, **_kw):
        raise AssertionError("ACL-3062 collapse must not touch the network")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


def _fail_once(monkeypatch, step):
    """The store step `step` is locked on the first run only."""
    state = {"failed": False}

    def flaky(pair):
        if not state["failed"]:
            state["failed"] = True
            raise ac.StoreBusy(f"{step.__name__} locked")
        return step(pair)

    monkeypatch.setattr(ac, "STORE_MOVES", tuple(flaky if m is step else m for m in ac.STORE_MOVES))


def _seed(cfg):
    (cfg / "account_notes.json").write_text(json.dumps({"notes": {DROP: "n"}, "countries": {}}), encoding="utf-8")
    (cfg / "hidden_accounts.json").write_text(json.dumps({"hidden": [DROP.lower(), KEEP.lower()]}), encoding="utf-8")
    (cfg / "account_links.csv").write_text(f"account_name,kind,value\n{DROP},country,KW\n", encoding="utf-8")
    (cfg / "builder_drafts.json").write_text(json.dumps({"docs": {"keep": {"saved_at": 1, "data": {
        "forms": {f"Kuwait|{DROP}": {"touched": 1, "campaigns": [{"id": "c1"}]}}}}}}), encoding="utf-8")
    (cfg / "account_spend.json").write_text(json.dumps({f"{DROP}|a|b": {"account": DROP}}), encoding="utf-8")
    (cfg / "account_landings.json").write_text(json.dumps({DROP: [{"id": 1, "url": "https://lp.example.com/a"}]}),
                                               encoding="utf-8")


def test_resume_keeps_the_hidden_flag_decided_before_the_moves(cfg, monkeypatch):
    from src.web import hidden_accounts

    write_map(cfg, TWINS)
    _seed(cfg)
    _fail_once(monkeypatch, ac._move_notes)
    with pytest.raises(ac.StoreBusy):
        ac.run_once()
    assert not hidden_accounts.is_hidden(DROP), "the hidden step already ran"
    assert ac.run_once()["done"] == [PAIR]
    assert hidden_accounts.is_hidden(KEEP), "both names were hidden: the joined account stays hidden"


def test_crash_in_the_middle_of_the_moves_resumes_to_the_same_files(cfg, monkeypatch, tmp_path_factory):
    write_map(cfg, TWINS)
    _seed(cfg)
    _fail_once(monkeypatch, ac._move_drafts)
    with pytest.raises(ac.StoreBusy):
        ac.run_once()
    assert len(read_map(cfg)) == 4
    journal = json.loads((cfg / "account_collapse.json").read_text(encoding="utf-8"))
    assert [p["state"] for p in journal["pairs"]] == ["moving"]
    ac.run_once()
    resumed = snapshot(cfg)

    other = tmp_path_factory.mktemp("clean")
    monkeypatch.setenv("ACL_CONFIG_DIR", str(other))
    monkeypatch.setenv("META_AD_ACCOUNT_MAP_PATH", str(other / "ad_account_map.csv"))
    write_map(other, TWINS)
    _seed(other)
    ac.run_once()
    clean = snapshot(other)
    skip = {"account_collapse.json", "builder_drafts.json"}          # time stamps differ between the two runs
    assert {k: v for k, v in resumed.items() if k not in skip} == {k: v for k, v in clean.items() if k not in skip}
    drafts = [json.loads(d.decode("utf-8"))["docs"]["keep"]["data"]["forms"] for d in
              (resumed["builder_drafts.json"], clean["builder_drafts.json"])]
    assert drafts[0] == drafts[1] == {f"Kuwait|{KEEP}": {"touched": 1, "campaigns": [{"id": "c1"}]}}


def test_second_run_with_every_store_changes_nothing(cfg):
    write_map(cfg, TWINS)
    _seed(cfg)
    ac.run_once()
    first = snapshot(cfg)
    ac.run_once()
    assert snapshot(cfg) == first


def test_pending_pair_whose_row_is_gone_is_skipped(cfg):
    write_map(cfg, [r for r in TWINS if r["account_name"] != DROP])
    (cfg / "account_collapse.json").write_text(json.dumps({"version": 1, "skipped": [], "pairs": [
        {**PAIR, "state": "pending"}]}), encoding="utf-8")
    before = (cfg / "ad_account_map.csv").read_bytes()
    out = ac.run_once()
    assert out["done"] == [] and out["skipped"][0]["reason"] == "a row is gone"
    assert (cfg / "ad_account_map.csv").read_bytes() == before


def test_moving_pair_without_the_kept_row_renames_the_dropped_row(cfg):
    write_map(cfg, [r for r in TWINS if r["account_name"] != KEEP])
    (cfg / "account_collapse.json").write_text(json.dumps({"version": 1, "skipped": [], "pairs": [
        {**PAIR, "state": "moving", "hidden": False}]}), encoding="utf-8")
    assert ac.run_once()["done"] == [PAIR]
    rows = read_map(cfg)
    assert [r["account_name"] for r in rows] == ["Alpha 1", KEEP, "Beta 2"]
    assert rows[1]["page_id"] == "11"

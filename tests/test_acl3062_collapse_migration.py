"""ACL-3062 task 2: the journaled collapse of rule-equal map rows on the machine files."""
from __future__ import annotations

import csv
import json
import os
import socket
from pathlib import Path

import pytest

from src.web import account_collapse as ac

HEAD = ["account_name", "ad_account_id", "profile_id", "folder_id", "page_id", "country", "buyer"]


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*_a, **_kw):
        raise AssertionError("ACL-3062 collapse must not touch the network")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


@pytest.fixture
def cfg(monkeypatch, tmp_path):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("META_AD_ACCOUNT_MAP_PATH", str(tmp_path / "ad_account_map.csv"))
    return tmp_path


def write_map(cfg: Path, rows, head=HEAD):
    with open(cfg / "ad_account_map.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=head, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({h: r.get(h, "") for h in head})


def read_map(cfg: Path):
    with open(cfg / "ad_account_map.csv", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


TWINS = [
    {"account_name": "Alpha 1", "ad_account_id": "act_100000009", "profile_id": "p-1"},
    {"account_name": "FacebookMKTOBFM901", "ad_account_id": "act_100000001", "page_id": "11"},
    {"account_name": "Beta 2", "ad_account_id": "act_100000008"},
    {"account_name": "KLD_BFM_901", "ad_account_id": "act_100000001", "profile_id": "p-901", "folder_id": "f-1"},
]


def snapshot(cfg: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(cfg.iterdir()) if p.is_file() and not p.name.endswith(".lock")}


def test_collapse_rewrites_map_once_and_keeps_other_rows(cfg):
    write_map(cfg, TWINS)
    out = ac.run_once()
    assert out["done"] == [{"keep": "KLD_BFM_901", "drop": "FacebookMKTOBFM901"}]
    rows = read_map(cfg)
    assert [r["account_name"] for r in rows] == ["Alpha 1", "Beta 2", "KLD_BFM_901"]
    kept = rows[2]
    assert (kept["ad_account_id"], kept["profile_id"], kept["folder_id"], kept["page_id"]) == \
        ("act_100000001", "p-901", "f-1", "11")
    assert rows[0] == {**{h: "" for h in HEAD}, **TWINS[0]}
    journal = json.loads((cfg / "account_collapse.json").read_text(encoding="utf-8"))
    assert [(p["keep"], p["drop"], p["state"]) for p in journal["pairs"]] == \
        [("KLD_BFM_901", "FacebookMKTOBFM901", "done")]


def test_backup_written_once_and_never_overwritten(cfg):
    write_map(cfg, TWINS)
    before = (cfg / "ad_account_map.csv").read_bytes()
    ac.run_once()
    backup = cfg / "ad_account_map.before-acl3062.csv"
    assert backup.read_bytes() == before
    write_map(cfg, read_map(cfg) + [{"account_name": "FacebookMKTOBFM902"}, {"account_name": "KLD_BFM_902"}])
    ac.run_once()
    assert backup.read_bytes() == before, "the first copy is never overwritten"
    assert [r["account_name"] for r in read_map(cfg)] == ["Alpha 1", "Beta 2", "KLD_BFM_901", "KLD_BFM_902"]


def test_backup_is_written_atomically(cfg, monkeypatch):
    from config import paths

    write_map(cfg, TWINS)
    seen = []
    real = paths._atomic_write
    monkeypatch.setattr(paths, "_atomic_write", lambda p, data: (seen.append(str(p)), real(p, data))[1])
    ac.run_once()
    assert any(s.endswith("ad_account_map.before-acl3062.csv") for s in seen), seen


def test_second_run_changes_nothing(cfg):
    write_map(cfg, TWINS)
    (cfg / "account_notes.json").write_text(json.dumps({"notes": {"FacebookMKTOBFM901": "n"}, "countries": {}}),
                                            encoding="utf-8")
    ac.run_once()
    first = snapshot(cfg)
    assert ac.run_once()["done"] == []
    assert snapshot(cfg) == first


def test_no_map_does_nothing(cfg):
    assert ac.run_once() == {"done": [], "skipped": []}
    assert list(cfg.iterdir()) == []


@pytest.mark.parametrize("damage", ["no_name_column", "bad_encoding", "extra_cells", "locked"])
def test_unreadable_map_writes_nothing(cfg, monkeypatch, damage, caplog):
    write_map(cfg, TWINS)
    (cfg / "account_notes.json").write_text(json.dumps({"notes": {"FacebookMKTOBFM901": "n"}, "countries": {}}),
                                            encoding="utf-8")
    path = cfg / "ad_account_map.csv"
    if damage == "no_name_column":
        path.write_text("name,ad_account_id\nKLD_BFM_901,act_1\nFacebookMKTOBFM901,act_1\n", encoding="utf-8")
    elif damage == "bad_encoding":
        path.write_bytes(path.read_bytes() + b"\xff\xfe\xfa,act_1\n")
    elif damage == "extra_cells":
        path.write_text(path.read_text(encoding="utf-8") + "Gamma,act_1,,,,,,surplus\n", encoding="utf-8")
    else:
        real_open = open

        def locked(file, *a, **kw):
            if Path(str(file)) == path:
                raise PermissionError(13, "in use by another program")
            return real_open(file, *a, **kw)

        monkeypatch.setattr("builtins.open", locked)
    before = snapshot(cfg)
    assert ac.run_once() == {"done": [], "skipped": []}
    if damage == "locked":
        monkeypatch.undo()
    assert snapshot(cfg) == before
    assert "account map not read" in caplog.text


def test_crash_after_side_stores_before_map_resumes(cfg, monkeypatch):
    write_map(cfg, TWINS)
    (cfg / "account_notes.json").write_text(json.dumps({"notes": {"FacebookMKTOBFM901": "n"}, "countries": {}}),
                                            encoding="utf-8")
    real = ac._rewrite_map
    calls = []

    def crash(*a):
        calls.append(1)
        raise OSError("power cut")

    monkeypatch.setattr(ac, "_rewrite_map", crash)
    with pytest.raises(OSError):
        ac.run_once()
    journal = json.loads((cfg / "account_collapse.json").read_text(encoding="utf-8"))
    assert [p["state"] for p in journal["pairs"]] == ["moving"]
    assert len(read_map(cfg)) == 4, "the map is rewritten last"
    notes = json.loads((cfg / "account_notes.json").read_text(encoding="utf-8"))["notes"]
    assert notes == {"KLD_BFM_901": "n"}
    monkeypatch.setattr(ac, "_rewrite_map", real)
    assert ac.run_once()["done"] == [{"keep": "KLD_BFM_901", "drop": "FacebookMKTOBFM901"}]
    resumed = snapshot(cfg)

    other = cfg / "clean"
    other.mkdir()
    monkeypatch.setenv("ACL_CONFIG_DIR", str(other))
    monkeypatch.setenv("META_AD_ACCOUNT_MAP_PATH", str(other / "ad_account_map.csv"))
    write_map(other, TWINS)
    (other / "account_notes.json").write_text(json.dumps({"notes": {"FacebookMKTOBFM901": "n"}, "countries": {}}),
                                              encoding="utf-8")
    ac.run_once()
    for name in ("ad_account_map.csv", "account_notes.json", "ad_account_map.before-acl3062.csv"):
        assert resumed[name] == (other / name).read_bytes(), name


def test_crash_after_map_before_journal_done_is_harmless(cfg, monkeypatch):
    write_map(cfg, TWINS)
    real = ac._save_journal
    saves = []

    def save(journal):
        saves.append(1)
        if len(saves) == 2:
            raise OSError("power cut")
        real(journal)

    monkeypatch.setattr(ac, "_save_journal", save)
    with pytest.raises(OSError):
        ac.run_once()
    monkeypatch.setattr(ac, "_save_journal", real)
    assert len(read_map(cfg)) == 3
    out = ac.run_once()
    assert out["done"] == [{"keep": "KLD_BFM_901", "drop": "FacebookMKTOBFM901"}]
    assert [r["account_name"] for r in read_map(cfg)] == ["Alpha 1", "Beta 2", "KLD_BFM_901"]


def test_corrupt_journal_is_moved_aside_and_replanned(cfg, caplog):
    write_map(cfg, TWINS)
    (cfg / "account_collapse.json").write_text("{not json", encoding="utf-8")
    assert ac.run_once()["done"] == [{"keep": "KLD_BFM_901", "drop": "FacebookMKTOBFM901"}]
    assert [p.name for p in cfg.glob("account_collapse.json.corrupt-*")]
    assert "journal was damaged" in caplog.text


def test_pair_conflicting_before_moves_is_skipped_untouched(cfg):
    write_map(cfg, TWINS)
    (cfg / "account_collapse.json").write_text(json.dumps({"version": 1, "skipped": [], "pairs": [
        {"keep": "KLD_BFM_901", "drop": "FacebookMKTOBFM901", "state": "pending"}]}), encoding="utf-8")
    rows = read_map(cfg)
    rows[1]["buyer"], rows[3]["buyer"] = "Buyer A", "Buyer B"     # the user moved one row meanwhile
    write_map(cfg, rows)
    (cfg / "account_notes.json").write_text(json.dumps({"notes": {"FacebookMKTOBFM901": "n"}, "countries": {}}),
                                            encoding="utf-8")
    before = snapshot(cfg)
    out = ac.run_once()
    assert out["done"] == [] and "different buyer" in out["skipped"][0]["reason"]
    after = snapshot(cfg)
    assert {k: v for k, v in after.items() if k != "account_collapse.json"} == \
        {k: v for k, v in before.items() if k != "account_collapse.json"}
    journal = json.loads(after["account_collapse.json"])
    assert journal["pairs"] == [] and journal["skipped"][0]["names"] == ["FacebookMKTOBFM901", "KLD_BFM_901"]


def test_moving_pair_is_always_finished(cfg):
    write_map(cfg, TWINS)
    (cfg / "account_notes.json").write_text(json.dumps({"notes": {"FacebookMKTOBFM901": "n"}, "countries": {}}),
                                            encoding="utf-8")
    (cfg / "rules.json").write_text("{broken", encoding="utf-8")     # a store check would refuse a new pair
    (cfg / "account_collapse.json").write_text(json.dumps({"version": 1, "skipped": [], "pairs": [
        {"keep": "KLD_BFM_901", "drop": "FacebookMKTOBFM901", "state": "moving", "hidden": False}]}),
        encoding="utf-8")
    assert ac.run_once()["done"] == [{"keep": "KLD_BFM_901", "drop": "FacebookMKTOBFM901"}]
    assert [r["account_name"] for r in read_map(cfg)] == ["Alpha 1", "Beta 2", "KLD_BFM_901"]


def test_moving_pair_whose_rows_now_disagree_is_left_as_two_rows(cfg, caplog):
    rows = [dict(r) for r in TWINS]
    rows[1]["buyer"], rows[3]["buyer"] = "Buyer A", "Buyer B"     # changed by hand after an interrupted start
    write_map(cfg, rows)
    (cfg / "account_notes.json").write_text(json.dumps({"notes": {"FacebookMKTOBFM901": "n"}, "countries": {}}),
                                            encoding="utf-8")
    (cfg / "account_collapse.json").write_text(json.dumps({"version": 1, "skipped": [], "pairs": [
        {"keep": "KLD_BFM_901", "drop": "FacebookMKTOBFM901", "state": "moving", "hidden": False}]}),
        encoding="utf-8")
    before = (cfg / "ad_account_map.csv").read_bytes()
    out = ac.run_once()
    assert out["done"] == [] and "different buyer" in out["skipped"][-1]["reason"]
    assert (cfg / "ad_account_map.csv").read_bytes() == before
    assert json.loads((cfg / "account_notes.json").read_text(encoding="utf-8"))["notes"] == {"KLD_BFM_901": "n"}
    assert json.loads((cfg / "account_collapse.json").read_text(encoding="utf-8"))["pairs"] == []
    assert "now have different buyer" in caplog.text


def test_skipped_pair_is_logged_once_and_planned_again_when_fixed(cfg, caplog):
    rows = [dict(r) for r in TWINS]
    rows[1]["buyer"], rows[3]["buyer"] = "Buyer A", "Buyer B"
    write_map(cfg, rows)
    ac.run_once()
    assert caplog.text.count("left as they are") == 1
    caplog.clear()
    ac.run_once()
    assert "left as they are" not in caplog.text
    rows[1]["buyer"] = "Buyer B"
    write_map(cfg, rows)
    assert ac.run_once()["done"] == [{"keep": "KLD_BFM_901", "drop": "FacebookMKTOBFM901"}]


def test_row_count_guard_aborts(cfg):
    # a dropped name listed twice: removing one row would leave the other, so nothing is written
    write_map(cfg, TWINS + [{"account_name": "FacebookMKTOBFM901", "ad_account_id": "act_100000001"}])
    (cfg / "account_collapse.json").write_text(json.dumps({"version": 1, "skipped": [], "pairs": [
        {"keep": "KLD_BFM_901", "drop": "FacebookMKTOBFM901", "state": "moving", "hidden": False}]}),
        encoding="utf-8")
    before = (cfg / "ad_account_map.csv").read_bytes()
    with pytest.raises(ac.MapUnreadable, match="row count"):
        ac.run_once()
    assert (cfg / "ad_account_map.csv").read_bytes() == before


def test_check_count_refuses_a_short_map():
    with pytest.raises(ac.MapUnreadable):
        ac._check_count(4, 1, [{}, {}])
    ac._check_count(4, 1, [{}, {}, {}])


def test_no_multilogin_no_meta_no_hub(cfg, monkeypatch):
    def boom(*_a, **_kw):
        raise AssertionError("must not be called")

    monkeypatch.setattr("src.web.user_accounts._urllib_http", boom)
    monkeypatch.setattr("src.analysis_agent.account_spend.read_ad_account", boom, raising=False)
    monkeypatch.setattr("src.web.bulk_ready.heal_rule_profiles", boom)
    write_map(cfg, TWINS)
    assert ac.run_once()["done"]


def _startup(monkeypatch, collapse=None):
    import asyncio

    from src.analysis_agent import account_refresh, campaign_inventory
    from src.web import app as web, bulk_ready, tracking_link_repair

    order: list = []

    class Queue:
        def start(self):
            order.append("refresh")

    async def heal(rows, _steps):
        order.append(("heal", [r["account_name"] for r in rows]))
        return []

    monkeypatch.setattr(tracking_link_repair, "run_once", lambda *a, **kw: order.append("repair"))
    if collapse is not None:
        monkeypatch.setattr(ac, "run_once", collapse)
    else:
        real = ac.run_once
        monkeypatch.setattr(ac, "run_once", lambda *a, **kw: (order.append("collapse"), real(*a, **kw))[1])
    monkeypatch.setattr(web, "_warm_control_paths", lambda: order.append("warm"))
    monkeypatch.setattr(campaign_inventory, "backend_ready", lambda: True)
    monkeypatch.setattr(account_refresh, "queue", lambda: Queue())
    monkeypatch.setattr(bulk_ready, "heal_rule_profiles", heal)
    monkeypatch.setattr(web, "_bulk_ready_steps", lambda: None)
    monkeypatch.setattr(web.threading, "Thread", lambda *a, **kw: type("T", (), {"start": lambda self: None})())

    async def run():
        await web._warm_on_startup()
        await asyncio.gather(*list(web._HEAL_TASKS))
    asyncio.run(run())
    return order


def test_startup_runs_collapse_before_heal(cfg, monkeypatch):
    write_map(cfg, TWINS)
    order = _startup(monkeypatch)
    assert order[:3] == ["repair", "collapse", "warm"]
    assert order.index("collapse") < order.index("refresh")
    assert order[-1] == ("heal", ["Alpha 1", "Beta 2", "KLD_BFM_901"]), "the heal sees the joined map"


def test_startup_survives_collapse_exception(cfg, monkeypatch, caplog):
    def boom():
        raise RuntimeError("collapse broke")

    write_map(cfg, TWINS)
    order = _startup(monkeypatch, boom)
    assert "warm" in order and "refresh" in order and order[-1][0] == "heal"
    assert "ACL-3062: rule-equal map rows were not joined" in caplog.text

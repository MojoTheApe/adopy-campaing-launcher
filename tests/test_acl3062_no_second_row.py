"""ACL-3062 task 4: hub sync, bulk-add readiness and the startup heal never create or fill a second row."""
from __future__ import annotations

import asyncio
import csv
import json
import socket
from pathlib import Path

import pytest

HEAD = ["account_name", "ad_account_id", "page_id", "profile_id", "folder_id", "multilogin_instance", "country"]
KEEP, DROP = "KLD_BFM_901", "FacebookMKTOBFM901"


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*_a, **_kw):
        raise AssertionError("ACL-3062 tests must not touch the network")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


@pytest.fixture
def cfg(monkeypatch, tmp_path):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("META_AD_ACCOUNT_MAP_PATH", str(tmp_path / "ad_account_map.csv"))
    return tmp_path


def write_map(cfg: Path, rows):
    with open(cfg / "ad_account_map.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=HEAD, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({h: r.get(h, "") for h in HEAD})


def read_map(cfg: Path):
    with open(cfg / "ad_account_map.csv", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def hidden(cfg: Path) -> list[str]:
    p = cfg / "hidden_accounts.json"
    return json.loads(p.read_text(encoding="utf-8"))["hidden"] if p.exists() else []


# -- hub sync (merge_into_map, S6) --

def test_hub_name_under_other_prefix_updates_existing_row(cfg):
    from src.web import user_accounts

    write_map(cfg, [{"account_name": KEEP, "ad_account_id": "act_100000001", "profile_id": "p-901"}])
    out = user_accounts.merge_into_map([{"account_name": DROP, "ad_account_id": "act_100000001", "page_id": "11"}],
                                       [])
    rows = read_map(cfg)
    assert [r["account_name"] for r in rows] == [KEEP]
    assert rows[0]["page_id"] == "11" and rows[0]["profile_id"] == "p-901"
    assert out["names"] == [KEEP]


def test_hub_removed_under_other_prefix_hides_row(cfg):
    from src.web import user_accounts

    write_map(cfg, [{"account_name": KEEP, "ad_account_id": "act_100000001"}])
    out = user_accounts.merge_into_map([{"account_name": DROP, "removed_at": "2026-12-10"}], [DROP])
    assert out["hidden"] == [KEEP] and hidden(cfg) == [KEEP.lower()]
    assert len(read_map(cfg)) == 1


def test_hub_removed_drop_name_hides_kept_row_after_collapse(cfg):
    from src.web import account_collapse, user_accounts

    write_map(cfg, [{"account_name": DROP, "ad_account_id": "act_100000001"},
                    {"account_name": KEEP, "ad_account_id": "act_100000001", "profile_id": "p-901"}])
    (cfg / "server_accounts.json").write_text(json.dumps({"names": [DROP], "etag": "e"}), encoding="utf-8")
    assert account_collapse.run_once()["done"]
    state = user_accounts.load_state()
    assert state["names"] == [KEEP]
    out = user_accounts.merge_into_map([{"account_name": DROP, "removed_at": "2026-12-10"}], state["names"])
    assert out["hidden"] == [KEEP] and [r["account_name"] for r in read_map(cfg)] == [KEEP]


def test_hub_different_act_does_not_overwrite_rule_row(cfg, caplog):
    from src.web import user_accounts

    write_map(cfg, [{"account_name": KEEP, "ad_account_id": "act_100000001", "profile_id": "p-901"}])
    before = (cfg / "ad_account_map.csv").read_bytes()
    out = user_accounts.merge_into_map([{"account_name": DROP, "ad_account_id": "act_100000002"}], [])
    assert (cfg / "ad_account_map.csv").read_bytes() == before
    assert out["changed"] is False and out["names"] == []
    assert "names another ad account or profile" in caplog.text


def test_hub_own_name_keeps_server_wins(cfg):
    from src.web import user_accounts

    write_map(cfg, [{"account_name": KEEP, "ad_account_id": "act_100000001"}])
    user_accounts.merge_into_map([{"account_name": KEEP, "ad_account_id": "act_100000002"}], [])
    assert read_map(cfg)[0]["ad_account_id"] == "act_100000002", "exact name: unchanged ACL-2899 behaviour"


def test_hub_two_rule_equal_rows_without_own_row_appends_nothing_and_reports(cfg, caplog):
    from src.web import user_accounts

    # two tailed rows of one account (left alone by the join): the hub's workbook name matches both
    write_map(cfg, [{"account_name": "KLD_BFM_901 EC", "ad_account_id": "act_100000001"},
                    {"account_name": "KLD_BFM_901 SV", "ad_account_id": "act_100000001"}])
    before = (cfg / "ad_account_map.csv").read_bytes()
    out = user_accounts.merge_into_map([{"account_name": DROP, "ad_account_id": "act_100000001"}], [])
    assert (cfg / "ad_account_map.csv").read_bytes() == before
    assert out["changed"] is False and out["names"] == []
    assert "matches more than one map row" in caplog.text


def test_hub_name_without_rule_twin_is_still_added(cfg):
    from src.web import user_accounts

    write_map(cfg, [{"account_name": KEEP, "ad_account_id": "act_100000001"}])
    user_accounts.merge_into_map([{"account_name": "FacebookMKTOBFM902", "ad_account_id": "act_100000002"}], [])
    assert [r["account_name"] for r in read_map(cfg)] == [KEEP, "FacebookMKTOBFM902"]


# -- settings pull (S7) --

def test_settings_pull_of_dropped_name_lands_under_kept(cfg):
    from src.web import account_links, hidden_accounts, user_settings

    write_map(cfg, [{"account_name": KEEP, "ad_account_id": "act_100000001"}])
    remote = {"hidden": [{"account_name": DROP, "hidden": True}],
              "links": [{"account_name": DROP, "kind": "country", "value": "Kuwait"}]}
    calls = []

    def http(method, url, headers, body):
        calls.append(method)
        return 200, {"etag": "e1"}, remote

    out = user_settings.sync(http, "key", "user@example.com")
    assert out["status"] == "updated" and calls == ["GET"], "nothing pushed back under the other name"
    assert hidden_accounts.is_hidden(KEEP) and not hidden_accounts.is_hidden(DROP)
    assert [(r["account_name"], r["value"]) for r in account_links.load()] == [(KEEP, "Kuwait")]
    assert DROP in out["touched"]


# -- bulk add readiness --

def test_ready_for_workbook_name_reads_the_existing_row(cfg):
    from src.web import app as web

    write_map(cfg, [{"account_name": KEEP, "ad_account_id": "act_100000001", "profile_id": "p-901"}])
    row = web._bulk_ready_row(DROP)
    assert row is not None and row["account_name"] == KEEP
    assert web._bulk_ready_row("FacebookMKTOBFM902") is None


def test_ready_prefers_the_exact_row(cfg):
    from src.web import app as web

    write_map(cfg, [{"account_name": KEEP, "profile_id": "p-901"}, {"account_name": DROP}])
    assert web._bulk_ready_row(DROP)["account_name"] == DROP


# -- startup heal --

def test_heal_does_not_fill_second_row(cfg):
    from src.web import bulk_ready

    calls = []

    class Steps:
        def search(self, prefix):
            return [{"name": KEEP, "profile_id": "p-901", "folder_id": "f", "instance": "A"},
                    {"name": "KLD_BFM_903", "profile_id": "p-903", "folder_id": "f", "instance": "A"}], ""

        async def patch(self, name, fields):
            calls.append((name, fields["profile_id"]))
            return True, ""

    rows = [{"account_name": DROP, "profile_id": ""}, {"account_name": KEEP, "profile_id": ""},
            {"account_name": "FacebookMKTOBFM903", "profile_id": ""}]
    linked = asyncio.run(bulk_ready.heal_rule_profiles(rows, Steps()))
    assert calls == [("FacebookMKTOBFM903", "p-903")], "the heal still works for a single row"
    assert linked == {"FacebookMKTOBFM903": "p-903"}


def test_hub_different_profile_does_not_overwrite_rule_row(cfg):
    from src.web import user_accounts

    write_map(cfg, [{"account_name": KEEP, "ad_account_id": "act_100000001", "profile_id": "p-901"}])
    before = (cfg / "ad_account_map.csv").read_bytes()
    user_accounts.merge_into_map([{"account_name": DROP, "profile_id": "p-902", "page_id": "11"}], [])
    assert (cfg / "ad_account_map.csv").read_bytes() == before


def test_hub_act_without_prefix_is_the_same_act(cfg):
    from src.web import user_accounts

    write_map(cfg, [{"account_name": KEEP, "ad_account_id": "act_100000001"}])
    user_accounts.merge_into_map([{"account_name": DROP, "ad_account_id": "100000001", "page_id": "11"}], [])
    rows = read_map(cfg)
    assert [r["account_name"] for r in rows] == [KEEP] and rows[0]["page_id"] == "11"


def test_hub_removed_under_the_kept_name_hides_when_state_has_the_other(cfg):
    from src.web import user_accounts

    write_map(cfg, [{"account_name": KEEP, "ad_account_id": "act_100000001"}])
    out = user_accounts.merge_into_map([{"account_name": KEEP, "removed_at": "2026-12-10"}], [DROP])
    assert out["hidden"] == [KEEP], "the hub assigned the account under its other name: still ours"


def test_ready_with_two_tailed_rows_does_not_guess(cfg):
    from src.web import app as web

    write_map(cfg, [{"account_name": "KLD_BFM_901 EC"}, {"account_name": "KLD_BFM_901 SV"}])
    assert web._bulk_ready_row(DROP) is None


def test_settings_push_remove_names_the_hubs_row(cfg):
    from src.web import user_settings

    write_map(cfg, [{"account_name": KEEP, "ad_account_id": "act_100000001"}])
    # last sync: the link was on both sides; since then it was removed here
    user_settings._save_snapshot("user@example.com", [], [user_settings._link_key(KEEP, "country", "Kuwait")], "")
    remote = {"hidden": [], "links": [{"account_name": DROP, "kind": "country", "value": "Kuwait"}]}
    posted = []

    def http(method, url, headers, body):
        if method == "POST":
            posted.append(json.loads(body))
        return 200, {}, remote

    user_settings.sync(http, "key", "user@example.com")
    assert posted == [{"hidden": [], "links": [
        {"account_name": DROP, "kind": "country", "value": "Kuwait", "removed": True}]}]


def test_hub_removed_account_kept_under_its_other_name_is_not_hidden(cfg):
    from src.web import user_accounts

    write_map(cfg, [{"account_name": KEEP, "ad_account_id": "act_100000001"}])
    out = user_accounts.merge_into_map([{"account_name": KEEP, "removed_at": "2026-12-10"}], [DROP], keep=[DROP])
    assert out["hidden"] == [], "the buyer keeps the account under its workbook name"


def test_hub_removed_under_the_other_name_while_the_map_name_is_kept_is_not_hidden(cfg):
    """The buyer re-added the map name; the hub lists the account as removed under its workbook name."""
    from src.web import user_accounts

    write_map(cfg, [{"account_name": KEEP, "ad_account_id": "act_100000001"}])
    out = user_accounts.merge_into_map([{"account_name": DROP, "removed_at": "2026-12-10"}], [DROP], keep=[KEEP])
    assert out["hidden"] == [], "kept under the map row's own name"

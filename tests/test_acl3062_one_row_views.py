"""ACL-3062 task 5: the Accounts tab and Home list one row per account."""
from __future__ import annotations

import asyncio
import csv
import socket
from pathlib import Path

import httpx
import pandas as pd
import pytest

from src.web import account_links as links
from src.web import app as web_app

BUYER = "Buyer One"
HEAD = ["account_name", "ad_account_id", "profile_id", "folder_id", "multilogin_instance", "country"]
KEEP, DROP = "KLD_BFM_901", "FacebookMKTOBFM901"


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    real = socket.create_connection

    def refuse(address, *a, **kw):
        if address and str(address[0]) in ("127.0.0.1", "localhost"):
            return real(address, *a, **kw)
        raise AssertionError("ACL-3062 tests must not touch the network")

    monkeypatch.setattr(socket, "create_connection", refuse)


def write_map(path: Path, rows):
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=HEAD, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({h: r.get(h, "") for h in HEAD})


@pytest.fixture
def machine(monkeypatch, tmp_path):
    map_csv = tmp_path / "ad_account_map.csv"
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("META_AD_ACCOUNT_MAP_PATH", str(map_csv))
    monkeypatch.setattr(web_app, "get_ad_account_map_path", lambda: str(map_csv))
    monkeypatch.setattr(links, "get_ad_account_map_path", lambda: str(map_csv))
    monkeypatch.setattr(links, "get_local_config_dir", lambda: str(tmp_path))
    monkeypatch.setattr("src.web.buyer.get_selected_cm", lambda: BUYER)
    monkeypatch.setenv("MY_CM_NAME", BUYER)
    monkeypatch.setattr("src.fb_ads_rpa.mlx_profiles.open_profiles_detailed", lambda: [])
    state = {"sheet": [], "df": pd.DataFrame([{"Account Alias": DROP, "CM": BUYER, "Country": "Kuwait"}])}
    monkeypatch.setattr("src.analysis_agent.gsheet_accounts.fetch_account_rows", lambda *a, **k: state["sheet"])
    monkeypatch.setattr(web_app, "get_cached_report", lambda *a, **k: ({}, state["df"], []))
    state["map"] = map_csv
    return state


def overview() -> dict:
    async def go():
        transport = httpx.ASGITransport(app=web_app.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as c:
            return (await c.get("/api/accounts-overview")).json()
    return asyncio.run(go())


def labels(data) -> list[str]:
    assert data["ok"], data
    return [a["label"] for a in data["accounts"]]


def test_sheet_label_and_its_rule_row_are_one_entry(machine):
    write_map(machine["map"], [{"account_name": KEEP, "ad_account_id": "act_100000001", "profile_id": "p-901"}])
    machine["sheet"] = [{"account_label": DROP, "account_status": "Active"}]
    data = overview()
    assert labels(data) == [DROP]
    entry = data["accounts"][0]
    assert entry["ad_account_id"] == "act_100000001" and entry["profile_id"] == "p-901"
    assert not entry.get("local_only")


def test_substring_match_does_not_hide_map_row(machine):
    write_map(machine["map"], [{"account_name": "Alpha 12", "ad_account_id": "act_100000003"}])
    machine["sheet"] = [{"account_label": "Alpha 1", "account_status": "Active"}]
    assert sorted(labels(overview())) == ["Alpha 1", "Alpha 12"]


def test_conflicting_pair_still_shows_both(machine):
    write_map(machine["map"], [{"account_name": KEEP, "ad_account_id": "act_100000001"},
                               {"account_name": DROP, "ad_account_id": "act_100000002"}])
    machine["sheet"] = [{"account_label": DROP, "account_status": "Active"}]
    assert sorted(labels(overview())) == [DROP, KEEP], "a pair the join left alone is not hidden"


def test_a_sheet_only_name_is_not_listed_as_own(machine):
    write_map(machine["map"], [{"account_name": "Gamma 7", "ad_account_id": "act_100000004"}])
    machine["sheet"] = [{"account_label": "Delta 8", "account_status": "Active"}]
    assert sorted(labels(overview())) == ["Gamma 7"], "a sheet-only name is offered under Add"


def test_home_available_omits_rule_equal_of_placed(machine):
    from src.web import available_accounts as avail

    got = avail.split_available([DROP, "FacebookMKTOBFM902", "Other 1"], connected=[], placed=[KEEP],
                                activity=None)
    assert [r["account"] for r in got["shown"]] == ["FacebookMKTOBFM902", "Other 1"]


def test_home_shows_one_row_after_collapse(machine):
    from src.web import account_collapse, account_notes

    write_map(machine["map"], [{"account_name": DROP, "ad_account_id": "act_100000001"},
                               {"account_name": KEEP, "ad_account_id": "act_100000001", "profile_id": "p-901"}])
    links.link(DROP, "country", "Kuwait", buyer=BUYER)
    links.link(KEEP, "country", "Chile", buyer=BUYER)
    account_notes.set_note(DROP, "pay on Monday")
    assert account_collapse.run_once()["done"] == [{"keep": KEEP, "drop": DROP}]
    report = {"my_cm": BUYER, "countries": [{"country": "Kuwait", "account_rows": []},
                                            {"country": "Chile", "account_rows": []}]}
    view = web_app._build_account_map_view(report, machine["df"])
    placed = {(c["country"], r["account"]) for c in view["countries"] for r in c.get("rows", [])}
    assert placed == {("Kuwait", KEEP), ("Chile", KEEP)}, placed
    assert DROP not in [r["account"] for r in view["available"]]
    assert view["notes"] == {KEEP: "pay on Monday"}
    assert account_notes.get(KEEP) == "pay on Monday"


# -- map patch on a pair the join left alone (nit) --

def test_patch_on_skipped_pair_without_own_row_409(machine, monkeypatch):
    from fastapi.testclient import TestClient

    write_map(machine["map"], [{"account_name": "KLD_BFM_901 EC", "ad_account_id": "act_100000001"},
                               {"account_name": "KLD_BFM_901 SV", "ad_account_id": "act_100000001"}])
    before = machine["map"].read_bytes()
    client = TestClient(web_app.app, base_url="http://127.0.0.1:9090")
    r = client.post("/account-map-patch", json={"account_name": DROP, "ad_account_id": "100000001",
                                                 "profile_id": "p-901", "folder_id": "f1"})
    assert r.status_code == 409, r.text
    assert "KLD_BFM_901 EC" in r.json()["error"] and machine["map"].read_bytes() == before

"""ACL-3075: `FacebookMKTOBFMnnn` and `KLD_BFM_nnn` are one Facebook account.

The machine map held a full row for `KLD_BFM_034`, while the Ecuador builder listed the
account as `FacebookMKTOBFM034` and showed "Account not in ad_account_map.csv".
"""
from __future__ import annotations

import csv
import re

import pytest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src.analysis_agent.account_names import account_key, rule_split  # noqa: E402
from src.meta_campaign_agent.ad_account_map import (  # noqa: E402
    alias_conflict, load_ad_account_map, map_name_for, resolve_account_entry)

FIELDS = ["account_name", "ad_account_id", "profile_id", "folder_id", "tracking_link"]


def _map(tmp_path, rows):
    path = tmp_path / "ad_account_map.csv"
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in FIELDS})
    return path


def test_the_rule_joins_both_names_in_both_directions():
    assert account_key("FacebookMKTOBFM034") == account_key("KLD_BFM_034")
    assert account_key("kld_bfm_034") == account_key("FACEBOOKMKTOBFM034 EC")
    # the number is the identity: leading zeros kept, another number is another account
    assert account_key("KLD_BFM_034") != account_key("FacebookMKTOBFM34")
    assert account_key("KLD_BFM_034") != account_key("FacebookMKTOBFM035")
    # the BFL rule is a different series
    assert account_key("KLD_BFM_034") != account_key("KLD_BFL_034")
    assert rule_split("FacebookDoc659") is None


def test_a_label_without_its_own_row_uses_the_other_name(tmp_path):
    amap = load_ad_account_map(_map(tmp_path, [
        {"account_name": "KLD_BFM_034", "ad_account_id": "act_134", "profile_id": "p34",
         "tracking_link": "https://t.example/a"},
        {"account_name": "FacebookDoc659", "ad_account_id": "act_1"},
    ]))
    for label in ("FacebookMKTOBFM034", "facebookmktobfm034", "KLD_BFM_034"):
        entry = amap.get(label)
        assert entry is not None and entry.ad_account_id == "act_134"
        assert label in amap and amap[label].profile_id == "p34"
        assert resolve_account_entry(amap, label).tracking_link == "https://t.example/a"
    assert map_name_for(amap, "FacebookMKTOBFM034") == "KLD_BFM_034"
    # listed once: iteration stays the map's own rows
    assert sorted(amap) == ["FacebookDoc659", "KLD_BFM_034"] and len(amap) == 2
    assert "FacebookMKTOBFM035" not in amap and amap.get("FacebookMKTOBFM035") is None
    assert resolve_account_entry(amap, "FacebookMKTOBFM035") is None


def test_own_row_wins_and_a_disagreement_is_reported(tmp_path):
    rows = [{"account_name": "FacebookMKTOBFM021", "ad_account_id": "act_121"},
            {"account_name": "KLD_BFM_021", "ad_account_id": "act_121"}]
    amap = load_ad_account_map(_map(tmp_path, rows))
    assert map_name_for(amap, "KLD_BFM_021") == "KLD_BFM_021"
    assert alias_conflict(amap, "FacebookMKTOBFM021") == ""
    rows[1]["ad_account_id"] = "act_999"
    amap = load_ad_account_map(_map(tmp_path, rows))
    assert amap["KLD_BFM_021"].ad_account_id == "act_999"  # own row, not silently the other one
    msg = alias_conflict(amap, "FacebookMKTOBFM021")
    assert "act_999" in msg and "act_121" in msg
    assert alias_conflict(amap, "FacebookDoc659") == ""


def test_two_rule_equal_rows_without_an_own_row_are_not_guessed(tmp_path):
    amap = load_ad_account_map(_map(tmp_path, [
        {"account_name": "KLD_BFM_034", "ad_account_id": "act_1"},
        {"account_name": "kld_bfm_034 old", "ad_account_id": "act_2"},
    ]))
    assert map_name_for(amap, "FacebookMKTOBFM034") == ""
    assert amap.get("FacebookMKTOBFM034") is None


def test_a_tracking_link_saved_on_one_name_is_read_on_the_other(tmp_path, monkeypatch):
    from src.web import app as web_app

    path = _map(tmp_path, [{"account_name": "KLD_BFM_034", "ad_account_id": "act_1"}])
    monkeypatch.setattr(web_app, "get_ad_account_map_path", lambda: str(path))
    assert web_app._save_link_to_machine_map("FacebookMKTOBFM034", "https://t.example/new") is True
    with path.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert [r["account_name"] for r in rows] == ["KLD_BFM_034"]  # no second row
    assert load_ad_account_map(path).get("FacebookMKTOBFM034").tracking_link == "https://t.example/new"


def test_landings_and_domain_follow_the_other_name(tmp_path, monkeypatch):
    from src.web import account_landings

    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    assert account_landings.set_domain("KLD_BFM_034", "domain-one.com")["ok"]
    assert account_landings.get_domain("FacebookMKTOBFM034") == "domain-one.com"
    account_landings.add_landing("KLD_BFM_034", {"id": 7, "url": "https://lp.example/a"})
    assert [r["id"] for r in account_landings.get_landings("FacebookMKTOBFM034")] == [7]
    # a change under the other name lands in the same entry, not a second one
    account_landings.add_landing("FacebookMKTOBFM034", {"id": 8, "url": "https://lp.example/b"})
    assert account_landings.set_domain("FacebookMKTOBFM034", "domain-two.com")["ok"]
    import json
    assert list(json.loads((tmp_path / "account_landings.json").read_text(encoding="utf-8"))) == ["KLD_BFM_034"]
    assert json.loads((tmp_path / "account_domains.json").read_text(encoding="utf-8")) == {
        "KLD_BFM_034": "domain-two.com"}
    # an unrelated account keeps its own entry
    assert account_landings.get_domain("FacebookDoc659") == ""


def test_one_builder_card_per_account_per_country():
    from src.web import app as web_app

    key = web_app._builder_dedupe_key
    assert key("FacebookMKTOBFM034") == key("KLD_BFM_034") == key("kld_bfm_034")
    assert key("FacebookMKTOBFM034") != key("FacebookMKTOBFM035")
    # names outside the rules dedupe by case only, as before
    assert key("FacebookDQ365 EC") != key("FacebookDQ365")
    assert key("FacebookDoc659") == key("facebookdoc659")


def test_card_reads_the_other_name_and_reports_a_disagreement(tmp_path, monkeypatch):
    from src.web import app as web_app

    path = _map(tmp_path, [
        {"account_name": "KLD_BFM_034", "ad_account_id": "act_134", "profile_id": "p34"},
        {"account_name": "FacebookMKTOBFM021", "ad_account_id": "act_1", "profile_id": "p21"},
        {"account_name": "KLD_BFM_021", "ad_account_id": "act_2", "profile_id": "p21"},
    ])
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(web_app, "get_ad_account_map_path", lambda: str(path))
    monkeypatch.setattr(web_app, "_get_upload_ref_cached", lambda: {})
    pf = web_app._build_account_preflight(["FacebookMKTOBFM034", "FacebookMKTOBFM021"])
    assert pf["FacebookMKTOBFM034"]["missing_map_fields"] == []
    assert pf["FacebookMKTOBFM034"]["has_map_entry"] is True
    assert pf["FacebookMKTOBFM034"]["alias_conflict"] == ""
    assert "act_1" in pf["FacebookMKTOBFM021"]["alias_conflict"]


def test_saving_the_account_under_the_other_name_updates_its_row(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from src.web import app as web_app

    path = _map(tmp_path, [{"account_name": "KLD_BFM_034", "ad_account_id": "act_1234567890123456",
                            "profile_id": "p34", "folder_id": "f1"}])
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(web_app, "get_ad_account_map_path", lambda: str(path))
    client = TestClient(web_app.app, base_url="http://127.0.0.1:9090")
    r = client.post("/account-map-patch", json={"account_name": "FacebookMKTOBFM034", "profile_id": "p34b",
                                                 "ad_account_id": "1234567890123456", "folder_id": "f1"})
    assert r.status_code == 200 and r.json()["ok"], r.text
    with path.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert [row["account_name"] for row in rows] == ["KLD_BFM_034"]
    assert rows[0]["profile_id"] == "p34b"


def test_a_disagreement_is_reported_for_a_label_with_a_tail(tmp_path):
    """Review P1: the card of `FacebookMKTOBFM021 EC` (country/asset tail) shows the conflict too."""
    amap = load_ad_account_map(_map(tmp_path, [
        {"account_name": "KLD_BFM_021", "ad_account_id": "act_121"},
        {"account_name": "FacebookMKTOBFM021", "ad_account_id": "act_999"},
    ]))
    for label in ("KLD_BFM_021", "FacebookMKTOBFM021", "KLD_BFM_021 Saudi", "FacebookMKTOBFM021 SA",
                  "FacebookMKTOBFM021 EC Ait"):
        msg = alias_conflict(amap, label)
        assert "act_121" in msg and "act_999" in msg, label
    assert "one account" in alias_conflict(amap, "FacebookMKTOBFM021 EC")
    assert alias_conflict(amap, "FacebookMKTOBFM022 EC") == ""


def test_builder_lists_the_account_once_when_linked_under_the_other_name(tmp_path, monkeypatch):
    """Review P3/4: end to end through the country links, both directions."""
    from src.web import account_links
    from src.web.app import _add_linked_accounts_to_builder

    monkeypatch.setattr(account_links, "get_local_config_dir", lambda: str(tmp_path))
    monkeypatch.setattr(account_links, "seed_from_account_map", lambda: 0)
    account_links.link("KLD_BFM_034", "country", "Ecuador")
    account_links.link("FacebookMKTOBFM035", "country", "Ecuador")
    report = {"countries": [{"country": "Ecuador",
                             "open_recs": {"FacebookMKTOBFM034": [], "KLD_BFM_035": []}}]}
    assert _add_linked_accounts_to_builder(report) == 0
    assert sorted(report["countries"][0]["open_recs"]) == ["FacebookMKTOBFM034", "KLD_BFM_035"]
    account_links.link("KLD_BFM_036", "country", "Ecuador")
    assert _add_linked_accounts_to_builder(report) == 1


def test_a_hold_on_the_profile_is_seen_under_both_names(tmp_path, monkeypatch):
    """Review P3/5: holds are keyed by the physical profile of the resolved row."""
    from src.analysis_agent import account_spend

    path = _map(tmp_path, [{"account_name": "KLD_BFM_034", "ad_account_id": "act_134",
                            "profile_id": "6ba7b810-9dad-11d1-80b4-00c04fd430c8"}])
    monkeypatch.setattr(account_spend.paths, "get_ad_account_map_path", lambda: str(path))
    assert account_spend._profile_key("FacebookMKTOBFM034") == account_spend._profile_key("KLD_BFM_034")


def test_two_rule_equal_rows_without_an_own_row_are_never_written(tmp_path, monkeypatch):
    """Review P3/6: ambiguous — the tracking link is refused and the map stays as it was."""
    from src.web import app as web_app

    path = _map(tmp_path, [{"account_name": "KLD_BFM_034", "ad_account_id": "act_134"},
                           {"account_name": "kld_bfm_034 old", "ad_account_id": "act_135"}])
    before = path.read_bytes()
    monkeypatch.setattr(web_app, "get_ad_account_map_path", lambda: str(path))
    assert web_app._save_link_to_machine_map("FacebookMKTOBFM034", "https://t.example/new") is False
    assert path.read_bytes() == before


# ── P2 (owner: «Только предупреждение»): a conflict warns and names the row used; only an
#    ambiguous account (no own row, two rule-equal rows with different ad accounts) stops ──

_CONFLICT = [{"account_name": "KLD_BFM_021", "ad_account_id": "act_1234567890", "profile_id": "p21"},
             {"account_name": "FacebookMKTOBFM021", "ad_account_id": "act_1234567890123456", "profile_id": "p21"}]
_AMBIGUOUS = [{"account_name": "KLD_BFM_021", "ad_account_id": "act_1234567890", "profile_id": "p21"},
              {"account_name": "kld_bfm_021 old", "ad_account_id": "act_1234567890123456", "profile_id": "p21"}]


def _use_map(monkeypatch, path):
    import config.paths as cp

    monkeypatch.setattr(cp, "get_ad_account_map_path", lambda: str(path))


@pytest.mark.parametrize("label, used", [("FacebookMKTOBFM021", "FacebookMKTOBFM021 act_1234567890123456"),
                                         ("KLD_BFM_021", "KLD_BFM_021 act_1234567890"),
                                         ("FacebookMKTOBFM021 EC", "FacebookMKTOBFM021 act_1234567890123456")])
def test_check_plan_warns_and_names_the_row_it_publishes_with(tmp_path, monkeypatch, label, used):
    from src.web import publish_api

    _use_map(monkeypatch, _map(tmp_path, _CONFLICT))
    status, detail = publish_api._account_map_conflict(label)
    assert status == "warning"
    assert re.search(r"act_1234567890[^0-9]", detail) and "act_1234567890123456" in detail
    assert f"Publishing uses {used}" in detail
    # the check goes on (drafts are built), it is not stopped
    monkeypatch.setattr(publish_api, "build_drafts",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("went on")))
    out = publish_api.check_plan([{"name": "c1"}], account_label=label, country="Ecuador")
    assert "went on" in out["error"] and out.get("account_audit") is None
    # every campaign row carries the same warning on the account_identity row (fresh and cached rows alike)
    rows = [{"campaign_name": "c1", "audit": [{"rule": "account_identity", "status": "ok", "detail": "", "ads": []},
                                              {"rule": "page_ok", "status": "ok", "detail": "", "ads": []}]},
            {"campaign_name": "c2", "error": "draft error"}]
    marked = publish_api._with_identity(rows, (status, detail))
    got = {v["rule"]: v for v in marked[0]["audit"]}
    assert got["account_identity"] == {"rule": "account_identity", "status": "warning", "detail": detail, "ads": []}
    assert got["page_ok"]["status"] == "ok" and rows[0]["audit"][0]["status"] == "ok"  # copies, not in place
    from src.fb_api import preflight_rules as pf
    assert not pf.blocks(marked[0]["audit"])  # a warning never stops Publish


@pytest.mark.parametrize("label", ["FacebookMKTOBFM021", "FacebookMKTOBFM021 EC"])
def test_check_plan_stops_only_an_ambiguous_account(tmp_path, monkeypatch, label):
    from src.analysis_agent import account_spend
    from src.web import publish_api

    _use_map(monkeypatch, _map(tmp_path, _AMBIGUOUS))
    monkeypatch.setattr(publish_api, "build_drafts", lambda *a, **k: pytest.fail("no drafts when ambiguous"))
    monkeypatch.setattr(account_spend, "serialized_browser",
                        lambda **k: pytest.fail("the profile must not be opened"))
    out = publish_api.check_plan([{"name": "c1"}], account_label=label, country="Ecuador")
    assert out["error_kind"] == "account" and out["results"] == []
    audit = out["account_audit"]
    assert audit["rule"] == "account_identity" and audit["status"] == "error"
    assert "act_1234567890123456" in audit["detail"] and "cannot tell" in audit["detail"]
    cached = publish_api.cached_plan([{"name": "c1"}], account_label=label, country="Ecuador")
    assert cached["account_audit"] == audit and cached["error_kind"] == "account"
    # no conflict, no verdict
    _use_map(monkeypatch, _map(tmp_path, _CONFLICT[:1]))
    assert publish_api._account_map_conflict(label) == ("", "")


def test_check_plan_rule_is_in_the_shared_table():
    from src.fb_api import preflight_rules as pf

    rule = next(r for r in pf.RULES if r["id"] == "account_identity")
    assert rule["severity"] == pf.ERROR and rule["side"] == "server" and rule["applies"] == "always"
    assert pf.JSON_PATH.read_text(encoding="utf-8") == pf.export_json()
    page = (Path(__file__).resolve().parent.parent / "src/web/templates/report.html").read_text(encoding="utf-8")
    # the account verdict lands on its own rule row, not always on account_active
    assert "server[opts.accountAudit.rule || 'account_active'] = opts.accountAudit" in page


def _patch_client(tmp_path, monkeypatch, rows):
    from fastapi.testclient import TestClient
    from src.web import app as web_app

    path = _map(tmp_path, rows)
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(web_app, "get_ad_account_map_path", lambda: str(path))
    return path, TestClient(web_app.app, base_url="http://127.0.0.1:9090")


def _rows(path):
    with path.open(encoding="utf-8-sig", newline="") as fh:
        return {r["account_name"]: r for r in csv.DictReader(fh)}


@pytest.mark.parametrize("label", ["FacebookMKTOBFM021", "FacebookMKTOBFM021 EC"])
def test_map_patch_writes_the_row_of_the_label_and_leaves_the_other(tmp_path, monkeypatch, label):
    path, client = _patch_client(tmp_path, monkeypatch, _CONFLICT)
    r = client.post("/account-map-patch", json={"account_name": label, "ad_account_id": "1234567890",
                                                 "profile_id": "p21b", "folder_id": "f1"})
    assert r.status_code == 200 and r.json()["ok"], r.text
    rows = _rows(path)
    assert sorted(rows) == ["FacebookMKTOBFM021", "KLD_BFM_021"]
    assert rows["FacebookMKTOBFM021"]["profile_id"] == "p21b"
    assert rows["FacebookMKTOBFM021"]["ad_account_id"] == "act_1234567890"
    assert rows["KLD_BFM_021"]["profile_id"] == "p21"


@pytest.mark.parametrize("label", ["FacebookMKTOBFM034", "FacebookMKTOBFM034 EC"])
def test_map_patch_through_the_other_name_saves_with_a_warning(tmp_path, monkeypatch, label):
    path, client = _patch_client(tmp_path, monkeypatch, [
        {"account_name": "KLD_BFM_034", "ad_account_id": "act_1234567890", "profile_id": "p34", "folder_id": "f1"}])
    r = client.post("/account-map-patch", json={"account_name": label, "ad_account_id": "1234567890123456",
                                                 "profile_id": "p34", "folder_id": "f1"})
    assert r.status_code == 200 and r.json()["ok"], r.text
    warning = r.json()["warning"]
    assert "KLD_BFM_034" in warning and "act_1234567890123456" in warning
    assert re.search(r"act_1234567890[^0-9]", warning)
    rows = _rows(path)
    assert list(rows) == ["KLD_BFM_034"] and rows["KLD_BFM_034"]["ad_account_id"] == "act_1234567890123456"


@pytest.mark.parametrize("label", ["FacebookMKTOBFM021", "FacebookMKTOBFM021 EC"])
def test_map_patch_refuses_only_when_it_cannot_choose_the_row(tmp_path, monkeypatch, label):
    path, client = _patch_client(tmp_path, monkeypatch, _AMBIGUOUS)
    before = path.read_bytes()
    r = client.post("/account-map-patch", json={"account_name": label, "ad_account_id": "1234567890",
                                                 "profile_id": "p21", "folder_id": "f1"})
    assert r.status_code == 409, r.text
    err = r.json()["error"]
    assert "KLD_BFM_021" in err and "kld_bfm_021 old" in err and "act_1234567890123456" in err
    assert path.read_bytes() == before

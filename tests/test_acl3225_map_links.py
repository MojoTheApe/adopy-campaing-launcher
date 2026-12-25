"""ACL-3225 (T4): the machine map keeps a tracking link per country; legacy single-link rows read as before.

Made-up accounts and example domains; the map is a temp CSV, the workbook a dict.
"""
from __future__ import annotations

import csv
import json
import logging
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from src.meta_campaign_agent import ad_account_map

from src.meta_campaign_agent.ad_account_map import (link_for_country, load_ad_account_map,
                                                    parse_tracking_links)
from src.upload_agent import build_upload_excel as bue
from src.web import app as web_app

FIELDS = ["account_name", "ad_account_id", "profile_id", "pixel_id", "domain", "tracking_link", "tracking_link_set"]
LEGACY = "https://legacy.example/click?fb=1"
MX_LINK = "https://mx.example/click"
DE_LINK = "https://de.example/click"
Q = "?utm_campaign={{campaign.name}}"


def _map(tmp_path, rows, fields=FIELDS):
    path = tmp_path / "ad_account_map.csv"
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fields})
    return path


def _rows(path):
    with path.open(encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


@pytest.fixture
def mapped(tmp_path, monkeypatch):
    path = _map(tmp_path, [{"account_name": "Acct One", "ad_account_id": "act_1", "profile_id": "p1",
                            "pixel_id": "px1", "tracking_link": LEGACY},
                           {"account_name": "Acct Two", "ad_account_id": "act_2", "profile_id": "p2"}])
    monkeypatch.setenv("META_AD_ACCOUNT_MAP_PATH", str(path))
    monkeypatch.setattr(web_app, "get_ad_account_map_path", lambda: str(path))
    monkeypatch.setattr(web_app, "_get_upload_ref_cached", lambda: {})
    return path


def _client():
    return TestClient(web_app.app, base_url="http://127.0.0.1:9090")


# ── storage ───────────────────────────────────────────────────────────────────────────────────


def test_country_save_keeps_the_legacy_link_and_other_countries(mapped):
    assert web_app._save_link_to_machine_map("Acct One", MX_LINK, country="Mexico") is True
    assert web_app._save_link_to_machine_map("Acct One", DE_LINK, country="DE") is True
    row = _rows(mapped)[0]
    assert row["tracking_link"] == LEGACY and row["tracking_link_set"] == ""
    assert json.loads(row["tracking_links"]) == {"DE": DE_LINK, "MX": MX_LINK}
    assert _rows(mapped)[1]["tracking_links"] == ""
    entry = load_ad_account_map(mapped)["Acct One"]
    assert entry.tracking_link == LEGACY
    assert link_for_country(entry, "mexico") == MX_LINK and link_for_country(entry, "DE") == DE_LINK
    assert link_for_country(entry, "Chile") == LEGACY and link_for_country(entry, None) == LEGACY


def test_save_without_country_is_the_old_save(mapped):
    assert web_app._save_link_to_machine_map("Acct One", MX_LINK) is True
    row = _rows(mapped)[0]
    assert row["tracking_link"] == MX_LINK and row["tracking_link_set"] == "1" and "tracking_links" not in row


def test_unreadable_country_cell_is_never_overwritten(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(ad_account_map, "_UNREADABLE_LOGGED", set())
    path = _map(tmp_path, [{"account_name": "Acct One", "ad_account_id": "act_1", "tracking_link": LEGACY,
                            "tracking_links": "{broken"}], FIELDS + ["tracking_links"])
    monkeypatch.setattr(web_app, "get_ad_account_map_path", lambda: str(path))
    with pytest.raises(web_app.CountryLinksUnreadable):
        web_app._save_link_to_machine_map("Acct One", MX_LINK, country="MX")
    assert _rows(path)[0]["tracking_links"] == "{broken"
    with caplog.at_level(logging.WARNING):
        entry = load_ad_account_map(path)["Acct One"]
    assert entry.tracking_links == {} and entry.tracking_link == LEGACY and entry.tracking_links_unreadable
    assert "cannot be read" in caplog.text and "{broken" not in caplog.text


@pytest.mark.parametrize("cell, parsed", [
    ("", {}), (None, {}), ('{"MX": " https://mx.example/a "}', {"MX": "https://mx.example/a"}),
    ("[]", None), ('{"MX": 1}', None), ("nope", None),
])
def test_parse_tracking_links(cell, parsed):
    assert parse_tracking_links(cell) == parsed


def test_entry_stays_hashable_and_equal_by_legacy_fields(mapped):
    before = load_ad_account_map(mapped)["Acct One"]
    web_app._save_link_to_machine_map("Acct One", MX_LINK, country="MX")
    entry = load_ad_account_map(mapped)["Acct One"]
    assert entry.tracking_links == {"MX": MX_LINK} and before.tracking_links == {}
    assert entry == before and hash(entry) == hash(before)


# ── readers ───────────────────────────────────────────────────────────────────────────────────


WORKBOOK = {"accounts": {"Acct One": {"pixel": "wbpx", "domain": None, "link": "https://wb.example/x"},
                         "Book Only": {"pixel": "wbpx2", "domain": None, "link": "https://wb.example/only"}}}


def test_get_account_info_reads_the_country_link(mapped):
    web_app._save_link_to_machine_map("Acct One", MX_LINK, country="MX")
    assert bue.get_account_info(WORKBOOK, "Acct One", country="Mexico")["link"] == MX_LINK
    assert bue.get_account_info(WORKBOOK, "Acct One", country="Germany")["link"] == LEGACY
    assert bue.get_account_info(WORKBOOK, "Acct One")["link"] == LEGACY
    # workbook-only account (D4): one link for every country
    assert bue.get_account_info(WORKBOOK, "Book Only", country="Mexico")["link"] == "https://wb.example/only"


def test_cleared_country_link_does_not_fall_back(mapped):
    web_app._save_link_to_machine_map("Acct One", "", country="MX")
    assert bue.get_account_info(WORKBOOK, "Acct One", country="MX")["link"] is None
    assert bue.get_account_info(WORKBOOK, "Acct One", country="DE")["link"] == LEGACY


def test_build_sheets_uses_the_link_of_each_row_country(mapped):
    web_app._save_link_to_machine_map("Acct One", MX_LINK, country="MX")
    ref = {**WORKBOOK, "template_headers": [(0, "Link"), (1, "Countries")]}
    combos = [{"account": "Acct One", "country": "MX"}, {"account": "Acct One", "country": "DE"},
              {"account": "Acct One", "country": "Mexico"}]
    rows = bue.build_sheets(ref, {"Acct One": combos})["Acct One"]
    assert [r["Link"] for r in rows] == [MX_LINK, LEGACY, MX_LINK]


def test_validate_plan_rows_checks_the_country_link(mapped, monkeypatch):
    from src.campaign_bridge import validation

    monkeypatch.setattr(validation, "resolve_account_sheet_name", lambda ref, label: label)
    web_app._save_link_to_machine_map("Acct One", "", country="MX")  # cleared for MX only
    mx = validation.validate_plan_rows(WORKBOOK, [], account_label="Acct One", country="MX")
    de = validation.validate_plan_rows(WORKBOOK, [], account_label="Acct One", country="DE")
    rows_mx = validation.validate_plan_rows(WORKBOOK, [], account_label="Acct One")
    assert any("link" in e.lower() for e in mx)
    assert not any("link" in e.lower() for e in de)
    assert rows_mx == de  # no country: the account link, as before


def test_validate_plan_rows_takes_the_country_from_the_rows(mapped, monkeypatch):
    from src.campaign_bridge import validation

    monkeypatch.setattr(validation, "resolve_account_sheet_name", lambda ref, label: label)
    web_app._save_link_to_machine_map("Acct One", "", country="MX")
    errors = validation.validate_plan_rows(WORKBOOK, [{"country": "MX", "copy": "Image 1"}], account_label="Acct One",
                                           creatives_root=str(mapped.parent))
    assert any("link" in e.lower() for e in errors)


def test_dashboard_publisher_row_uses_the_country_link(mapped):
    from src.campaign_bridge import dashboard_publisher

    web_app._save_link_to_machine_map("Acct One", MX_LINK, country="MX")
    mx = dashboard_publisher._make_fake_row({"creative_id": "1"}, "Acct One", "MX", WORKBOOK)
    de = dashboard_publisher._make_fake_row({"creative_id": "1"}, "Acct One", "DE", WORKBOOK)
    assert MX_LINK in str(mx) and LEGACY in str(de) and MX_LINK not in str(de)


def test_enrich_draft_link_per_draft_country(mapped):
    from src.fb_ads_rpa import enrich_draft
    from src.fb_ads_rpa.draft import AdDraft, AdSetDraft, CampaignDraft

    web_app._save_link_to_machine_map("Acct One", MX_LINK, country="MX")
    drafts = [CampaignDraft("C", country, "Acct One", ad_sets=[AdSetDraft("C", ads=[AdDraft()])])
              for country in ("MX", "DE")]
    enrich_draft.enrich_campaign_drafts(drafts, account_label="Acct One", upload_fb_path=str(mapped.parent / "none.xlsx"),
                                        ad_account_map_path=str(mapped), creatives_root=str(mapped.parent),
                                        preview_mode=True)
    assert [d.link for d in drafts] == [MX_LINK, LEGACY]


def test_preflight_lists_country_links_and_aggregate_status(mapped):
    web_app._save_link_to_machine_map("Acct Two", MX_LINK + Q, country="MX")
    pf = web_app._build_account_preflight(["Acct One", "Acct Two"])
    assert pf["Acct One"]["links"] == {} and pf["Acct One"]["link"] == LEGACY
    two = pf["Acct Two"]
    assert two["links"] == {"MX": MX_LINK + Q}
    assert two["link"] == "" and two["account_link_status"] != "tracking"
    assert two["links_status"]["MX"] == two["link_status"]


# ── /account-link-patch ───────────────────────────────────────────────────────────────────────


def test_link_patch_with_country_saves_only_that_country(mapped):
    answer = _client().post("/account-link-patch", json={"account_name": "Acct One", "link": MX_LINK,
                                                         "country": "Mexico"})
    assert answer.status_code == 200
    body = answer.json()
    assert body["per_country"] is True and body["country_key"] == "MX" and body["stored_in"] == "machine"
    row = _rows(mapped)[0]
    assert row["tracking_link"] == LEGACY and set(json.loads(row["tracking_links"])) == {"MX"}


def test_link_patch_unreadable_cell_is_409(tmp_path, monkeypatch):
    path = _map(tmp_path, [{"account_name": "Acct One", "ad_account_id": "act_1", "tracking_links": "[1]"}],
                FIELDS + ["tracking_links"])
    monkeypatch.setattr(web_app, "get_ad_account_map_path", lambda: str(path))
    answer = _client().post("/account-link-patch", json={"account_name": "Acct One", "link": MX_LINK, "country": "MX"})
    assert answer.status_code == 409 and "could not be read" in answer.json()["error"]
    assert _rows(path)[0]["tracking_links"] == "[1]"


def test_link_patch_map_fallback_unreadable_cell_is_409(tmp_path, monkeypatch):
    path = _map(tmp_path, [{"account_name": "Acct One", "ad_account_id": "act_1", "tracking_links": "[1]"}],
                FIELDS + ["tracking_links"])
    calls = []
    real = web_app._save_link_to_machine_map

    def first_false(name, link, country=None):
        calls.append(country)
        return False if len(calls) == 1 else real(name, link, country=country)

    monkeypatch.setattr(web_app, "get_ad_account_map_path", lambda: str(path))
    monkeypatch.setattr(web_app, "_save_link_to_machine_map", first_false)
    monkeypatch.setattr(web_app, "_write_link_to_excel", lambda name, link: None)
    monkeypatch.setattr(web_app, "get_upload_fb_excel_path", lambda: str(path))  # an existing file
    answer = _client().post("/account-link-patch", json={"account_name": "Acct One", "link": MX_LINK, "country": "MX"})
    assert answer.status_code == 409 and "could not be read" in answer.json()["error"] and len(calls) == 2


def test_link_patch_workbook_only_account_says_the_link_is_shared(mapped, monkeypatch):
    monkeypatch.setattr(web_app, "_write_link_to_excel", lambda name, link: "Book Only")
    body = _client().post("/account-link-patch", json={"account_name": "Book Only", "link": MX_LINK,
                                                       "country": "MX"}).json()
    assert body["ok"] is True and body["per_country"] is False and "shared by all countries" in body["note"]
    plain = _client().post("/account-link-patch", json={"account_name": "Book Only", "link": MX_LINK}).json()
    assert "per_country" not in plain and "note" not in plain


# ── repair at start ───────────────────────────────────────────────────────────────────────────


def test_repair_adds_the_query_to_country_links(tmp_path):
    from src.web import tracking_link_repair as repair

    path = _map(tmp_path, [{"account_name": "Acct One", "ad_account_id": "act_1",
                            "tracking_links": json.dumps({"MX": "https://tkr.example/AbCd12", "DE": ""})}],
                FIELDS + ["tracking_links"])
    changed = repair.repair_account_map(path, datetime(2026, 12, 12))
    links = json.loads(_rows(path)[0]["tracking_links"])
    from src.keitaro import fb_query

    assert changed == 1 and links["DE"] == ""
    assert links["MX"] == fb_query.with_fb_query("https://tkr.example/AbCd12") != "https://tkr.example/AbCd12"


def test_account_map_patch_keeps_the_country_links(mapped, monkeypatch, tmp_path):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    web_app._save_link_to_machine_map("Acct One", MX_LINK, country="MX")
    answer = _client().post("/account-map-patch", json={"account_name": "Acct One", "profile_id": "p1b"})
    assert answer.status_code == 200 and answer.json()["ok"], answer.text
    row = _rows(mapped)[0]
    assert row["profile_id"] == "p1b" and json.loads(row["tracking_links"]) == {"MX": MX_LINK}
    assert row["tracking_link"] == LEGACY


def test_hub_merge_keeps_tracking_links_column(mapped, monkeypatch, tmp_path):
    from src.web import user_accounts

    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    web_app._save_link_to_machine_map("Acct One", MX_LINK, country="MX")
    out = user_accounts.merge_into_map([{"account_name": "Acct One", "page_id": "pg9"}], ["Acct One"],
                                       map_path=mapped)
    assert out["changed"] is True
    row = _rows(mapped)[0]
    assert row["page_id"] == "pg9" and json.loads(row["tracking_links"]) == {"MX": MX_LINK}


def test_repair_leaves_a_broken_tracking_links_cell(tmp_path):
    from src.web import tracking_link_repair as repair

    path = _map(tmp_path, [{"account_name": "Acct One", "ad_account_id": "act_1", "tracking_links": "{broken"}],
                FIELDS + ["tracking_links"])
    assert repair.repair_account_map(path, datetime(2026, 12, 12)) == 0
    assert _rows(path)[0]["tracking_links"] == "{broken"


def test_validation_accepts_account_with_only_country_links(tmp_path, monkeypatch):
    from src.campaign_bridge import validation

    path = _map(tmp_path, [{"account_name": "Acct Two", "ad_account_id": "act_2", "profile_id": "p2",
                            "pixel_id": "px2"}])
    monkeypatch.setenv("META_AD_ACCOUNT_MAP_PATH", str(path))
    monkeypatch.setattr(web_app, "get_ad_account_map_path", lambda: str(path))
    monkeypatch.setattr(validation, "resolve_account_sheet_name", lambda ref, label: label)
    web_app._save_link_to_machine_map("Acct Two", DE_LINK, country="DE")
    de = validation.validate_plan_rows({}, [], account_label="Acct Two", country="Germany")
    fr = validation.validate_plan_rows({}, [], account_label="Acct Two", country="France")
    assert not any("link" in e.lower() for e in de)
    assert any("link" in e.lower() for e in fr)


def test_dashboard_state_ok_with_only_country_links(tmp_path, monkeypatch):
    path = _map(tmp_path, [{"account_name": "Acct Two", "ad_account_id": "act_2", "profile_id": "p2"}])
    monkeypatch.setattr(web_app, "get_ad_account_map_path", lambda: str(path))
    monkeypatch.setattr(web_app, "_get_upload_ref_cached", lambda: {})
    before = web_app._build_account_preflight(["Acct Two"])["Acct Two"]["link_status"]
    web_app._save_link_to_machine_map("Acct Two", "https://tkr.example/AbCd12" + Q, country="DE")
    pf = web_app._build_account_preflight(["Acct Two"])["Acct Two"]
    assert before != "tracking" and pf["links_status"]["DE"] == "tracking"
    assert pf["link_status"] == "tracking" and pf["account_link_status"] == before


# ── review R1211I: S1 (an unreadable cell is said) and S2 (one country named twice) ─────────────

TWICE = json.dumps({"mx": MX_LINK, "Mexico": DE_LINK})


def _cell_map(tmp_path, monkeypatch, cell):
    path = _map(tmp_path, [{"account_name": "Acct One", "ad_account_id": "act_1", "profile_id": "p1",
                            "pixel_id": "px1", "tracking_link": LEGACY, "tracking_links": cell}],
                FIELDS + ["tracking_links"])
    monkeypatch.setenv("META_AD_ACCOUNT_MAP_PATH", str(path))
    monkeypatch.setattr(web_app, "get_ad_account_map_path", lambda: str(path))
    monkeypatch.setattr(web_app, "_get_upload_ref_cached", lambda: {})
    monkeypatch.setattr(ad_account_map, "_UNREADABLE_LOGGED", set())
    return path


def test_one_country_named_twice_is_unreadable_and_never_rewritten(tmp_path, monkeypatch):
    """S2: {"mx": A, "Mexico": B} kept only A and the next write dropped B for good. Now the cell is
    unreadable: the save answers 409 and the repair leaves it alone, so both links stay in the file."""
    from src.web import tracking_link_repair as repair

    path = _cell_map(tmp_path, monkeypatch, TWICE)
    assert parse_tracking_links(TWICE) is None
    answer = _client().post("/account-link-patch", json={"account_name": "Acct One", "link": MX_LINK,
                                                         "country": "Germany"})
    assert answer.status_code == 409 and "could not be read" in answer.json()["error"]
    assert repair.repair_account_map(path, datetime(2026, 12, 12)) == 0
    assert _rows(path)[0]["tracking_links"] == TWICE
    entry = load_ad_account_map(path)["Acct One"]
    assert entry.tracking_links == {} and entry.tracking_links_unreadable is True


def test_same_link_named_twice_is_still_read(tmp_path, monkeypatch):
    """S2 control: two names of one country with the same link lose nothing; the cell is read."""
    cell = json.dumps({"mx": MX_LINK, "Mexico": MX_LINK})
    path = _cell_map(tmp_path, monkeypatch, cell)
    entry = load_ad_account_map(path)["Acct One"]
    assert entry.tracking_links == {"MX": MX_LINK} and entry.tracking_links_unreadable is False


def test_unreadable_cell_is_flagged_to_the_preflight_and_logged_once(tmp_path, monkeypatch, caplog):
    """S1: the block learns the cell cannot be read (links_unreadable); the warning is logged once per
    account per process, not on every map load."""
    _cell_map(tmp_path, monkeypatch, "{broken")
    with caplog.at_level(logging.WARNING, logger=ad_account_map.__name__):
        first = web_app._build_account_preflight(["Acct One"])["Acct One"]
        second = web_app._build_account_preflight(["Acct One"])["Acct One"]
    assert first["links_unreadable"] is True and second["links_unreadable"] is True
    assert first["links"] == {} and first["link"] == LEGACY
    assert caplog.text.count("tracking_links cell of Acct One cannot be read") == 1


def test_readable_cell_is_not_flagged(mapped):
    pf = web_app._build_account_preflight(["Acct One", "Acct Two"])
    assert pf["Acct One"]["links_unreadable"] is False and pf["Acct Two"]["links_unreadable"] is False

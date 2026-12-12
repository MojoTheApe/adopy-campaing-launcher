"""ACL-3124 Tasks 4-5: publish and Save link put the Facebook query on a Keitaro link.

No network: Graph is FakeMeta in memory (tests.test_acl1761_api_create / test_acl1775_instant_forms).
"""
from __future__ import annotations

import copy
import json
import socket
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.fb_api import creator as cr  # noqa: E402
from src.keitaro import fb_query as fq  # noqa: E402
from tests.test_acl1761_api_create import FakeMeta, _draft, _run  # noqa: E402
from tests.test_acl1775_instant_forms import FORM, FORM2, FormMeta, _run as _run_forms  # noqa: E402

BARE = "https://tkr.example.com/AbC123"
FULL = f"{BARE}?{fq.FB_QUERY}"


_LOOPBACK = ("127.0.0.1", "::1", "localhost")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """No network or DNS; loopback only (the Windows asyncio loop opens a local socket pair)."""
    real_getaddrinfo, real_connect = socket.getaddrinfo, socket.socket.connect

    def getaddrinfo(host, *a, **kw):
        if host not in _LOOPBACK:
            raise AssertionError("ACL-3124 tests must not reach the network")
        return real_getaddrinfo(host, *a, **kw)

    def connect(self, address):
        if not (isinstance(address, tuple) and address[0] in _LOOPBACK):
            raise AssertionError("ACL-3124 tests must not reach the network")
        return real_connect(self, address)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket.socket, "connect", connect)


def _with_link(tmp_path, link, **kw):
    d = _draft(tmp_path, **kw)
    d.link = link
    return d


def _added(plan) -> list[str]:
    return [w for w in plan.warnings if w == cr.MSG_FB_QUERY_ADDED]


def _creative_links(meta) -> list[str]:
    """Every link value in the written creatives (website_url, link_data.link, CTA value.link)."""
    found: list[str] = []

    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                if k in ("website_url", "link") and isinstance(v, str):
                    found.append(v)
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
        elif isinstance(x, str) and x[:1] in "{[":
            try:
                walk(json.loads(x))
            except ValueError:
                pass

    for path, params in meta.posts:
        if path.endswith("/adcreatives"):
            walk(params)
    return found


# ───────────────────────── Task 4: plan_from_draft ─────────────────────────

def test_a_bare_keitaro_link_gets_the_query_and_one_note(tmp_path):
    plan = cr.plan_from_draft(_with_link(tmp_path, BARE))
    assert plan.link == FULL
    assert len(_added(plan)) == 1
    assert "Facebook parameters" in cr.MSG_FB_QUERY_ADDED


def test_a_full_link_is_unchanged_and_has_no_note(tmp_path):
    plan = cr.plan_from_draft(_with_link(tmp_path, FULL))
    assert plan.link == FULL and not _added(plan)


def test_a_partial_link_gets_each_missing_pair_once(tmp_path):
    plan = cr.plan_from_draft(_with_link(tmp_path, BARE + "?utm_source=x&adset_id={{adset.id}}"))
    query = plan.link.split("?", 1)[1]
    keys = [seg.split("=", 1)[0] for seg in query.split("&")]
    assert sorted(keys) == sorted(k for k, _ in fq.FB_PAIRS) and len(keys) == len(set(keys))
    assert "utm_source=x" in keys or "utm_source=x" in query
    assert len(_added(plan)) == 1


@pytest.mark.parametrize("query, name", [("?adset_id=123", "adset_id={{adset.id}}"),
                                         ("?ad_id=7", "ad_id={{ad.id}}")])
def test_a_foreign_adset_or_ad_id_blocks_the_plan(tmp_path, query, name):
    with pytest.raises(cr.PlanError) as err:
        cr.plan_from_draft(_with_link(tmp_path, BARE + query))
    assert name in str(err.value)


def test_a_non_keitaro_link_is_left_as_it_is(tmp_path):
    for link in ("https://example.invalid/l", "https://track.example.com/c?sub=1", "https://tkr.example.com/a/b"):
        plan = cr.plan_from_draft(_with_link(tmp_path, link))
        assert plan.link == link and not _added(plan)


def test_an_instant_form_only_campaign_keeps_its_link_and_has_no_note(tmp_path):
    d = _with_link(tmp_path, BARE)
    d.ad_sets[0].destination = "instant_form"
    for ad, fid in zip(d.ad_sets[0].ads, (FORM, FORM2)):
        ad.lead_form_id = fid
    plan = cr.plan_from_draft(d)
    assert plan.link == BARE and not _added(plan)


# ───────────────────────── Task 4: the written creatives ─────────────────────────

def test_the_written_website_creatives_carry_the_full_link(tmp_path):
    meta = FakeMeta()
    out, _ = _run(meta, _with_link(tmp_path, BARE, video=True, ads=2))
    assert out.error == "", out.error
    links = _creative_links(meta)
    assert links and set(links) == {FULL}
    assert out.readback["ok"] is True


def test_a_mixed_campaign_keeps_the_instant_form_link(tmp_path):
    d = _with_link(tmp_path, BARE)
    form_set = copy.deepcopy(d.ad_sets[0])
    form_set.name = "MX Leads 2"
    form_set.destination = "instant_form"
    for ad, fid in zip(form_set.ads, (FORM, FORM2)):
        ad.lead_form_id = fid
    d.ad_sets.append(form_set)
    meta = FormMeta()
    out, _ = _run_forms(meta, d)
    assert out.error == "", out.error
    links = _creative_links(meta)
    assert FULL in links and cr.INSTANT_FORM_LINK in links
    assert set(links) == {FULL, cr.INSTANT_FORM_LINK}


def test_readback_accepts_the_link_with_encoded_braces(tmp_path):
    meta = FakeMeta()
    out, _ = _run(meta, _with_link(tmp_path, FULL, ads=1))
    assert out.error == "" and out.readback["ok"] is True
    encoded = FULL.replace("{", "%7B").replace("}", "%7D")
    assert cr._same_link(FULL, encoded)
    assert not cr._same_link(FULL, BARE)
    assert not cr._same_link(FULL, None)
    assert not cr._same_link(BARE + "?a=1&b=2", BARE + "?a=1%26b=2")   # review N3: only the braces are decoded
    # the readback check closure uses it for both link fields (Meta reads the ads back with the creative)
    meta2 = FakeMeta()
    meta2.mutate_ads["creative.object_story_spec.link_data.link"] = encoded
    meta2.mutate_ads["creative.object_story_spec.link_data.call_to_action.value.link"] = encoded
    out2, _ = _run(meta2, _with_link(tmp_path, FULL, ads=1))
    links = [c for c in out2.readback["checks"] if c["field"] in ("link", "cta_link")]
    assert len(links) == 2 and all(c["actual"] == encoded and c["ok"] for c in links), links
    assert out2.readback["ok"] is True
    # another link is still a mismatch
    meta3 = FakeMeta()
    meta3.mutate_ads["creative.object_story_spec.link_data.link"] = BARE
    out3, _ = _run(meta3, _with_link(tmp_path, FULL, ads=1))
    assert [c["ok"] for c in out3.readback["checks"] if c["field"] == "link"] == [False]


# ───────────────────────── B7: the form -> draft path (both backends) ─────────────────────────

def test_build_draft_gives_the_full_keitaro_link():
    from src.fb_ads_rpa.build_draft import slots_to_campaign_drafts
    from src.web import app as web

    fields = {"country": "Mexico", "account_label": "Acc", "tracking_link": BARE, "camp_count": "1",
              "camp_0_name": "MX_test", "camp_0_ad_count": "1", "camp_0_budget": "20",
              "camp_0_ad_0_creative_file": "a.png", "camp_0_ad_0_copy": "T1"}
    country, label, slots = web._parse_build_upload_form(fields)
    [draft] = slots_to_campaign_drafts(slots, account_label=label, country=country)
    assert draft.link == FULL
    fields["tracking_link"] = "https://example.invalid/l?x=1"
    country, label, slots = web._parse_build_upload_form(fields)
    [draft] = slots_to_campaign_drafts(slots, account_label=label, country=country)
    assert draft.link == "https://example.invalid/l?x=1"


# ───────────────────────── Task 5: Save link stores the full link ─────────────────────────

@pytest.fixture
def machine(tmp_path, monkeypatch):
    import csv

    from src.web import account_links
    from src.web import app as web

    path = tmp_path / "map.csv"
    monkeypatch.setenv("META_AD_ACCOUNT_MAP_PATH", str(path))
    monkeypatch.setattr(account_links, "get_local_config_dir", lambda: str(tmp_path))
    monkeypatch.setattr(web, "get_upload_fb_excel_path", lambda: str(tmp_path / "missing.xlsx"))
    monkeypatch.setattr(web, "_get_upload_ref_cached", lambda: {})
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["account_name", "ad_account_id", "tracking_link"])
        w.writeheader()
        w.writerow({"account_name": "Demo", "ad_account_id": "act_1234567890", "tracking_link": ""})
    return path


def _patch(body):
    import asyncio
    from types import SimpleNamespace as NS
    from unittest.mock import AsyncMock

    from src.web import app as web

    response = asyncio.run(web.account_link_patch(NS(json=AsyncMock(return_value=body))))
    return response.status_code, json.loads(response.body)


def test_save_link_stores_and_returns_the_full_keitaro_link(machine):
    from src.meta_campaign_agent.ad_account_map import load_ad_account_map

    status, body = _patch({"account_name": "Demo", "link": f"  {BARE}  "})
    assert status == 200 and body["ok"] is True
    assert body["link"] == FULL
    assert load_ad_account_map(machine)["Demo"].tracking_link == FULL


def test_save_link_keeps_another_link_as_typed(machine):
    from src.meta_campaign_agent.ad_account_map import load_ad_account_map

    link = "https://example.invalid/l?Sub=A%20B"
    status, body = _patch({"account_name": "Demo", "link": link})
    assert status == 200 and body["link"] == link
    assert load_ad_account_map(machine)["Demo"].tracking_link == link


def test_save_link_to_the_workbook_gets_the_full_link_too(machine, monkeypatch):
    from src.web import app as web

    written = []
    monkeypatch.setattr(web, "_save_link_to_machine_map", lambda name, link, country=None: False)
    monkeypatch.setattr(web, "_write_link_to_excel", lambda name, link: written.append(link) or "Demo")
    status, body = _patch({"account_name": "Demo", "link": BARE})
    assert status == 200 and body["link"] == FULL and written == [FULL]


def test_an_instant_form_only_campaign_from_the_form_keeps_its_link():
    """Review: the real form -> draft -> plan path leaves an Instant Form only campaign's link as typed."""
    from src.fb_ads_rpa.build_draft import slots_to_campaign_drafts
    from src.web import app as web

    fields = {"country": "Mexico", "account_label": "Acc", "tracking_link": BARE, "camp_count": "1",
              "camp_0_name": "MX_test", "camp_0_ad_count": "1", "camp_0_budget": "20",
              "camp_0_destination": "instant_form", "camp_0_ad_0_form_id": FORM,
              "camp_0_ad_0_creative_file": "a.png", "camp_0_ad_0_copy": "T1"}
    country, label, slots = web._parse_build_upload_form(fields)
    [draft] = slots_to_campaign_drafts(slots, account_label=label, country=country)
    assert draft.ad_sets[0].destination == "instant_form"
    assert draft.link == BARE


@pytest.mark.parametrize("workbook, want", [(BARE, FULL), ("https://example.invalid/l", "https://example.invalid/l")])
def test_a_link_filled_in_from_the_workbook_gets_the_query(tmp_path, monkeypatch, workbook, want):
    """Review: the RPA backend publishes draft.link as it is; a bare workbook link must not reach it."""
    from src.fb_ads_rpa import enrich_draft as en

    d = _draft(tmp_path)
    d.link, d.link_provided = "", False
    monkeypatch.setattr(en, "get_account_info", lambda ref, label, account_map=None, country=None: {"link": workbook})
    en.enrich_campaign_drafts([d], account_label="Test", upload_fb_path=str(tmp_path / "missing.xlsx"),
                              ad_account_map_path=str(tmp_path / "missing.csv"), creatives_root=str(tmp_path),
                              preview_mode=True)
    assert d.link == want


# ───────────────────────── Review R1209D F1: the note survives the real form -> plan path ─────────────────────────

def _form_draft(link, **extra):
    from src.fb_ads_rpa.build_draft import slots_to_campaign_drafts
    from src.web import app as web

    fields = {"country": "Mexico", "account_label": "Acc", "tracking_link": link, "camp_count": "1",
              "camp_0_name": "MX_test", "camp_0_ad_count": "1", "camp_0_budget": "20",
              "camp_0_ad_0_creative_file": "a.png", "camp_0_ad_0_copy": "T1", **extra}
    country, label, slots = web._parse_build_upload_form(fields)
    [draft] = slots_to_campaign_drafts(slots, account_label=label, country=country)
    return draft


def _plan_like(tmp_path, form):
    """plan_from_draft of a valid draft that carries the form draft's link and warnings."""
    d = _draft(tmp_path)
    d.link, d.warnings = form.link, list(form.warnings)
    return cr.plan_from_draft(d)


def test_a_bare_link_from_the_form_shows_the_note_once_in_check_plan(tmp_path):
    form = _form_draft(BARE)
    assert form.link == FULL
    assert form.warnings.count(cr.MSG_FB_QUERY_ADDED) == 1
    plan = _plan_like(tmp_path, form)
    assert plan.link == FULL and len(_added(plan)) == 1


def test_a_full_link_from_the_form_has_no_note(tmp_path):
    form = _form_draft(FULL)
    assert cr.MSG_FB_QUERY_ADDED not in form.warnings
    assert not _added(_plan_like(tmp_path, form))


def test_an_instant_form_only_campaign_from_the_form_has_no_note():
    form = _form_draft(BARE, camp_0_destination="instant_form", camp_0_ad_0_form_id=FORM)
    assert form.link == BARE and cr.MSG_FB_QUERY_ADDED not in form.warnings


def test_a_bare_workbook_link_shows_the_note_once(tmp_path, monkeypatch):
    from src.fb_ads_rpa import enrich_draft as en

    d = _draft(tmp_path)
    d.link, d.link_provided = "", False
    monkeypatch.setattr(en, "get_account_info", lambda ref, label, account_map=None, country=None: {"link": BARE})
    en.enrich_campaign_drafts([d], account_label="Test", upload_fb_path=str(tmp_path / "missing.xlsx"),
                              ad_account_map_path=str(tmp_path / "missing.csv"), creatives_root=str(tmp_path),
                              preview_mode=True)
    assert d.link == FULL and d.warnings.count(cr.MSG_FB_QUERY_ADDED) == 1

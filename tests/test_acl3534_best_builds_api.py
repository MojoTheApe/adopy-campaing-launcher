"""ACL-3534: чтение истории, форма карточки и ответ страницы. Хаб, статистика и библиотека - поддельные."""
from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import subprocess
import time
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from src.acl_event_log.events import spec_payload
from src.fb_api import creator as cr
from src.web import best_builds as page, build_records as br, my_buyers, user_accounts as ua, web_child
from tests.test_acl1761_api_create import FakeMeta, _publisher
from tests.test_acl3532_build_records import KEY, LINK, ME, OTHER, _two_sets, queue, records  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
TODAY = date(2026, 12, 24)
FORM = {"fields": {"asset": "Nvidia", "budget": "50", "budget_type": "daily", "ad_count": "2", "name": "CL_Nvi_iOS_Image_T1_35_20.12",
                   "name_override": "Own 20.12.2026 copy 3", "adset_0_name": "S_5.11.2026", "start_time": "2026-12-20T10:00",
                   "adset_1_start_time": "2026-12-20T10:00", "page_id": "111", "pixel_id": "222",
                   "ad_0_creative_type": "Image", "ad_0_creative_file": "MX/2175_1.png", "ad_1_creative_file": "gone.png"},
        "shown": {"targeting": "T1", "ad_0_creative_file": "MX/2175_1.png"}, "hint": "Forex", "hints": ["Forex"], "ads": 2}


def record(n=1, account="UA-1", name="CL_Nvi_iOS_Image_T1_35_20.12", form=FORM, **kw):
    ads = [{"id": "1", "index": 1, "name": "2175 1 - T", "kind": "image", "file": "2175_1.png", "file_ref": "MX/2175_1.png", "file_md5": "aa",
            "primary_texts": ["Body", "Body 2"], "headlines": ["Head"], "descriptions": ["D"], "button": "SIGN_UP"},
           {"id": "2", "index": 2, "name": "gone - T", "kind": "video", "file": "gone.mp4", "file_md5": "bb", "primary_texts": ["B"],
            "headlines": [], "descriptions": [], "button": "LEARN_MORE"}]
    return {"schema_version": 1, "build_id": f"00000000-0000-5000-8000-{n:012d}", "published_at": "2026-12-05T10:00:00.000Z",
            "account_name": account, "ad_account_id": "act_1", "country": "Chile", "asset": "Nvi", "partial": False,
            "campaign": {"id": str(1000 + n), "name": name, "bid_strategy": "LOWEST_COST_WITHOUT_CAP", "budget": {"level": "campaign", "type": "daily", "amount": 50}},
            "ad_sets": [{"id": "3", "index": 1, "name": name, "interest_groups": [["Forex", "Trading"]], "age_min": 35, "age_max": 65,
                         "os": "iOS", "gender": "", "language": "Spanish", "languages": [], "destination": "website", "ads": ads}],
            "form": form, "omitted_fields": [], **kw}


def spec_row(n=50, name="CL_Nvi_iOS_Video_T1_35_2.12", published_as=None, **kw):
    ads = [{"index": 1, "name": "2543 1 - Story", "kind": "video", "body": "Old body", "titles": ["H1", "H2"], "bodies": ["Old body"],
            "descriptions": [], "description": "D", "cta": "LEARN_MORE", "vertical": False}]
    return {"person": "Blake", "account_name": "UA-9", "campaign_id": str(n), "name": published_as or name, "published_at": "2026-12-02T10:00:00+00:00",
            "media": {}, "spec": {"campaign_name": name, "country": "CL", "bid_strategy": "LOWEST_COST_WITHOUT_CAP", "daily_budget": 40, "language": "Spanish", "ads": ads,
                                  "adsets": [{"index": 1, "name": name, "os": "iOS", "age_min": 35, "age_max": 65, "destination": "website",
                                              "interest_groups": [["Forex"], ["Trading", "Gold"]]}], **kw}}


def stats(*rows):
    base = {"Country Final": "Chile", "Account Alias": "UA-1", "Adset Name": "CL_Nvi_iOS_Image_T1_35_20.12", "Ad Title": "2175 1 - T",
            "Offer": "Nvidia", "# Leads": 10, "# FTDs": 2, "$ Spend": 100.0, "_stats_currency_code": "USD", "_stats_timezone": "Asia/Jerusalem"}
    df = pd.DataFrame([{**base, "Date": "2026-12-18", **r} for r in rows])
    df["Date"] = pd.to_datetime(df["Date"])
    return df


@pytest.fixture
def world(tmp_path, monkeypatch, queue):  # noqa: F811
    state = {"status": 200, "data": {"me": "Buyer One", "records": [], "specs": [], "truncated": False}, "df": stats({}), "calls": [],
             "email": ME, "folder": tmp_path / "me"}
    page._memory.clear()

    def call(_http, method, path, key):
        state["calls"].append(path)
        assert method == "GET" and key == KEY
        return state["status"], state["data"]

    monkeypatch.setattr(my_buyers, "_call", call)
    monkeypatch.setattr(ua, "_local", lambda name: state["folder"] / name)
    monkeypatch.setattr("src.analysis_agent.connection_settings.account_email", lambda: state["email"])
    monkeypatch.setattr("src.web.cache.loaded_statistics", lambda: state["df"])
    monkeypatch.setattr(page, "_today", lambda _df: TODAY)
    monkeypatch.setattr(page, "library", lambda: page.Library([("MX/2175_1.png", "2175_1.png"), ("V/1_es_2543_story.mp4", "1_es_2543_story.mp4")]))
    yield state
    page._memory.clear()


def builds(answer):
    return [b for a in answer["assets"] for b in a["builds"] + a["early"]]


def test_answer_follows_the_contract(world):
    world["data"]["records"] = [{"person": "Buyer One", "build": record()}, {"person": "Buyer Two@example.com", "build": record(2, "UA-2", "CL_Nvi_iOS_Image_T1_35_20.12 copy 2")}]
    world["df"] = stats({"Date": "2026-12-05"}, {"Account Alias": "UA-2", "Adset Name": "CL_Nvi_iOS_Image_T1_35_20.12 copy 2", "# FTDs": 1},
                        {"Adset Name": "Unknown", "# FTDs": 9}, {"Country Final": "Peru", "# FTDs": 9})
    status, out = page.read("Chile")
    assert status == 200
    assert {k: out[k] for k in ("state", "incomplete", "country", "period", "country_cr")} == {
        "state": "ok", "incomplete": False, "country": "Chile", "period": {"from": "2026-11-25", "to": "2026-12-22"}, "country_cr": 40.0}
    (asset,) = out["assets"]
    assert (asset["label"], asset["ftds"], len(asset["builds"]), asset["early"]) == ("Nvidia", 3, 1, [])
    b = asset["builds"][0]
    assert {p["id"] for p in out["people"]} == set(b["people"]) and [p["name"] for p in out["people"]] == ["Buyer One", "Buyer Two"]
    assert (b["name"], b["launches"], b["partly_restored"], b["budget"]) == ("CL_Nvi_iOS_Image_T1_35", 2, False, {"amount": 50.0, "level": "campaign", "type": "daily", "currency": None})
    assert b["totals"] == {"ftds": 3, "leads": 20, "spend": 200.0, "cpa": 66.67, "cpl": 10.0, "cr": 15.0}
    assert b["missing"] == ["ad_1_creative_file"]
    s = b["adsets"][0]
    assert (s["name"], s["summary"], s["totals"]["ftds"]) == ("CL_Nvi_iOS_Image_T1_35", "Forex, Trading · 35-65 · iOS · Spanish", 3)
    first, second = s["ads"]
    assert first == {"name": "2175 1 - T", "totals": b["totals"], "texts_count": 2, "text": "Body", "headline": "Head", "button": "SIGN_UP",
                     "creative": {"kind": "image", "name": "2175_1.png", "in_library": True, "preview_url": "/creative-file?path=MX%2F2175_1.png"}}
    assert second["totals"] is None
    assert second["creative"] == {"kind": "video", "name": "gone.mp4", "in_library": False, "preview_url": None}
    # Одно чтение на страну, а не на билд; повторное открытие - из памяти.
    page.read("Chile"), page.read_form("Chile", b["id"])
    assert len(world["calls"]) == 1
    assert world["calls"][0] == "/v1/build-history?country=chile&country=cl&from=2026-10-30&to=2026-12-25"


@pytest.mark.parametrize("saved, amount, kind", [("daily", 50, "daily"), ("lifetime", 50, "lifetime"), ("", 50, None), ("lifetime", None, None)])
def test_budget_type_of_a_saved_build(world, saved, amount, kind):
    rec = record()
    rec["campaign"]["budget"] = {"level": "campaign", "type": saved, "amount": amount}
    world["data"]["records"] = [{"person": "x", "build": rec}]
    assert builds(page.read("Chile")[1])[0]["budget"] == {"amount": amount, "level": "campaign" if amount else None, "type": kind, "currency": None}


@pytest.mark.parametrize("spec, budget", [
    ({}, {"amount": 40.0, "level": "campaign", "type": "daily", "currency": None}),
    ({"budget_type": "lifetime", "daily_budget": 0, "lifetime_budget": 300}, {"amount": 300.0, "level": "campaign", "type": "lifetime", "currency": None}),
    ({"daily_budget": 0}, {"amount": None, "level": None, "type": None, "currency": None})])
def test_budget_type_of_an_old_campaign(world, spec, budget):
    row = spec_row()
    row["spec"].update(spec)
    world["data"]["specs"] = [row]
    world["df"] = stats({"Account Alias": "UA-9", "Adset Name": "CL_Nvi_iOS_Video_T1_35_2.12"})
    assert builds(page.read("Chile")[1])[0]["budget"] == budget


@pytest.mark.parametrize("kept, shown", [("EUR", "EUR"), ("clp", "CLP"), ("", None), (None, None), ("$", None)])
def test_budget_currency_is_only_the_one_recorded_with_the_budget(world, kept, shown):
    saved, old = record(), spec_row()
    saved["campaign"]["budget"]["currency"] = old["spec"]["currency"] = kept
    world["data"].update(records=[{"person": "x", "build": saved}], specs=[old])
    world["df"] = stats({}, {"Account Alias": "UA-9", "Adset Name": "CL_Nvi_iOS_Video_T1_35_2.12"})     # статистика в USD
    assert [b["budget"]["currency"] for b in builds(page.read("Chile")[1])] == [shown, shown]


def _capped(amount="20.5", other=None, **campaign):
    """Две кампании одного билда с Target CPA; у второй больше FTD - показан её состав."""
    out = []
    for n, target in ((1, amount), (2, other or amount)):
        rec = record(n, f"UA-{n}", form={**FORM, "fields": {**FORM["fields"], "bid_strategy": "COST_CAP", "target_cpa": target}})
        rec["campaign"].update({"bid_strategy": "COST_CAP", "target_cpa": target, **campaign})
        out.append({"person": "x", "build": rec})
    return out


def test_a_target_cpa_build_keeps_its_strategy_and_amount(world):
    world["data"]["records"] = [*_capped(other="30"), {"person": "x", "build": record(3, "UA-3")}]
    world["df"] = stats({}, {"Account Alias": "UA-2", "# FTDs": 3}, {"Account Alias": "UA-3"})
    capped, plain = sorted(builds(page.read("Chile")[1]), key=lambda b: b["bid_strategy"])
    assert (capped["bid_strategy"], capped["target_cpa"], capped["launches"]) == ("COST_CAP", 30.0, 2)      # сумма билд не делит
    assert (plain["bid_strategy"], plain["target_cpa"], plain["launches"]) == ("LOWEST_COST_WITHOUT_CAP", None, 1)
    out = page.read_form("Chile", capped["id"])[1]
    assert (out["form"]["fields"]["bid_strategy"], out["form"]["fields"]["target_cpa"]) == ("COST_CAP", "30")
    assert out["missing"] == ["ad_1_creative_file"]
    # Highest volume: в карточке ни одного нового поля.
    out = page.read_form("Chile", plain["id"])[1]
    assert set(out["form"]["fields"]) == set(FORM["fields"]) and out["missing"] == plain["missing"] == ["ad_1_creative_file"]


@pytest.mark.parametrize("campaign, form, fields, missing", [
    ({"bid_strategy": "COST_CAP", "target_cpa": "20"}, None, ("COST_CAP", "20"), []),                       # форма не сохранилась
    ({"bid_strategy": "COST_CAP", "target_cpa": None}, FORM, ("COST_CAP", ""), ["target_cpa"]),
    ({"bid_strategy": "COST_CAP", "target_cpa": "0"}, FORM, ("COST_CAP", ""), ["target_cpa"]),
    ({"bid_strategy": "LOWEST_COST_WITH_BID_CAP"}, FORM, ("", ""), ["bid_strategy"]),                         # билдер её не умеет
    ({"bid_strategy": None}, None, ("", ""), ["bid_strategy"]),
    ({"bid_strategy": None}, FORM, (None, None), [])])                                       # карточка без поля - Highest volume
def test_a_strategy_is_never_replaced(world, campaign, form, fields, missing):
    rec = record(form=form)
    rec["campaign"].update(campaign)
    world["data"]["records"] = [{"person": "x", "build": rec}]
    b = builds(page.read("Chile")[1])[0]
    out = page.read_form("Chile", b["id"])[1]
    assert (out["form"]["fields"].get("bid_strategy"), out["form"]["fields"].get("target_cpa")) == fields
    assert [k for k in b["missing"] if k in ("bid_strategy", "target_cpa")] == missing and out["missing"] == b["missing"]


def test_a_strategy_left_out_of_an_older_record_is_not_guessed(world):
    rec = record(omitted_fields=["form.fields.bid_strategy", "form.fields.target_cpa"])
    world["data"]["records"] = [{"person": "x", "build": rec}]
    assert builds(page.read("Chile")[1])[0]["missing"] == ["ad_1_creative_file"]           # известна из самой кампании
    rec["campaign"].update(bid_strategy=None)
    page._memory.clear()
    assert builds(page.read("Chile")[1])[0]["missing"] == ["bid_strategy", "ad_1_creative_file"]


@pytest.mark.parametrize("spec, shown, fields, missing", [
    ({"bid_strategy": "COST_CAP"}, ("COST_CAP", None), ("COST_CAP", ""), ["page_id", "pixel_id", "target_cpa"]),
    ({"bid_strategy": "COST_CAP", "target_cpa": "15"}, ("COST_CAP", 15.0), ("COST_CAP", "15"), ["page_id", "pixel_id"]),
    ({"bid_strategy": ""}, (None, None), ("", ""), ["page_id", "pixel_id", "bid_strategy"])])
def test_a_restored_campaign_names_the_target_it_does_not_know(world, spec, shown, fields, missing):
    row = spec_row()
    row["spec"].update(spec)
    world["data"]["specs"] = [row]
    world["df"] = stats({"Account Alias": "UA-9", "Adset Name": "CL_Nvi_iOS_Video_T1_35_2.12"})
    b = builds(page.read("Chile")[1])[0]
    assert ((b["bid_strategy"], b["target_cpa"]), b["missing"]) == (shown, missing)
    f = page.read_form("Chile", b["id"])[1]["form"]["fields"]
    assert (f["bid_strategy"], f["target_cpa"]) == fields


def test_saved_form_has_no_dates_and_keeps_the_rest(world):
    world["data"]["records"] = [{"person": "Buyer Two", "build": record()}]
    build_id = builds(page.read("Chile")[1])[0]["id"]
    status, out = page.read_form("Chile", build_id)
    assert status == 200 and out["id"] == build_id and out["missing"] == ["ad_1_creative_file"]
    f = out["form"]["fields"]
    changed = {k: v for k, v in f.items() if v != FORM["fields"][k]}
    assert changed == {"name": "CL_Nvi_iOS_Image_T1_35", "name_override": "Own", "adset_0_name": "S", "start_time": "", "adset_1_start_time": "",
                       "ad_1_creative_file": ""}
    assert set(f) == set(FORM["fields"]) and out["form"]["shown"] == FORM["shown"] and out["form"]["ads"] == 2
    assert page.read_form("Chile", "nope")[0] == 404


def test_fields_left_out_of_the_record_are_named(world):
    form = {**FORM, "fields": {**FORM["fields"], "budget_type": "lifetime", "end_time": "2026-12-30T10:00"}}
    world["data"]["records"] = [{"person": "x", "build": record(form=form, omitted_fields=["form.fields.new_thing", "campaign.x"])}]
    b = builds(page.read("Chile")[1])[0]
    assert b["missing"] == ["new_thing", "end_time", "ad_1_creative_file"]
    # Форма не сохранилась (слишком большая запись): карточка собирается из состава.
    page._memory.clear()
    world["data"]["records"] = [{"person": "x", "build": record(form=None)}]
    out = page.read_form("Chile", builds(page.read("Chile")[1])[0]["id"])[1]
    f = out["form"]["fields"]
    assert (f["ad_0_tbody2"], f["ad_0_creative_file"], f["targeting"], f["age"], f["asset"]) == ("Body 2", "MX/2175_1.png", "Forex, Trading", "35", "Nvidia")
    assert out["missing"] == ["page_id", "pixel_id", "ad_1_creative_file"]


def test_old_campaign_is_partly_restored_and_names_what_is_missing(world):
    world["data"]["specs"] = [spec_row(published_as="CL_Nvi_iOS_Video_T1_35_2.12 copy 2")]
    world["df"] = stats({"Account Alias": "UA-9", "Adset Name": "CL_Nvi_iOS_Video_T1_35_2.12 copy 2", "Ad Title": "2543 1 - Story"})
    b = builds(page.read("Chile")[1])[0]
    assert (b["partly_restored"], b["missing"], b["name"]) == (True, ["page_id", "pixel_id"], "CL_Nvi_iOS_Video_T1_35")
    ad = b["adsets"][0]["ads"][0]
    assert ad["creative"]["in_library"] and ad["creative"]["name"] == "1_es_2543_story.mp4" and ad["totals"]["ftds"] == 2
    f = page.read_form("Chile", b["id"])[1]["form"]
    assert f["fields"] == {
        "asset": "Nvidia", "adset_count": "1", "page_id": "", "pixel_id": "", "budget_type": "daily", "budget": "40",
        "targeting": "Forex [AND] Trading, Gold", "os": "iOS", "age": "35", "language": "Spanish", "languages": "", "gender": "", "device": "",
        "os_min": "", "destination": "website", "adset_0_name": "", "ad_0_adset": "0", "ad_0_text_mode": "typed", "ad_0_tname": "Story",
        "ad_0_creative_type": "Video", "ad_0_creative_file": "V/1_es_2543_story.mp4", "ad_0_cta": "LEARN_MORE", "ad_0_tbody1": "Old body",
        "ad_0_thead1": "H1", "ad_0_thead2": "H2", "ad_0_tdesc1": "D", "ad_count": "1", "name_override": ""}
    assert f["ads"] == 1 and f["shown"]["targeting"] == f["hint"] == "Forex [AND] Trading, Gold"


def test_language_of_the_second_ad_set_of_an_old_campaign_is_not_known(world):
    row = spec_row()
    row["spec"]["adsets"].append({**row["spec"]["adsets"][0], "index": 2, "name": "Second", "languages": ["German"]})
    row["spec"]["ads"].append({**row["spec"]["ads"][0], "index": 2})
    world["data"]["specs"] = [row]
    world["df"] = stats({"Account Alias": "UA-9", "Adset Name": "Second"})
    b = builds(page.read("Chile")[1])[0]
    assert b["missing"] == ["page_id", "pixel_id", "adset_1_language"]
    assert [s["summary"].rsplit(" · ", 1)[1] for s in b["adsets"]] == ["Spanish", "German"]
    f = page.read_form("Chile", b["id"])[1]["form"]["fields"]
    assert (f["language"], f["adset_1_language"], f["adset_1_languages"]) == ("Spanish", "", "German")
    first, second = (s.audience for s in page.from_spec(row).adsets)
    s = row["spec"]["adsets"][1]
    assert first == page._audience(row["spec"]["adsets"][0], "Spanish")
    assert second not in (page._audience(s, "Spanish"), page._audience(s))


def test_the_first_publication_of_a_completed_campaign_is_used(world):
    saved = {"person": "x", "build": record()}
    world["data"]["records"], world["data"]["specs"] = [saved], [spec_row()]
    world["df"] = stats({"Date": "2026-12-01"}, {}, {"Account Alias": "UA-9", "Adset Name": "CL_Nvi_iOS_Video_T1_35_2.12", "Date": "2026-11-28"},
                        {"Account Alias": "UA-9", "Adset Name": "CL_Nvi_iOS_Video_T1_35_2.12"})
    assert builds(page.read("Chile")[1]) == []                 # строки раньше дозаливки
    page._memory.clear()
    saved["first_published_at"] = "2026-12-01T10:00:00.000Z"
    world["data"]["specs"][0]["first_published_at"] = "2026-11-28T10:00:00.000+00:00"
    assert [b["totals"]["ftds"] for b in builds(page.read("Chile")[1])] == [4, 4]


def test_a_launch_of_any_age_is_asked_for(world, monkeypatch):
    monkeypatch.setattr(page, "_today", lambda _df: date(2027, 6, 1))
    page.read("Chile")
    assert world["calls"][0].endswith("&from=2026-10-30&to=2027-06-02")


def test_old_campaign_without_file_or_ad_set_of_an_ad(world, monkeypatch):
    row = spec_row(name="My offer 2.12.2026")
    row["spec"]["adsets"].append({**row["spec"]["adsets"][0], "index": 2, "name": "Second", "age_max": 50, "destination": "instant_form"})
    row["spec"]["ads"] += [{**row["spec"]["ads"][0], "index": i, "name": f"9999 {i} - Story"} for i in (2, 3)]
    world["data"]["specs"] = [row]
    world["df"] = stats({"Account Alias": "UA-9", "Adset Name": "My offer 2.12.2026", "Ad Title": "2543 1 - Story"})
    b = builds(page.read("Chile")[1])[0]
    assert b["missing"] == ["page_id", "pixel_id", "adset_1_language", "adset_1_age", "ad_0_adset", "ad_1_adset", "ad_2_adset", "ad_1_creative_file", "ad_2_creative_file"]
    assert b["totals"]["ftds"] == 2 and b["adsets"][0]["ads"][0]["totals"] is None       # набор объявления не известен
    f = page.read_form("Chile", b["id"])[1]["form"]["fields"]
    assert (f["name_override"], f["adset_0_name"], f["adset_1_name"]) == ("My offer", "", "Second")
    # Библиотека не читается: о файлах сказать нечего, но в карточке их нет.
    monkeypatch.setattr(page, "library", lambda: None)
    assert "ad_0_creative_file" in builds(page.read("Chile")[1])[0]["missing"]


def test_an_old_campaign_without_its_final_name_matches_nothing(world):
    world["data"]["specs"] = [{**spec_row(), "name": ""}]
    world["df"] = stats({"Account Alias": "UA-9", "Adset Name": "CL_Nvi_iOS_Video_T1_35_2.12"})
    assert page.read("Chile")[1]["assets"] == []


@pytest.mark.parametrize("status", [0, 404, 500, 403])
def test_silent_or_old_hub_is_said_and_the_last_copy_is_used(world, status):
    world["data"]["specs"] = [spec_row()]
    world["df"] = stats({"Account Alias": "UA-9", "Adset Name": "CL_Nvi_iOS_Video_T1_35_2.12"})
    full = page.read("Chile")[1]
    page._memory.clear()
    world["status"], world["data"] = status, None
    out = page.read("Chile")[1]
    assert out == {**full, "incomplete": True} and len(builds(out)) == 1
    # Копии нет: список пуст, но не «билдов нет».
    page._forget(ME)
    empty = page.read("Chile")[1]
    assert (empty["state"], empty["incomplete"], empty["assets"]) == ("ok", True, [])


def test_records_the_hub_has_not_taken_yet_are_shown_to_their_person(world, queue):  # noqa: F811
    world["status"], world["data"] = 404, None
    br._write(queue / "a.json", {"owner": ME, "record": record()})
    br._write(queue / "b.json", {"owner": OTHER, "record": record(2, "UA-2")})
    world["df"] = stats({}, {"Account Alias": "UA-2"})
    out = page.read("Chile")[1]
    assert out["incomplete"] and [b["launches"] for b in builds(out)] == [1]
    assert [p["name"] for p in out["people"]] == ["buyer.one"]


def test_a_cut_answer_is_incomplete(world):
    world["data"]["truncated"] = True
    assert page.read("Chile")[1]["incomplete"] is True


def test_missing_statistics_are_said(world):
    world["df"] = None
    world["data"]["records"] = [{"person": "x", "build": record()}]
    status, out = page.read("Chile")
    assert (status, out["state"], out["assets"]) == (200, "stats_unavailable", [])
    assert page.read_form("Chile", "x")[0] == 503


def test_nothing_without_sign_in(world, monkeypatch):
    world["data"]["records"] = [{"person": "x", "build": record()}]
    world["email"] = OTHER                                   # на машине вошёл другой человек
    for fn in (lambda: page.read("Chile"), lambda: page.read_form("Chile", "x")):
        assert fn() == (401, {"error": page.SIGN_IN})
    assert world["calls"] == []
    world["email"] = ME
    assert builds(page.read("Chile")[1])
    page._memory.clear()
    world["status"], world["data"] = 401, {"error": "unauthorized"}         # отключён: и копии больше нет
    assert page.read("Chile") == (401, {"error": page.SIGN_IN})
    assert list((world["folder"] / "best_builds").glob("*.json")) == []
    monkeypatch.setattr(ua, "load_key", lambda: "")
    assert page.read("Chile")[0] == 401
    monkeypatch.setattr(web_child, "web_user", lambda: OTHER)
    monkeypatch.setattr(ua, "load_key", lambda: KEY)
    assert page.read("Chile")[0] == 401


def test_routes_are_get_only_and_answer_in_plain_words(world, monkeypatch):
    import httpx
    from src.web.app import app

    async def get(path, **params):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:9090") as client:
            return await client.get(path, params=params)

    world["data"]["records"] = [{"person": "x", "build": record()}]
    ok = asyncio.run(get("/api/best-builds", country="Chile"))
    assert ok.status_code == 200 and "no-store" in ok.headers["Cache-Control"]
    form = asyncio.run(get("/api/best-builds/form", country="Chile", id=builds(ok.json())[0]["id"]))
    assert form.status_code == 200 and form.json()["form"]["fields"]["budget"] == "50"
    assert asyncio.run(get("/api/best-builds")).json() == {"error": "Choose a country."}
    monkeypatch.setattr(page, "read", lambda _c: 1 / 0)
    broken = asyncio.run(get("/api/best-builds", country="Chile"))
    assert (broken.status_code, broken.json()) == (500, {"error": "Best builds could not be read. Try again in a minute."})
    paths = {getattr(r, "path", ""): r.methods for r in app.routes if "best-builds" in getattr(r, "path", "")}
    assert paths == {"/api/best-builds": {"GET"}, "/api/best-builds/form": {"GET"}}


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_a_published_campaign_restored_from_events_has_the_same_composition_and_no_link(world, queue, tmp_path, monkeypatch):  # noqa: F811
    """Настоящий план публикации: запись ACL-3532 и событие publish.spec, прошедшее отбор полей хаба, дают один состав.

    Билдов при этом два: наборов несколько, а язык второго в событии не записан."""
    draft = _two_sets(tmp_path)
    draft.ad_sets[0].ads[0].ad_body = f"Go {LINK} token"
    pub = _publisher(FakeMeta())
    assert not pub.publish_draft(draft)["error"]
    (saved,) = records(queue)
    plan = cr.plan_from_draft(draft)
    code = f"""import {{ pick, SPEC, RECORD }} from "{(ROOT / 'deploy/acl-hub/src/build_history.js').as_uri()}";
import {{ readFileSync }} from "node:fs";
const x = JSON.parse(readFileSync(process.argv[2], "utf8"));
console.log(JSON.stringify([pick(x[0], SPEC, x[0].link.domain), pick(x[1], RECORD)]));"""
    (tmp_path / "pick.mjs").write_text(code, "utf-8")
    (tmp_path / "in.json").write_text(json.dumps([spec_payload(plan, None), saved]), "utf-8")
    done = subprocess.run(["node", str(tmp_path / "pick.mjs"), str(tmp_path / "in.json")], capture_output=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    spec, kept = json.loads(done.stdout)
    media = {str(a["index"]): {"file_md5": a["file_md5"]} for s in saved["ad_sets"] for a in s["ads"]}
    old = {"person": "Blake", "account_name": "Other", "campaign_id": "5", "name": spec["campaign_name"],
           "published_at": saved["published_at"], "spec": spec, "media": media}
    world["data"].update(records=[{"person": "One", "build": kept}], specs=[old])
    names = [s["name"] for s in saved["ad_sets"]]
    at = {"Country Final": "Mexico", "Date": time.strftime("%Y-%m-%d")}
    world["df"] = stats(*({**at, "Account Alias": a, "Adset Name": n} for a in ("Test", "Other") for n in names))
    monkeypatch.setattr(page, "_today", lambda _df: date.today() + timedelta(days=5))
    out = page.read("Mexico")[1]
    # Язык второго набора в событии не записан: наборов два, поэтому это не доказанно тот же билд.
    found = builds(out)
    assert sorted((b["partly_restored"], b["launches"], b["totals"]["ftds"]) for b in found) == [(False, 1, 4), (True, 1, 4)]
    one, two = page.from_record("x", kept), page.from_spec(old)
    assert one.adsets[0].audience == two.adsets[0].audience and one.adsets[1].audience != two.adsets[1].audience
    assert [ad.md5 for s in one.adsets for ad in s.ads] == [ad.md5 for s in two.adsets for ad in s.ads]
    br._files(queue)[0].unlink()
    page._memory.clear()
    world["data"]["records"] = []
    restored = page.read("Mexico")[1]
    assert builds(restored)[0]["partly_restored"] is True
    form = page.read_form("Mexico", builds(restored)[0]["id"])[1]
    text = json.dumps([out, restored, form, world["data"]])
    for secret in ("abc123", "secretsub", "sub1", "zzz999", "fbclid", str(tmp_path), "param_hashes"):
        assert secret not in text, secret


@pytest.mark.parametrize("name, plain", [
    ("KW_TRL_MIX2_all_30+_1.11", "KW_TRL_MIX2_all_30+"), ("PE_BCP_SCH_35+14.11.2026", "PE_BCP_SCH_35+"), ("UAE_AI_30+_1.12.26 copy 4", "UAE_AI_30+"),
    ("CL_10-1.11.2026_x", "CL_x"), ("CL_5.11.2026 - iOS", "CL iOS"), ("Lot 1.5", "Lot 1.5"), ("Gold 1.10", "Gold 1.10"), ("12.11.2026", "12.11.2026")])
def test_name_without_its_date(name, plain):
    assert page.dateless(name) == plain


def test_library_gives_only_the_one_file_that_fits():
    lib = page.Library([("A/x.png", "x.png"), ("B/x.png", "x.png"), ("A/2175_1.png", "2175_1.png"), ("B/2175_1.mp4", "2175_1.mp4"),
                        ("drive:s1", "y.png")])
    assert lib.find("a\\X.png", "", "") == ("A/x.png", "x.png")      # linux-ok: a saved reference, not a path on disk
    assert lib.find("x.png", "", "") is None and lib.find("C/x.png", "x.png", "") is None
    assert lib.find("drive:old", "y.png", "") == ("drive:s1", "y.png")
    assert lib.find("", "", "2175 1|video") == ("B/2175_1.mp4", "2175_1.mp4")
    assert lib.find("", "", "2175|image") is None


def _on_disk(root, files):
    for name, data in files.items():
        (root / name).parent.mkdir(exist_ok=True)
        (root / name).write_bytes(data)
    return page.Library([(n, n.rsplit("/", 1)[-1]) for n in files], root)


def test_library_uses_the_known_hash(tmp_path, monkeypatch):
    md5 = lambda data: hashlib.md5(data).hexdigest()  # noqa: E731, S324
    lib = _on_disk(tmp_path, {"A/2543_1.mp4": b"one", "B/2543_1.mp4": b"two", "C/9_1.png": b"nine", "D/w.webp": b"RIFF0000WEBPVP8 "})
    label = "2543 1|video"
    assert lib.find("", "", label) is None
    assert lib.find("", "", label, md5(b"two")) == ("B/2543_1.mp4", "2543_1.mp4")
    assert lib.find("A/2543_1.mp4", "2543_1.mp4", "", md5(b"two")) == ("B/2543_1.mp4", "2543_1.mp4")     # по пути теперь другой файл
    assert lib.find("", "", label, md5(b"other")) is None
    assert lib.find("C/9_1.png", "9_1.png", "", md5(b"other")) is None                 # единственный, но доказанно не тот
    assert lib.find("D/w.webp", "w.webp", "", md5(b"sent as png")) == ("D/w.webp", "w.webp")   # в Meta ушла копия: не доказать
    # Прочитать за раз больше предела нельзя: файл остаётся найденным по имени.
    page._hashes.clear()
    lib.left = 2
    assert lib.find("C/9_1.png", "9_1.png", "", md5(b"other")) == ("C/9_1.png", "9_1.png")
    assert page.Library([("drive:a", "9_1.png")]).find("", "9_1.png", "", md5(b"other")) == ("drive:a", "9_1.png")


@pytest.mark.parametrize("known", [True, False])
def test_a_personal_drive_file_is_never_replaced_by_one_of_the_same_name(world, monkeypatch, known):
    mine = "gdrive:abc.0123456789abcdef/2175_1.png"
    lib = page.Library([("MX/2175_1.png", "2175_1.png")])
    assert lib.find(mine, "2175_1.png", "2175 1|image") is None and lib.find(mine, "", "") is None
    if not known:
        monkeypatch.setattr(page, "library", lambda: None)                 # библиотека не читается: ссылка тоже не остаётся
    rec = record(form={**FORM, "fields": {**FORM["fields"], "ad_0_creative_file": mine, "ad_0_creative_file_vertical": mine}})
    rec["ad_sets"][0]["ads"][0]["file_ref"] = mine
    world["data"]["records"] = [{"person": "Buyer One", "build": rec}]
    b = builds(page.read("Chile")[1])[0]
    assert {"ad_0_creative_file", "ad_0_creative_file_vertical"} <= set(b["missing"])
    creative = b["adsets"][0]["ads"][0]["creative"]
    assert (creative["name"], creative["in_library"], creative["preview_url"]) == ("2175_1.png", False, None)
    assert "gdrive:" not in json.dumps(page.read_form("Chile", b["id"])[1]["form"])


def test_a_replaced_library_file_is_named_missing(world, tmp_path, monkeypatch):
    root = tmp_path / "library"
    root.mkdir()
    lib = _on_disk(root, {"MX/2175_1.png": b"replaced"})
    monkeypatch.setattr(page, "library", lambda: lib)
    world["data"]["records"] = [{"person": "x", "build": record()}]
    b = builds(page.read("Chile")[1])[0]
    assert b["missing"] == ["ad_0_creative_file", "ad_1_creative_file"] and not b["adsets"][0]["ads"][0]["creative"]["in_library"]
    out = page.read_form("Chile", b["id"])[1]
    assert out["form"]["fields"]["ad_0_creative_file"] == "" and out["missing"] == b["missing"]


def test_only_a_file_that_goes_out_unchanged_is_refused(tmp_path, monkeypatch):
    lib = _on_disk(tmp_path, {"V/9_1.mp4": b"nine"})
    assert lib.find("", "9_1.mp4", "", "0" * 32) is None
    monkeypatch.setenv("ACL_VIDEO_COMPRESS_ABOVE_MB", "0.000001")        # порог сжатия - из настройки, не постоянный
    assert lib.find("", "9_1.mp4", "", "0" * 32) == ("V/9_1.mp4", "9_1.mp4")


@pytest.mark.parametrize("attribute, read", [(0x1000, False), (0x400000, False), (0x20, True)])
def test_a_file_that_is_only_online_is_not_read(tmp_path, monkeypatch, attribute, read):
    lib = _on_disk(tmp_path, {"V/9_1.mp4": b"nine"})
    page._hashes.clear()
    opened = []
    real = Path.open
    monkeypatch.setattr(Path, "stat", lambda self, **_kw: SimpleNamespace(st_size=4, st_mtime_ns=1, st_file_attributes=attribute))
    monkeypatch.setattr(Path, "open", lambda self, *a, **kw: opened.append(self) or real(self, *a, **kw))
    found = lib.find("", "9_1.mp4", "", "0" * 32)
    monkeypatch.undo()
    page._hashes.clear()
    assert (bool(opened), found) == (read, None if read else ("V/9_1.mp4", "9_1.mp4"))


def test_the_form_checks_every_file_of_its_build(world, tmp_path, monkeypatch):
    root = tmp_path / "library"
    root.mkdir()
    lib = _on_disk(root, {"MX/2175_1.png": b"replaced"})
    lib.left = 0
    monkeypatch.setattr(page, "library", lambda: lib)
    world["data"]["records"] = [{"person": "x", "build": record()}]
    b = builds(page.read("Chile")[1])[0]
    assert b["missing"] == ["ad_1_creative_file"]              # список свой предел чтения исчерпал: файл - по имени
    assert page.read_form("Chile", b["id"])[1]["missing"] == ["ad_0_creative_file", "ad_1_creative_file"]


def test_a_row_without_a_currency_is_in_the_usual_one(world):
    world["data"]["records"] = [{"person": "x", "build": record()}]
    world["df"] = stats({"_stats_currency_code": ""}, {"_stats_currency_code": None}, {})
    assert builds(page.read("Chile")[1])[0]["totals"]["spend"] == 300.0
    world["df"] = stats({"_stats_currency_code": ""}, {"_stats_currency_code": "EUR"})
    assert builds(page.read("Chile")[1])[0]["totals"]["spend"] is None


def test_library_lists_the_creatives_folder(tmp_path, monkeypatch):
    (tmp_path / "MX").mkdir()
    (tmp_path / "MX" / "a.png").write_bytes(b"x")
    monkeypatch.setattr("config.paths.get_creatives_root", lambda: str(tmp_path))
    assert page.library().find("MX/a.png", "", "") == ("MX/a.png", "a.png")


def test_loaded_statistics_never_builds(monkeypatch):
    from src.web import cache

    monkeypatch.setattr(cache, "_build_locked", lambda *a, **k: pytest.fail("built"))
    monkeypatch.setitem(cache._CACHE, "entry", None)
    assert cache.loaded_statistics() is None
    df = stats({})
    monkeypatch.setitem(cache._CACHE, "entry", (("old", 1), {"another manager": {}}, df, []))
    assert cache.loaded_statistics() is df


def test_today_is_the_day_of_the_statistics():
    assert page._today(stats({"_stats_timezone": "Pacific/Kiritimati"})) - page._today(stats({"_stats_timezone": "Pacific/Pago_Pago"})) >= timedelta(days=1)

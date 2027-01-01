"""ACL-1819: pre-flight audit билдера — одна таблица правил, гейт Publish, паритет.

Ни Meta, ни Multilogin здесь не трогаются: Graph — `FakeMeta` в памяти, страница —
Node на живом коде шаблона (`tests/preflight_harness.cjs`, `tests/preflight_gate_harness.cjs`).
Проверяется:
* таблица правил одна: JSON рядом с модулем равен экспорту, страница получает её же,
  у каждого правила есть всё нужное для строки карточки;
* фикстуры на каждую проверку (ok / warning / error) и паритет: Python
  (`evaluate_client`) и JS (`cbPreflight.evaluate`) дают одинаковые вердикты;
* серверные вердикты через создателя (страница, пиксель, форма, страна, язык,
  интересы, файл, лимиты, вертикаль, бюджет, существующая кампания, кабинет);
* аудит ничего не пишет в Meta (клиент без права записи, ни одного POST);
* гейт Publish: клиентская ошибка блокирует, серверная — после обновления проверок,
  предупреждения не блокируют; RPA — только клиентские; мутационная проверка гейта.
"""
from __future__ import annotations

import copy
import json
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.fb_api import creator as cr  # noqa: E402
from src.fb_api import graph as g  # noqa: E402
from src.fb_api import preflight_rules as pf  # noqa: E402
from src.keitaro.fb_query import FB_PAIRS, FB_QUERY, TRACKER_RE  # noqa: E402
from tests.test_acl1761_api_create import ACT, _draft  # noqa: E402
from tests.test_acl1761_plan_check import _read_session  # noqa: E402
from tests.test_acl1775_instant_forms import ARCHIVED, FORM, FormMeta  # noqa: E402

TPL = ROOT / "src" / "web" / "templates" / "report.html"


def _node() -> str:
    node = shutil.which("node")
    if not node:
        pytest.skip("нет node — исполнить код страницы нечем")
    return node


def _harness(mode: str, payload: dict, template: Path = TPL) -> dict:
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
        json.dump(payload, fh)
        path = fh.name
    try:
        r = subprocess.run([_node(), str(ROOT / "tests" / "preflight_harness.cjs"), str(template), mode, path],
                           capture_output=True, text=True, encoding="utf-8", timeout=60)
    finally:
        Path(path).unlink(missing_ok=True)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


# ───────────────────────────── одна таблица правил ─────────────────────────────

def test_the_json_next_to_the_module_is_the_export():
    assert pf.JSON_PATH.read_text(encoding="utf-8") == pf.export_json(), \
        "preflight_rules.json отстал от таблицы: пересоздать pf.export_json()"


def test_every_rule_has_what_a_card_line_needs():
    ids = [r["id"] for r in pf.RULES]
    assert len(ids) == len(set(ids))
    for r in pf.RULES:
        assert r["label"] and r["hint"] and r["severity"] in (pf.ERROR, pf.WARNING)
        assert r["side"] in ("client", "server") and r["applies"] in ("always", "website", "instant_form")
        assert set(r["field"]) == {"sel", "level"} and r["field"]["level"] in ("campaign", "adset", "ad")
        assert r["label"].isascii() and r["hint"].isascii(), "UI на английском"


def test_the_page_gets_the_same_table():
    page = TPL.read_text(encoding="utf-8")
    assert "window.CB_PREFLIGHT_RULES = {{ (preflight_rules_json or {}) | tojson }}" in page
    from src.web import app as web

    assert web._preflight_rules() == pf.export_rules()


def test_every_server_rule_is_produced_by_the_server_and_every_client_rule_by_the_client(tmp_path):
    meta = AuditMeta()
    d = _draft(tmp_path, ads=1)
    _vertical(d)
    out = _audit(meta, d)
    produced = {v["rule"] for v in out.audit}
    assert produced == {r["id"] for r in pf.RULES if r["side"] == "server" and r["applies"] != "instant_form"}
    inp = _ok_input()
    inp_i = {**inp, "destination": "instant_form", "ads": [{**inp["ads"][0], "form_id": "7"}]}
    got = {v["rule"] for v in pf.evaluate_client(inp)} | {v["rule"] for v in pf.evaluate_client(inp_i)}
    assert got == {r["id"] for r in pf.RULES if r["side"] == "client"}


# ───────────────────────────── клиентские правила: фикстуры и паритет ─────────────────────────────

def _ok_input() -> dict:
    return {"destination": "website", "objective": "leads", "link": "https://track.example.com/c?sub=1",
            "country": "Mexico", "budget": "20", "age_min": 35, "age_max": 35,
            "ads": [{"name": "1000 - Text0", "file": "1000_img.png", "form_id": "", "body": "Body text",
                     "headline": "Short headline", "cta": "LEARN_MORE"},
                    {"name": "1001 - Text1", "file": "1001_img.png", "form_id": "", "body": "Another body",
                     "headline": "Other headline", "cta": "LEARN_MORE"}]}


def _with(**over) -> dict:
    inp = _ok_input()
    for k, v in over.items():
        inp[k] = v
    return inp


def _ad(i: int, **over) -> list:
    ads = copy.deepcopy(_ok_input()["ads"])
    ads[i].update(over)
    return ads


#: имя фикстуры -> (вход, правило, ожидаемый статус, ожидаемые объявления)
CLIENT_CASES: dict[str, tuple[dict, str, str, list[int]]] = {
    "country_ok": (_with(), "country_set", "ok", []),
    "country_empty": (_with(country=" "), "country_set", "error", []),
    "link_ok": (_with(), "link_https", "ok", []),
    "link_empty": (_with(link=""), "link_https", "error", []),
    "link_http": (_with(link="http://track.example.com/c?sub=1"), "link_https", "error", []),
    "link_malformed": (_with(link="https://nodot"), "link_https", "error", []),
    "link_spaces": (_with(link="https://track.example.com/a b"), "link_https", "error", []),
    "tracking_ok": (_with(), "link_tracking", "ok", []),
    "tracking_missing": (_with(link="https://track.example.com/c"), "link_tracking", "warning", []),
    "tracking_unknown_when_link_broken": (_with(link="nope"), "link_tracking", "unknown", []),
    # ACL-3124: a Keitaro link is fixed by publish (ok); foreign adset_id / ad_id cannot be fixed (error).
    "keitaro_bare": (_with(link="https://tkr.example.com/AbC"), "link_tracking", "ok", []),
    "keitaro_partial": (_with(link="https://tkr.example.com/AbC?utm_source=x&adset_id={{adset.id}}"),
                        "link_tracking", "ok", []),
    "keitaro_empty_values": (_with(link="https://tkr.example.com/AbC/?adset_id=&ad_id=#f"), "link_tracking", "ok", []),
    "keitaro_full": (_with(link="https://tkr.example.com/AbC?" + FB_QUERY), "link_tracking", "ok", []),
    "keitaro_foreign_adset": (_with(link="https://tkr.example.com/AbC?adset_id=1"), "link_tracking", "error", []),
    "keitaro_foreign_ad": (_with(link="https://TKR.example.com/AbC?" + FB_QUERY.replace("ad_id={{ad.id}}", "ad_id=7")),
                           "link_tracking", "error", []),
    "keitaro_repeated_ad_id": (_with(link="https://tkr.example.com/AbC?" + FB_QUERY + "&ad_id=123"),
                               "link_tracking", "error", []),
    "keitaro_two_segments_is_not_keitaro": (_with(link="https://tkr.example.com/a/b"), "link_tracking", "warning", []),
    "media_ok": (_with(), "media_chosen", "ok", []),
    "media_missing": (_with(ads=_ad(1, file="")), "media_chosen", "error", [2]),
    # ACL-1774: до 5 текстов и вертикальный файл только рядом с основным.
    "texts_ok": (_with(), "texts_limit", "ok", []),
    "texts_six_bodies": (_with(ads=_ad(0, bodies=[f"b{i}" for i in range(6)])), "texts_limit", "error", [1]),
    "vertical_ok": (_with(ads=_ad(0, vertical_file="1000_story.png")), "vertical_needs_main", "ok", []),
    "vertical_without_main": (_with(ads=_ad(1, file="", vertical_file="1001_story.png")),
                              "vertical_needs_main", "error", [2]),
    # Живой 2026-10-14: несколько текстов вместе с вертикальным файлом - отказ Meta; без него - отдельный набор.
    # ACL-2611: several texts with a Stories / Reels file are allowed (labelled feed); the Dynamic Creative rule skips them.
    "texts_vertical_combo_with_headline_ok": (_with(ads=_ad(0, vertical_file="1000_story.png", bodies=["a", "b"])),
                                              "feed_texts", "ok", []),
    # ACL-3080 (Q3, owner 2026-12-06): several texts next to other ads go as a labelled feed, not a
    # one-ad Dynamic Creative set. ACL-3121: a missing headline no longer blocks (one empty headline, as Ads Manager).
    "several_texts_same_text_ok": (_with(ads=_ad(0, headline="", bodies=["a", "a "])), "feed_texts", "ok", []),
    "several_texts_two_ads_with_headline_ok": (_with(ads=_ad(0, bodies=["a", "b"])), "feed_texts", "ok", []),
    "several_texts_two_ads_no_headline_ok": (_with(ads=_ad(0, headline="", bodies=["a", "b"])), "feed_texts", "ok", []),
    "several_descriptions_two_ads_no_headline_ok": (_with(ads=_ad(0, headline="", descriptions=["a", "b"])),
                                                    "feed_texts", "ok", []),
    "several_texts_alone_no_headline_ok": (_with(ads=_ad(0, headline="", bodies=["a", "b", "c", "d", "e"])[:1]),
                                           "feed_texts", "ok", []),
    # ACL-3121: a Website labelled feed needs neither a primary text (ACL-2474) nor a headline - never blocked.
    "feed_texts_ok_plain": (_with(), "feed_texts", "ok", []),
    "feed_texts_ok_multi": (_with(ads=_ad(0, bodies=["a", "b"], headlines=["h"])), "feed_texts", "ok", []),
    # ACL-3030: one text with a Stories / Reels file and no headline goes out with one empty headline - not blocked.
    "feed_texts_vertical_no_headline": (_with(ads=_ad(0, vertical_file="v.png", headline="", headlines=[])),
                                        "feed_texts", "ok", []),
    "feed_texts_multi_vertical_no_headline_ok": (_with(ads=_ad(0, vertical_file="v.png", bodies=["a", "b"], headline="",
                                                               headlines=[])), "feed_texts", "ok", []),
    # ACL-2474: без основного текста, но с заголовком Meta принимает ленту (живой прогон 08.11) - не ошибка.
    "feed_texts_vertical_no_body_ok": (_with(ads=_ad(1, vertical_file="v.png", body="", bodies=[])),
                                       "feed_texts", "ok", []),
    "feed_texts_vertical_no_text_at_all": (_with(ads=_ad(0, vertical_file="v.png", body="", bodies=[], headline="", headlines=[])),
                                           "feed_texts", "ok", []),
    # ACL-3080 (Q3): next to another ad this is the labelled feed; ACL-3121: it goes without a headline too.
    "feed_texts_multi_no_headline_ok": (_with(ads=_ad(0, bodies=["a", "b"], headline="", headlines=[])),
                                        "feed_texts", "ok", []),
    "feed_texts_multi_no_headline_alone_ok": (_with(ads=_ad(0, bodies=["a", "b"], headline="", headlines=[])[:1]),
                                              "feed_texts", "ok", []),
    # ACL-3080 (Q4): a labelled feed in Stories / Reels shows only text 1 and headline 1 - a grey note.
    "texts_stories_first_ok": (_with(), "texts_stories_first", "ok", []),
    "texts_stories_first_vertical": (_with(ads=_ad(0, vertical_file="v.png", bodies=["a", "b"])),
                                     "texts_stories_first", "warning", [1]),
    # ACL-2584: an Instant Form ad without a headline goes out with an empty one (Ads Manager HAR): a warning, not a block.
    "feed_texts_form_multi_no_headline": (_with(destination="instant_form", ads=_ad(
        0, form_id="7", vertical_file="v.png", bodies=["a", "b"], headline="", headlines=[])),
                                          "feed_texts", "warning", [1]),
    "feed_texts_form_vertical_no_headline": (_with(destination="instant_form", ads=_ad(
        0, form_id="7", vertical_file="v.png", headline="", headlines=[])), "feed_texts", "ok", []),
    "feed_texts_one_text_no_headline_ok": (_with(ads=_ad(0, headline="")), "feed_texts", "ok", []),
    # ACL-2528 (owner 2026-11-12): empty or title-only text 1 with texts 2..3 filled does not block; warning only.
    "feed_texts_empty_text1_ok": (_with(ads=_ad(0, body="", bodies=["", "b", "c"], headline="Head",
                                                headlines=["Head", "h2", "h3"])), "feed_texts", "ok", []),
    "several_texts_empty_text1_alone_ok": (_with(ads=_ad(0, body="", headline="", bodies=["", "b", "c"])[:1]),
                                           "feed_texts", "ok", []),
    "primary_empty_text1_warns": (_with(ads=_ad(0, body="", bodies=["", "b", "c"], headline="Head")),
                                  "primary_text", "warning", [1]),
    "primary_ok": (_with(), "primary_text", "ok", []),
    "primary_missing": (_with(ads=_ad(0, body="  ")), "primary_text", "warning", [1]),
    "headline_ok": (_with(), "headline", "ok", []),
    "headline_missing": (_with(ads=_ad(0, headline="")), "headline", "warning", [1]),
    "headline_40_ok": (_with(ads=_ad(0, headline="x" * 40)), "headline_len", "ok", []),
    "headline_41_warns": (_with(ads=_ad(0, headline="x" * 41)), "headline_len", "warning", [1]),
    "primary_125_ok": (_with(ads=_ad(0, body="y" * 125)), "primary_len", "ok", []),
    "primary_126_warns": (_with(ads=_ad(1, body="y" * 126)), "primary_len", "warning", [2]),
    "cta_ok": (_with(), "cta_allowed", "ok", []),
    "cta_wrong": (_with(ads=_ad(0, cta="SHOP_NOW")), "cta_allowed", "error", [1]),
    # ACL-1767: список кнопок по месту конверсии, устройства и старт набора.
    "cta_new_website_ok": (_with(ads=_ad(0, cta="CONTACT_US")), "cta_allowed", "ok", []),
    "cta_book_now_not_for_website_leads": (_with(ads=_ad(0, cta="BOOK_NOW")), "cta_allowed", "error", [1]),
    "cta_order_now_not_for_forms": (_with(destination="instant_form",
                                          ads=[{**a, "form_id": "7", "cta": "ORDER_NOW"} for a in _ok_input()["ads"]]),
                                    "cta_allowed", "error", [1, 2]),
    "devices_version_not_listed": (_with(os="iOS", os_min="99", device="mobile"), "devices_consistent", "error", []),
    "devices_ok": (_with(), "devices_consistent", "ok", []),
    "devices_ios_version_ok": (_with(os="iOS", os_min="14.0", device="mobile"), "devices_consistent", "ok", []),
    "devices_ios_desktop": (_with(os="iOS", device="desktop"), "devices_consistent", "error", []),
    "devices_version_needs_os": (_with(os="All", os_min="14"), "devices_consistent", "error", []),
    "devices_version_bad": (_with(os="Android", os_min="14.x"), "devices_consistent", "error", []),
    "start_empty_ok": (_with(), "start_time_valid", "ok", []),
    "start_future_ok": (_with(start_time="2026-10-20T10:00", now="2026-10-12T12:00"), "start_time_valid", "ok", []),
    # ACL-3044: прошедший старт (сегодня или раньше) - warning «Publish moves it», не ошибка.
    "start_earlier_today_moved": (_with(start_time="2026-10-12T08:00", now="2026-10-12T12:00"), "start_time_valid",
                                  "warning", []),
    "start_later_today_ok": (_with(start_time="2026-10-12T13:00", now="2026-10-12T12:00"), "start_time_valid", "ok", []),
    "start_bad_format": (_with(start_time="20.10.2026 10:00", now="2026-10-12T12:00"), "start_time_valid", "error", []),
    "start_in_the_past": (_with(start_time="2026-10-11T23:00", now="2026-10-12T12:00"), "start_time_valid", "warning", []),
    # ACL-1443: lifetime-бюджет - конец, расписание, обязательный старт.
    "life_end_ok": (_with(budget_type="lifetime", start_time="2026-10-20T10:00", end_time="2026-10-25T10:00",
                          now="2026-10-12T12:00"), "end_time_valid", "ok", []),
    "life_end_missing": (_with(budget_type="lifetime", start_time="2026-10-20T10:00", now="2026-10-12T12:00"),
                         "end_time_valid", "error", []),
    "life_end_before_start": (_with(budget_type="lifetime", start_time="2026-10-20T10:00",
                                    end_time="2026-10-20T10:00", now="2026-10-12T12:00"),
                              "end_time_valid", "error", []),
    "life_end_in_the_past": (_with(budget_type="lifetime", start_time="2026-10-01T10:00",
                                   end_time="2026-10-05T10:00", now="2026-10-12T12:00"), "end_time_valid", "error", []),
    "life_end_ignored_for_daily": (_with(), "end_time_valid", "ok", []),
    "life_start_required": (_with(budget_type="lifetime", end_time="2026-10-25T10:00", now="2026-10-12T12:00"),
                           "start_time_valid", "error", []),
    "life_schedule_ok": (_with(budget_type="lifetime", schedule=[{"days": [1, 2], "start_minute": 540, "end_minute": 720}]),
                         "schedule_valid", "ok", []),
    "life_schedule_none_ok": (_with(budget_type="lifetime"), "schedule_valid", "ok", []),
    "life_schedule_needs_lifetime": (_with(schedule=[{"days": [1], "start_minute": 0, "end_minute": 60}]),
                                     "schedule_valid", "error", []),
    "life_schedule_empty_grid": (_with(budget_type="lifetime", schedule=[{"days": [], "start_minute": 0, "end_minute": 60}]),
                                 "schedule_valid", "error", []),
    "life_schedule_half_hour": (_with(budget_type="lifetime", schedule=[{"days": [1], "start_minute": 30, "end_minute": 90}]),
                                "schedule_valid", "error", []),
    "budget_ok": (_with(), "budget_set", "ok", []),
    "budget_missing": (_with(budget=None), "budget_set", "error", []),
    "budget_zero": (_with(budget="0"), "budget_set", "error", []),
    "budget_text": (_with(budget="abc"), "budget_set", "error", []),
    "age_ok": (_with(), "age_range", "ok", []),
    "age_18_65_ok": (_with(age_min=18, age_max=65), "age_range", "ok", []),
    "age_17": (_with(age_min=17, age_max=40), "age_range", "error", []),
    "age_66": (_with(age_min=30, age_max=66), "age_range", "error", []),
    "age_min_over_max": (_with(age_min=50, age_max=40), "age_range", "error", []),
    "age_nan": (_with(age_min=None, age_max=None), "age_range", "error", []),
    "names_ok": (_with(), "ad_names_unique", "ok", []),
    "names_dup": (_with(ads=_ad(1, name="1000 - Text0")), "ad_names_unique", "warning", [2]),  # ACL-2538: a note, not a block
    "form_not_needed_for_website": (_with(), "form_chosen", None, []),
    "form_partly_missing": (_with(destination="instant_form", ads=_ad(0, form_id="7")), "form_chosen", "error", [2]),
    "form_all_ok": (_with(destination="instant_form",
                          ads=[{**a, "form_id": "7"} for a in _ok_input()["ads"]]), "form_chosen", "ok", []),
    "tpl_counts_as_a_chosen_form": (_with(destination="instant_form", ads=[
        {**a, "form_id": "", "template": {"privacy_url": "https://x.example.com/p", "contact_fields": ["email"]}}
        for a in _ok_input()["ads"]]), "form_chosen", "ok", []),
    "tpl_privacy_ok": (_with(destination="instant_form", ads=[
        {**a, "template": {"privacy_url": "https://x.example.com/p", "contact_fields": ["email"]}}
        for a in _ok_input()["ads"]]), "form_template_privacy", "ok", []),
    "tpl_privacy_http": (_with(destination="instant_form", ads=_ad(
        0, template={"privacy_url": "http://x.example.com/p", "contact_fields": ["email"]})),
        "form_template_privacy", "error", [1]),
    "tpl_privacy_missing": (_with(destination="instant_form", ads=_ad(
        1, template={"privacy_url": "", "contact_fields": ["email"]})), "form_template_privacy", "error", [2]),
    "tpl_contacts_ok": (_with(destination="instant_form", ads=[
        {**a, "template": {"privacy_url": "https://x.example.com/p", "contact_fields": ["phone"]}}
        for a in _ok_input()["ads"]]), "form_template_contacts", "ok", []),
    "tpl_contacts_none": (_with(destination="instant_form", ads=_ad(
        0, template={"privacy_url": "https://x.example.com/p", "contact_fields": []})),
        "form_template_contacts", "error", [1]),
    "instant_has_no_link_rules": (_with(destination="instant_form", link="",
                                        ads=[{**a, "form_id": "7"} for a in _ok_input()["ads"]]),
                                  "link_https", None, []),
}


# ACL-1768: наборы. Те же фикстуры идут и через страницу (паритет), и через Python.
def _set(name: str, ads=None, **over) -> dict:
    base = {"name": name, "destination": "website", "age_min": 35, "age_max": 35, "os": "All",
            "device": "", "os_min": "", "start_time": "", "ads": copy.deepcopy(ads if ads is not None else _ok_input()["ads"])}
    base.update(over)
    return base


def _multi(*sets: dict, **over) -> dict:
    inp = _ok_input()
    inp.pop("ads")
    inp["ad_sets"] = list(sets)
    inp.update(over)
    return inp


CLIENT_CASES.update({
    "adset_names_ok": (_with(), "adset_names_unique", "ok", []),
    "adset_names_two_ok": (_multi(_set("A"), _set("B")), "adset_names_unique", "ok", []),
    "adset_names_dup": (_multi(_set("A"), _set(" a ")), "adset_names_unique", "warning", []),
    "adset_names_dup_three": (_multi(_set("A"), _set("a"), _set("A 2"), _set("A")), "adset_names_unique", "warning", []),
    "adset_names_empty_twice": (_multi(_set(""), _set(""), campaign_name="Camp"), "adset_names_unique", "warning", []),
    "adset_has_ads_ok": (_with(), "adset_has_ads", "ok", []),
    "targeting_known": (_with(), "targeting_in_library", "ok", []),
    "targeting_missing": (_with(targeting_missing="Day"), "targeting_in_library", "warning", []),
    "adset_empty": (_multi(_set("A"), _set("B", ads=[])), "adset_has_ads", "error", []),
    "second_set_age_bad": (_multi(_set("A"), _set("B", age_min=17, age_max=17)), "age_range", "error", []),
    "second_set_devices_bad": (_multi(_set("A"), _set("B", os="iOS", device="desktop")),
                               "devices_consistent", "error", []),
    "second_set_start_past": (_multi(_set("A"), _set("B", start_time="2026-10-01T10:00"), now="2026-10-12T12:00"),
                              "start_time_valid", "warning", []),
    "ads_numbered_across_sets": (_multi(_set("A"), _set("B", ads=_ad(0, file=""))), "media_chosen", "error", [3]),
    "same_ad_names_in_two_sets_ok": (_multi(_set("A"), _set("B")), "ad_names_unique", "ok", []),
    "same_ad_names_inside_a_set": (_multi(_set("A"), _set("B", ads=_ad(1, name="1000 - Text0"))),
                                   "ad_names_unique", "warning", [4]),
    "mixed_destinations_cta_per_set": (
        _multi(_set("A"), _set("B", destination="instant_form",
                               ads=[{**a, "form_id": "7", "cta": "ORDER_NOW"} for a in _ok_input()["ads"]])),
        "cta_allowed", "error", [3, 4]),
    # ACL-1768: «несколько текстов» считает объявления СВОЕГО набора, а не кампании.
    "several_texts_alone_in_its_set": (
        _multi(_set("A", ads=_ad(0, headline="", bodies=["a", "b"])[:1]), _set("B")), "feed_texts", "ok", []),
    "several_texts_shared_set_no_headline_ok": (
        _multi(_set("A", ads=_ad(0, bodies=["a", "b"])[:1]), _set("B", ads=_ad(0, headline="", bodies=["a", "b"]))),
        "feed_texts", "ok", []),
    # ACL-3080 (BC-2): manual placements of one group - the ad goes with its first texts, no feed, no block.
    "several_texts_one_placement_group_ok": (
        _multi(_set("A", placement_one_group=True, ads=_ad(0, headline="", bodies=["a", "b"]))),
        "feed_texts", "ok", []),
    "mixed_destinations_forms_only_for_forms": (
        _multi(_set("A"), _set("B", destination="instant_form", ads=_ad(0, form_id="7"))),
        "form_chosen", "error", [4]),
    # ACL-3123: the 125/40 note looks at every text line, not only line 1.
    "primary_line3_126_warns": (_with(ads=_ad(0, bodies=["a", "b", "y" * 126])), "primary_len", "warning", [1]),
    "primary_lines_all_short_ok": (_with(ads=_ad(0, bodies=["a", "b", "y" * 125])), "primary_len", "ok", []),
    "primary_line1_only_keeps_old_detail": (_with(ads=_ad(1, body="y" * 126, bodies=["y" * 126, "b"])),
                                            "primary_len", "warning", [2]),
    "primary_two_ads_line1_keep_old_detail": (
        _with(ads=[{**a, "body": "y" * 126} for a in _ok_input()["ads"]]), "primary_len", "warning", [1, 2]),
    # Mixed detail on the page too: line 1 and line 3 of Ad 1, line 1 alone of Ad 2.
    "primary_mixed_lines_1_and_3_and_ad_2": (
        _with(ads=[{**_ok_input()["ads"][0], "bodies": ["y" * 126, "b", "y" * 126]},
                   {**_ok_input()["ads"][1], "body": "y" * 126}]), "primary_len", "warning", [1, 2]),
    # Length counts characters, not UTF-16 units: 124 letters + 1 emoji is 125 on both sides.
    "primary_line2_emoji_125_ok": (_with(ads=_ad(0, bodies=["a", "y" * 124 + "\U0001F600"])),
                                   "primary_len", "ok", []),
    "headline_line2_41_warns": (_with(ads=_ad(0, headlines=["H", "x" * 41])), "headline_len", "warning", [1]),
    "headline_lines_all_short_ok": (_with(ads=_ad(0, headlines=["H", "x" * 40])), "headline_len", "ok", []),
    # BC-13: Ad 2 inherits Ad 1's typed headlines and is not marked; only Ad 1 is.
    "headline_line2_shared_skipped": (
        _with(ads=[{**_ok_input()["ads"][0], "typed": True, "headlines": ["H", "x" * 41]}, _ok_input()["ads"][1]]),
        "headline_len", "warning", [1]),
})


@pytest.mark.parametrize("name", sorted(CLIENT_CASES))
def test_client_fixture_verdict(name):
    inp, rule, want, ads = CLIENT_CASES[name]
    got = {v["rule"]: v for v in pf.evaluate_client(inp)}
    if want is None:
        assert rule not in got, "правило не должно применяться"
        return
    assert got[rule]["status"] == want, got[rule]
    assert got[rule]["ads"] == ads


def test_every_client_rule_has_an_ok_a_bad_fixture():
    covered = {}
    for inp, rule, want, _ in CLIENT_CASES.values():
        covered.setdefault(rule, set()).add(want)
    for r in pf.RULES:
        if r["side"] != "client":
            continue
        assert "ok" in covered[r["id"]], r["id"]
        worst = "warning" if r["severity"] == pf.WARNING else "error"
        assert worst in covered[r["id"]], (r["id"], covered[r["id"]])


def test_link_tracking_is_an_error_rule_and_the_page_gets_the_query():
    """ACL-3124: the worst verdict is ERROR (foreign adset_id / ad_id on a Keitaro link)."""
    assert pf.RULE_BY_ID["link_tracking"]["severity"] == pf.ERROR
    consts = pf.export_rules()["consts"]
    assert consts["fb_query"] == FB_QUERY
    assert consts["fb_pairs"] == [list(p) for p in FB_PAIRS]
    assert consts["tracker_re"] == TRACKER_RE
    err = [v for v in pf.evaluate_client(CLIENT_CASES["keitaro_foreign_adset"][0]) if v["rule"] == "link_tracking"]
    assert err[0]["detail"] == "this Keitaro link has another adset_id or ad_id"
    assert "adset_id={{adset.id}} and ad_id={{ad.id}}" in pf.RULE_BY_ID["link_tracking"]["hint"]


def test_the_page_adds_the_facebook_query_like_python():
    """ACL-3124: the page's fbQuery mirror gives the same string as fb_query.with_fb_query."""
    from src.keitaro import fb_query as fq
    base = "https://tkr.example.com/AbC123"
    links = [base, base + "/", base + "?", base + "?utm_source=x&adset_id={{adset.id}}", base + "?adset_id=&ad_id",
             base + "?adset_id=123", base + "?a=1&&b=2", base + "#f", base + "?a=1#f", base + "?ADSET_ID=1",
             base + "?" + FB_QUERY, "HTTPS://TKR.example.com/a", "https://tkr.example.com:8443/a",
             "https://fb.me/", "https://example.com/x?a=1", "https://tkr.example.com/a/b", "http://tkr.example.com/a",
             "https://xtkr.example.com/a", "https://tkr.example.com/a b", "",
             base + "?adset_id=%7B%7Badset.id%7D%7D&ad_id=%7b%7bad.id%7d%7d&utm_source=x%7D",
             base + "?" + FB_QUERY + "&ad_id=123", base + "?" + FB_QUERY + "&adset_id={{adset.id}}"]
    js = _harness("--fbquery", links)["links"]
    assert js == [[fq.with_fb_query(u), fq.has_fb_macros(u), fq.is_keitaro_link(u)] for u in links]


def test_python_and_the_page_give_the_same_client_verdicts():
    fixtures = {name: case[0] for name, case in CLIENT_CASES.items()}
    js = _harness("--evaluate", fixtures)
    for name, inp in fixtures.items():
        assert js[name] == pf.evaluate_client(inp), name


def test_the_creator_agrees_with_the_client_about_the_shared_errors(tmp_path):
    """Те же ошибки создатель выдаёт сам: link, media, budget, имена объявлений."""
    d = _draft(tmp_path, ads=2)
    cr.plan_from_draft(d)                                            # чистая: без ошибок
    d.link = ""
    with pytest.raises(cr.PlanError, match="Tracking link is empty"):
        cr.plan_from_draft(d)
    assert [v["status"] for v in pf.evaluate_client(_with(link="")) if v["rule"] == "link_https"] == ["error"]
    d = _draft(tmp_path, ads=2)
    d.ad_sets[0].ads[1].creative_path = ""
    with pytest.raises(cr.PlanError, match="no creative file"):
        cr.plan_from_draft(d)
    d = _draft(tmp_path, ads=2)
    d.ad_sets[0].daily_budget = 0
    with pytest.raises(cr.PlanError, match="Daily budget missing"):
        cr.plan_from_draft(d)
    d = _draft(tmp_path, ads=2)
    d.ad_sets[0].ads[1].copy_name = d.ad_sets[0].ads[0].copy_name
    d.ad_sets[0].ads[1].creative_id = d.ad_sets[0].ads[0].creative_id
    d.ad_sets[0].ads[1].creative_filename = d.ad_sets[0].ads[0].creative_filename
    plan = cr.plan_from_draft(d)       # ACL-2538: renamed with " 2" instead of refused
    assert plan.ad_sets[0].ads[1].name == plan.ad_sets[0].ads[0].name + " 2"
    # Instant Form без выбранной формы
    d = _draft(tmp_path, ads=1)
    d.ad_sets[0].destination = "instant_form"
    with pytest.raises(cr.PlanError, match="no Instant Form selected"):
        cr.plan_from_draft(d)


# ───────────────────────────── серверные вердикты через создателя ─────────────────────────────

def _png(w: int, h: int) -> bytes:
    return b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + struct.pack(">II", w, h) + b"\x08\x02\x00\x00\x00" + b"0" * 32


def _box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), kind) + payload


def _mp4(seconds: int, w: int = 1080, h: int = 1920, rotate: bool = False) -> bytes:
    mvhd = _box(b"mvhd", b"\x00\x00\x00\x00" + b"\x00" * 8 + struct.pack(">II", 1000, seconds * 1000) + b"\x00" * 80)
    # Матрица tkhd (36 байт с 40-го): поворот на 90 градусов — a = 0, b = 1.0, c = -1.0, d = 0.
    matrix = struct.pack(">9i", 0, 0x10000, 0, -0x10000, 0, 0, 0, 0, 0x40000000) if rotate else b"\x00" * 36
    tkhd = _box(b"tkhd", b"\x00" * 40 + matrix + struct.pack(">II", w << 16, h << 16))
    return _box(b"ftyp", b"isom\x00\x00\x02\x00") + _box(b"moov", mvhd + _box(b"trak", tkhd)) + b"\x00" * 64


def _vertical(d, w: int = 1080, h: int = 1920) -> None:
    for s in d.ad_sets:
        for ad in s.ads:
            if not str(ad.creative_path).endswith(".mp4"):
                Path(ad.creative_path).write_bytes(_png(w, h))


class AuditMeta(FormMeta):
    """FormMeta + то, что можно подкрутить в проверках кабинета."""

    def __init__(self, *, pages=("111",), pixels=None, currency="USD", status=1, bad_interests=False,
                 geo=True, locale=True, **kw):
        super().__init__(**kw)
        self.pages, self.currency, self.status = list(pages), currency, status
        self.pixels = pixels
        self.bad_interests, self.geo, self.locale = bad_interests, geo, locale

    def _get(self, path, params):
        if path == "/me/adaccounts":
            return {"data": [{"account_id": ACT[4:], "account_status": self.status}]}
        parts = path.strip("/").split("/")
        if parts == [ACT]:
            return {"account_id": ACT[4:], "currency": self.currency, "account_status": self.status}
        if parts == [ACT, "promote_pages"]:
            return {"data": [{"id": p} for p in self.pages]}
        if path == "/search":
            t = params["type"]
            if t == "adgeolocation" and not self.geo:
                return {"data": []}
            if t == "adlocale" and not self.locale:
                return {"data": []}
            if t == "adinterestvalid" and self.bad_interests:
                return {"data": [{"name": n, "valid": False} for n in params["interest_list"]]}
        return super()._get(path, params)


def _audit(meta, draft, *, creator_kw=None):
    from src.fb_api import facts_cache

    facts_cache.default().clear()   # у каждого фейкового кабинета свои факты: прежний кэш не нужен
    client = g.GraphClient(meta, allow_writes=False, sleep=lambda s: None, min_interval_s=0.0, max_calls=60)
    facts = cr.preflight_account(client, ACT)
    creator = cr.CampaignCreator(client, facts, cr.TargetingResolver(client), sleep=lambda s: None,
                                 **(creator_kw or {}))
    out = creator.plan_only(cr.plan_from_draft(draft))
    assert client.writes == 0 and meta.posts == [], "аудит не пишет в Meta"
    return out


def _by(out) -> dict:
    return {v["rule"]: v for v in out.audit}


def test_a_clean_campaign_has_no_server_error(tmp_path):
    d = _draft(tmp_path, ads=2)
    _vertical(d)
    out = _audit(AuditMeta(), d)
    assert out.error == "" and not pf.blocks(out.audit)
    assert {v["rule"]: v["status"] for v in out.audit} == {
        "account_active": "ok", "account_identity": "ok", "page_ok": "ok", "instagram_identity": "ok", "pixel_ok": "ok", "country_resolves": "ok",
        "language_resolves": "ok", "interests_resolve": "ok", "interests_confirmed": "ok", "media_readable": "ok", "media_limits": "ok",
        "media_vertical": "ok", "vertical_ratio": "ok", "budget_min": "ok", "existing_diffs": "ok"}


def test_page_not_on_the_account(tmp_path):
    d = _draft(tmp_path, ads=1)
    d.page_id = "999"
    out = _audit(AuditMeta(), d)
    assert _by(out)["page_ok"]["status"] == "error" and "is not among the pages this ad account can advertise from" in _by(out)["page_ok"]["detail"]
    assert _by(out)["pixel_ok"]["status"] == "ok", "остальные проверки независимы"


def test_page_automatic_uses_first_available_and_warns_for_manual_shell(tmp_path):
    d = _draft(tmp_path, ads=1)
    d.page_id = ""
    assert _by(_audit(AuditMeta(pages=("111", "222")), d))["page_ok"]["status"] == "ok"
    assert _by(_audit(AuditMeta(pages=()), d))["page_ok"]["status"] == "warning"
    assert _by(_audit(AuditMeta(pages=("111",)), d))["page_ok"]["status"] == "ok"   # единственная страница


def test_page_not_chosen_takes_the_first_page(tmp_path):
    # ACL-1897: пустой выбор берёт первую Страницу кабинета, одна она или несколько.
    d = _draft(tmp_path, ads=1)
    d.page_id = ""
    out = _audit(AuditMeta(pages=("111", "222")), d)
    assert _by(out)["page_ok"]["status"] == "ok"
    assert any("the first available page" in w for w in out.warnings)
    d.page_id = ""
    assert _by(_audit(AuditMeta(pages=("111",)), d))["page_ok"]["status"] == "ok"
    d.page_id = ""
    assert _by(_audit(AuditMeta(pages=()), d))["page_ok"]["status"] == "warning"  # ACL-1880: website manual completion


def test_page_chosen_must_be_among_pages_even_with_several(tmp_path):
    d = _draft(tmp_path, ads=1)
    d.page_id = "222"
    assert _by(_audit(AuditMeta(pages=("111", "222")), d))["page_ok"]["status"] == "ok"
    d.page_id = "333"
    assert _by(_audit(AuditMeta(pages=("111", "222")), d))["page_ok"]["status"] == "error"


def test_pixel_missing_for_website_conversions(tmp_path):
    d = _draft(tmp_path, ads=1)
    out = _audit(AuditMeta(pixels=[]), d)
    assert _by(out)["pixel_ok"]["status"] == "error" and "no pixel/dataset" in _by(out)["pixel_ok"]["detail"]


def test_instant_form_needs_an_active_form_of_the_page(tmp_path):
    d = _draft(tmp_path, ads=1)
    d.ad_sets[0].destination = "instant_form"
    d.ad_sets[0].ads[0].lead_form_id = ARCHIVED
    out = _audit(AuditMeta(), d)
    assert _by(out)["form_active"]["status"] == "error" and "ACTIVE" in _by(out)["form_active"]["detail"]
    assert "pixel_ok" not in _by(out), "у Instant Form пикселя нет"
    d.ad_sets[0].ads[0].lead_form_id = FORM
    assert _by(_audit(AuditMeta(), d))["form_active"]["status"] == "ok"
    d.ad_sets[0].ads[0].lead_form_id = "7000009"            # форма другой Страницы
    assert _by(_audit(AuditMeta(), d))["form_active"]["status"] == "error"


def test_country_language_and_interests_need_exact_matches(tmp_path):
    d = _draft(tmp_path, ads=1)
    got = _by(_audit(AuditMeta(geo=False), d))
    assert got["country_resolves"]["status"] == "error" and "not found" in got["country_resolves"]["detail"]
    assert _by(_audit(AuditMeta(locale=False), d))["language_resolves"]["status"] == "warning"   # ACL-3048
    got = _by(_audit(AuditMeta(bad_interests=True), d))
    # ACL-2925: a term Meta does not know is removed from the request, not an error
    assert got["interests_resolve"]["status"] == "ok" and "Removed '" in got["interests_resolve"]["detail"]
    d2 = _draft(tmp_path, ads=1)
    d2.language = ""
    assert _by(_audit(AuditMeta(locale=False), d2))["language_resolves"]["status"] == "ok", "язык не задан — нечего искать"


def test_media_missing_oversized_and_wrong_type(tmp_path, monkeypatch):
    d = _draft(tmp_path, ads=2)
    Path(d.ad_sets[0].ads[1].creative_path).unlink()
    got = _by(_audit(AuditMeta(), d))
    assert got["media_readable"]["status"] == "error" and got["media_readable"]["ads"] == [2]
    d = _draft(tmp_path, ads=1)
    monkeypatch.setattr(cr, "IMAGE_MAX_BYTES", 5)
    got = _by(_audit(AuditMeta(), d))
    assert got["media_limits"]["status"] == "error" and "larger than" in got["media_limits"]["detail"]
    monkeypatch.undo()
    d = _draft(tmp_path, ads=1)
    d.ad_sets[0].ads[0].creative_path = str(tmp_path / "doc.pdf")
    (tmp_path / "doc.pdf").write_bytes(b"%PDF-1.4 not media")
    got = _by(_audit(AuditMeta(), d))
    assert got["media_limits"]["status"] == "error" and "not an image or video" in got["media_limits"]["detail"]


def test_video_limits_and_the_vertical_crop(tmp_path):
    d = _draft(tmp_path, video=True, ads=2)
    _vertical(d)
    video = Path(d.ad_sets[0].ads[1].creative_path)
    video.write_bytes(_mp4(30))
    got = _by(_audit(AuditMeta(), d))
    assert got["media_limits"]["status"] == "ok" and got["media_vertical"]["status"] == "ok"
    video.write_bytes(_mp4(90))                          # дольше минуты — Stories/Reels обрежут
    got = _by(_audit(AuditMeta(), d))
    assert got["media_limits"]["status"] == "warning" and got["media_limits"]["ads"] == [2]
    video.write_bytes(_mp4(242 * 60))
    assert _by(_audit(AuditMeta(), d))["media_limits"]["status"] == "error"
    video.write_bytes(_mp4(20, 1080, 1080))              # квадрат: вертикального файла нет
    got = _by(_audit(AuditMeta(), d))
    assert got["media_vertical"]["status"] == "warning" and got["media_vertical"]["ads"] == [2]
    assert not pf.blocks(_audit(AuditMeta(), d).audit), "отсутствие вертикали не блокирует"


def test_image_crops_warn_when_square_and_are_unknown_when_unreadable(tmp_path):
    d = _draft(tmp_path, ads=2)
    _vertical(d, 1080, 1080)
    got = _by(_audit(AuditMeta(), d))
    assert got["media_vertical"]["status"] == "warning" and got["media_vertical"]["ads"] == [1, 2]
    d = _draft(tmp_path, ads=1)           # b"creative-0": размеры не прочесть
    got = _by(_audit(AuditMeta(), d))
    assert got["media_vertical"]["status"] == "unknown"


def test_the_budget_minimum_by_currency_is_documented_and_unknown_when_unlisted(tmp_path):
    assert pf.MIN_DAILY_BUDGET == {"USD": 1.0} and "not listed" in pf.MIN_DAILY_BUDGET_SOURCE
    d = _draft(tmp_path, ads=1)
    d.ad_sets[0].daily_budget = 0.5
    got = _by(_audit(AuditMeta(), d))["budget_min"]
    assert got["status"] == "error" and "below the minimum" in got["detail"]
    d.ad_sets[0].daily_budget = 1.0
    assert _by(_audit(AuditMeta(), d))["budget_min"]["status"] == "ok"
    got = _by(_audit(AuditMeta(currency="BRL"), d))["budget_min"]
    assert got["status"] == "unknown" and "BRL" in got["detail"]
    assert not pf.blocks([got]), "неизвестный минимум не блокирует"


def test_an_existing_campaign_with_other_settings_is_a_rename_warning(tmp_path):
    from tests.test_acl1761_api_create import _run

    meta = AuditMeta()
    d = _draft(tmp_path, ads=1)
    _vertical(d)
    first, _ = _run(meta, d)
    assert first.error == ""
    meta.posts.clear()
    same = _by(_audit(meta, _draft(tmp_path, ads=1)))["existing_diffs"]
    assert same["status"] == "ok"
    d2 = _draft(tmp_path, ads=1)
    d2.ad_sets[0].daily_budget = 35.0
    got = _by(_audit(meta, d2))["existing_diffs"]
    # ACL-2250: кампания с этим именем уже есть - не ошибка, а предупреждение: робот опубликует `NAME copy 1`.
    assert got["status"] == "warning" and "Will be published as 'MX Leads 1 copy 1'" in got["detail"]
    assert "already on the ad account" in got["detail"] and not pf.blocks([got])


def test_existing_check_is_unknown_when_an_earlier_check_failed(tmp_path):
    d = _draft(tmp_path, ads=1)
    d.page_id = "999"
    got = _by(_audit(AuditMeta(), d))["existing_diffs"]
    assert got["status"] == "unknown" and "Not checked" in got["detail"]


def test_an_inactive_account_is_the_account_rule(tmp_path, monkeypatch):
    from src.web import publish_api

    meta = AuditMeta(status=2)
    monkeypatch.setattr(publish_api, "build_drafts", lambda slots, **kw: [_draft(tmp_path, ads=1)])
    _read_session(monkeypatch, meta)
    out = publish_api.check_plan([{"name": "x"}], account_label="Test", country="MX")
    assert out["results"] == [] and meta.posts == []
    assert out["account_audit"]["rule"] == "account_active" and out["account_audit"]["status"] == "error"
    assert "not active" in out["account_audit"]["detail"]


def test_check_plan_returns_the_audit_and_still_writes_nothing(tmp_path, monkeypatch):
    from src.web import publish_api

    meta = AuditMeta()
    d = _draft(tmp_path, ads=2)
    _vertical(d)
    monkeypatch.setattr(publish_api, "build_drafts", lambda slots, **kw: [d])
    opened = _read_session(monkeypatch, meta)
    out = publish_api.check_plan([{"name": "x"}], account_label="Test", country="MX")
    (res,) = out["results"]
    assert meta.posts == [] and opened[0].writes == 0 and opened[0].allow_writes is False
    assert out["account_audit"] is None and [v["rule"] for v in res["audit"]][0] == "account_active"
    assert not pf.blocks(res["audit"])


def test_plan_errors_come_without_a_server_audit(tmp_path, monkeypatch):
    from src.web import publish_api

    d = _draft(tmp_path, ads=1)
    d.link = ""
    monkeypatch.setattr(publish_api, "build_drafts", lambda slots, **kw: [d])
    _read_session(monkeypatch, AuditMeta())
    (res,) = publish_api.check_plan([{"name": "x"}], account_label="Test", country="MX")["results"]
    assert res.get("audit", []) == [] and "Tracking link is empty" in res["error"]


# ───────────────────────────── карточка и гейт (страница, Node) ─────────────────────────────

def _lines(case: dict) -> dict:
    return _harness("--lines", {"x": case})["x"]


def _status(lines: list, rule: str) -> str:
    return next(x["status"] for x in lines if x["rule"] == rule)


def test_the_card_under_rpa_has_client_lines_only():
    got = _lines({"input": _ok_input(), "opts": {"backend": "rpa"}})
    assert {x["side"] for x in got["lines"]} == {"client"} and got["blocks"] is False
    broken = _lines({"input": _with(link=""), "opts": {"backend": "rpa"}})
    assert broken["blocks"] is True and broken["count"]["error"] == 1


def test_the_card_under_api_waits_for_the_check_and_shows_the_server_verdicts(tmp_path):
    api = _lines({"input": _ok_input(), "opts": {"backend": "api", "server": None}})
    assert _status(api["lines"], "page_ok") == "unknown" and api["blocks"] is False
    d = _draft(tmp_path, ads=1)
    d.page_id = "999"
    out = _audit(AuditMeta(), d)
    shown = _lines({"input": _ok_input(), "opts": {"backend": "api", "server": out.audit}})
    assert _status(shown["lines"], "page_ok") == "error" and shown["blocks"] is True
    stale = _lines({"input": _ok_input(), "opts": {"backend": "api", "server": out.audit, "stale": True}})
    assert _status(stale["lines"], "page_ok") == "unknown" and stale["blocks"] is False
    assert "Edited since the check" in next(x for x in stale["lines"] if x["rule"] == "page_ok")["detail"]


def test_warnings_never_block_and_a_server_warning_rule_cannot_become_an_error():
    warn = _with(link="https://track.example.com/c", ads=_ad(0, headline="h" * 50))
    got = _lines({"input": warn, "opts": {"backend": "rpa"}})
    assert got["count"]["warning"] == 2 and got["blocks"] is False
    forged = [{"rule": "media_vertical", "status": "error", "detail": "x", "ads": [1]}]
    shown = _lines({"input": _ok_input(), "opts": {"backend": "api", "server": forged}})
    assert _status(shown["lines"], "media_vertical") == "warning" and shown["blocks"] is False


def test_a_plan_error_without_verdicts_still_blocks():
    shown = _lines({"input": _ok_input(), "opts": {"backend": "api", "server": [], "planError": "Ad 1: boom"}})
    last = shown["lines"][-1]
    assert shown["blocks"] is True and last["rule"] == "plan_check" and last["status"] == "error"
    assert last["detail"] == "Ad 1: boom" and last["topic"] == "meta"


# ───────────────────────────── ACL-1990: разделы и «не удалось проверить» ─────────────────────────────

def test_every_rule_belongs_to_a_topic_and_the_page_gets_the_topics():
    assert pf.TOPIC_IDS[-1] == "meta" and len(set(pf.TOPIC_IDS)) == len(pf.TOPIC_IDS)
    for r in pf.RULES:
        assert r["topic"] in pf.TOPIC_IDS and r["topic"] != "meta", r["id"]
    assert all(t["label"].isascii() for t in pf.TOPICS), "UI на английском"
    assert pf.export_rules()["topics"] == pf.TOPICS
    # Каждый раздел, кроме «meta», чем-то заполнен; «meta» держит только строку plan_check.
    assert {r["topic"] for r in pf.RULES} == set(pf.TOPIC_IDS) - {"meta"}


def _topics(case: dict) -> list:
    return _harness("--topics", {"x": case})["x"]


def test_topics_take_the_worst_status_of_their_checks():
    broken = _with(link="https://track.example.com/c", ads=_ad(0, file=""))
    got = {t["id"]: t for t in _topics({"input": broken, "opts": {"backend": "rpa"}})}
    assert "meta" not in got, "под RPA нет проверки с Meta"
    assert got["creative"]["status"] == "error" and "media_chosen" in got["creative"]["rules"]
    assert got["destination"]["status"] == "warning"
    assert got["budget"]["status"] == "ok" and got["budget"]["rules"] == ["budget_set", "start_time_valid", "end_time_valid", "schedule_valid"]
    # Новое правило main участвует в максимуме своего раздела, а не теряется.
    invalid_start = _with(start_time="bad")
    timed = {t["id"]: t for t in _topics({"input": invalid_start, "opts": {"backend": "rpa"}})}
    assert timed["budget"]["status"] == "error" and "start_time_valid" in timed["budget"]["rules"]
    api = {t["id"]: t for t in _topics({"input": _ok_input(), "opts": {"backend": "api", "server": None}})}
    # До проверки серверные строки «not checked»: раздел серый, не красный.
    assert api["account"]["status"] == "unknown" and api["meta"]["rules"] == ["plan_check"]
    assert [t["id"] for t in _topics({"input": _ok_input(), "opts": {"backend": "api"}})] == pf.TOPIC_IDS


def test_a_check_that_could_not_run_is_not_checked_and_does_not_block():
    opts = {"backend": "api", "server": [], "planError": "The profile is busy with another job",
            "planErrorKind": "not_checked"}
    shown = _lines({"input": _ok_input(), "opts": opts})
    plan = shown["lines"][-1]
    assert shown["blocks"] is False and plan["rule"] == "plan_check"
    assert plan["status"] == "unknown" and plan["retry"] is True and "busy" in plan["detail"]
    assert _status(shown["lines"], "page_ok") == "unknown"
    assert next(x for x in shown["lines"] if x["rule"] == "page_ok")["detail"] == "Could not check"
    # Клиентская ошибка при этом блокирует, как и раньше.
    assert _lines({"input": _with(link=""), "opts": opts})["blocks"] is True


@pytest.mark.parametrize("exc", [
    ConnectionResetError(10054, "An existing connection was forcibly closed by the remote host"),
    TimeoutError("CDP did not answer in 30 s"),
    RuntimeError("Profile p-Test is busy with another job"),
])
def test_check_plan_marks_a_failed_read_session_as_not_checked(tmp_path, monkeypatch, exc):
    from contextlib import contextmanager

    from src.analysis_agent import account_spend as _as
    from src.analysis_agent import account_spend_api as _api
    from src.web import publish_api

    @contextmanager
    def session(account):
        raise exc
        yield  # pragma: no cover

    monkeypatch.setattr(publish_api, "build_drafts", lambda slots, **kw: [_draft(tmp_path, ads=1)])
    monkeypatch.setattr(_api, "_session", session)
    monkeypatch.setattr(_as, "_profile_key", lambda account, *a, **k: "p-" + account)
    out = publish_api.check_plan([{"name": "x"}], account_label="Test", country="MX")
    assert out["results"] == [] and out["error"] and out["error_kind"] == "not_checked"
    assert out["account_audit"] is None


def test_check_plan_kinds_for_the_account_and_a_broken_draft(tmp_path, monkeypatch):
    from src.web import publish_api

    meta = AuditMeta(status=2)
    monkeypatch.setattr(publish_api, "build_drafts", lambda slots, **kw: [_draft(tmp_path, ads=1)])
    _read_session(monkeypatch, meta)
    assert publish_api.check_plan([{"name": "x"}], account_label="Test", country="MX")["error_kind"] == "account"

    def broken(slots, **kw):
        raise ValueError("bad slot")
    monkeypatch.setattr(publish_api, "build_drafts", broken)
    assert publish_api.check_plan([{"name": "x"}], account_label="Test", country="MX")["error_kind"] == "plan"
    d = _draft(tmp_path, ads=1)
    monkeypatch.setattr(publish_api, "build_drafts", lambda slots, **kw: [d])
    _read_session(monkeypatch, AuditMeta())
    assert publish_api.check_plan([{"name": "x"}], account_label="Test", country="MX")["error_kind"] == ""


def test_the_account_verdict_is_shown_on_the_account_line():
    acc = {"rule": "account_active", "status": "error", "detail": "not active", "ads": []}
    shown = _lines({"input": _ok_input(), "opts": {"backend": "api", "server": [], "accountAudit": acc}})
    assert _status(shown["lines"], "account_active") == "error" and shown["blocks"] is True


def _gate(template: Path) -> subprocess.CompletedProcess:
    return subprocess.run([_node(), str(ROOT / "tests" / "preflight_gate_harness.cjs"), str(template)],
                          capture_output=True, text=True, encoding="utf-8", timeout=90)


def test_the_publish_gate_blocks_on_errors_and_lists_warnings():
    r = _gate(TPL)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.strip().endswith("ok")


@pytest.mark.parametrize("old,new,label", [
    ("  if (bad.length) { stop(bad); return; }\n  function done() {",
     "  if (false) { stop(bad); return; }\n  function done() {", "client errors no longer block"),
    ("    if (again.length) { stop(again); return; }\n    window.CB_PF_WARN",
     "    if (false) { stop(again); return; }\n    window.CB_PF_WARN", "server errors no longer block"),
    ("function blocks(ls) { return ls.some(function (x) { return x.status === 'error'; }); }",
     "function blocks(ls) { return false; }", "blocks() never fires"),
    ("    if (it.slots.length) pending.push({ form: it.form, slots: it.slots });",
     "    if (false) pending.push({ form: it.form, slots: it.slots });", "server checks are never refreshed before Publish"),
    ("  if (!tree || !tree.auditLines || !window.cbPreflight || !rules.length) { cbPfUnavailable(); return; }",
     "  if (false) { cbPfUnavailable(); return; }", "a missing tree or rule table lets Publish through"),
    ("      return null;                         // состояние аудита не читается — тоже запрет",
     "      return [];                           // состояние аудита не читается — тоже запрет",
     "an audit crash lets Publish through"),
    ("  if (!cbApiMode()) { done(); return; }",
     "  if (false) { done(); return; }", "RPA also runs the account checks"),
])
def test_mutating_the_gate_makes_its_test_fail(tmp_path, old, new, label):
    text = TPL.read_text(encoding="utf-8")
    assert text.count(old) == 1, f"точка мутации не найдена: {label}"
    mutated = tmp_path / "report_mutated.html"
    mutated.write_text(text.replace(old, new), encoding="utf-8")
    r = _gate(mutated)
    assert r.returncode != 0, f"мутация не поймана: {label}"


def test_the_publish_buttons_are_wrapped_by_the_gate_and_the_originals_are_untouched():
    page = TPL.read_text(encoding="utf-8")
    assert "window.cbPreflightGate([{ form: form, slots: slots }], function () { origOne(form); });" in page
    assert "window.cbPreflightGate(items, function () { origAll(onProgress, picked, onlyKeys); });" in page
    assert "origAll = window.cbPublishAll, origOne = window.cbPublish" in page
    assert page.index("window.cbPublish = function(form) {") < page.index("origAll = window.cbPublishAll")
    # серверные проверки идут только по кнопке и перед Publish: ни таймера, ни события ввода
    run = page[page.index("window.cbPreflightRun = function"):page.index("window.cbPreflightRun = function") + 1200]
    assert "setTimeout" not in run and "setInterval" not in run and "addEventListener" not in run
    block = page[page.index("/* ── Pre-flight audit (ACL-1819)"):page.index("  function paintEditor(")]
    block = re.sub(r"/\*.*?\*/", "", block, flags=re.S)       # в комментариях эти слова упомянуты
    assert "setInterval" not in block and "/publish-plan" not in block, "карточка сама в сеть не ходит"
    assert "setTimeout" not in block


# ───────────────────────────── ревью #821: имена, поворот, ворота наглухо ─────────────────────────────

NAME_CASES = [
    ("2046 1.jpg", "Text A"), ("2046 1.mp4", "Text A"), ("1_es_2403_post.mp4", "Text B"),
    ("1000_img.png", "Text0"), ("coffee.mp4", "Text C"), ("1080x1080-17.png", "Text D"),
    (r"C:\files\2403_square.JPG", "Text E"), ("", "Only text"), ("2046.png", ""), ("", ""),  # linux-ok: Windows path is only data for the name function, which must take the basename of backslash paths too
    ("12_2403.png", "T"), ("2403x1080_3011.png", "T"),
    # ACL-2090: вариант в конце имени, размеры и соотношения сторон — не вариант.
    ("2175_ARM22.png", "T"), ("2175_ADN3.png", "T"), ("2175_ARM07_1080x1920.png", "T"),
    ("2175_post_9x16.mp4", "T"), ("2175_post_9:16.mp4", "T"), ("2175_post_1080х1920.png", "T"),
    ("12_2175_ARM22.png", "T"), ("2175_ARM22_Story.png", "T"),
    # ACL-2538: a file name without a number -> the stem is the creative half.
    ("dog.png", "Head"), ("my coffee beans.mp4", "Head"), ("big - sale.png", "Head"),
    (r"C:\clips\Sunset_.mp4", "Head"), ("x" * 60 + ".png", "Head"), ("dog.png", ""),  # linux-ok: Windows path is only data for the name function
    ("IMG_123.jpg", "Head"), ("clip 120.mp4", "Head"), ("1080x1080-17.png", "Head"), ("promo_1080х1920.png", "Head"),
]


def test_the_client_names_ads_exactly_like_the_server():
    from src.fb_ads_rpa.draft import AdDraft

    js = _harness("--names", [list(c) for c in NAME_CASES])["names"]
    server = [AdDraft(creative_filename=f, copy_name=t).ad_name() for f, t in NAME_CASES]
    assert js == server


def test_a_jpg_and_an_mp4_of_the_same_creative_with_the_same_text_are_duplicates():
    names = _harness("--names", [["2046 1.jpg", "Text A"], ["2046 1.mp4", "Text A"]])["names"]
    assert names[0] == names[1] == "2046 1 - Text A"  # ACL-2090: «1» в конце — вариант
    ads = [{"name": n, "file": f, "form_id": "", "body": "b", "headline": "h", "cta": "LEARN_MORE"}
           for n, f in zip(names, ["2046 1.jpg", "2046 1.mp4"])]
    inp = _with(ads=ads)
    got = {v["rule"]: v for v in pf.evaluate_client(inp)}["ad_names_unique"]
    assert got["status"] == "warning" and got["ads"] == [2]   # ACL-2538: a note, the creator renames
    assert "Ad 2 will be named '2046 1 - Text A 2' because Ad 1 has the same creative and text" in got["detail"]
    # Те же объявления создатель называет одинаково (и сам добавит « 2»).
    from src.fb_ads_rpa.draft import AdDraft
    assert AdDraft(creative_filename="2046 1.jpg", copy_name="Text A").ad_name() ==         AdDraft(creative_filename="2046 1.mp4", copy_name="Text A").ad_name()


def test_the_vertical_check_follows_the_tkhd_rotation(tmp_path):
    assert pf.video_info(_mp4(10, 1920, 1080, rotate=True))["width"] == 1080
    assert pf.video_info(_mp4(10, 1920, 1080, rotate=True))["height"] == 1920
    assert pf.video_info(_mp4(10, 1080, 1920))["height"] == 1920
    d = _draft(tmp_path, video=True, ads=2)
    _vertical(d)
    video = Path(d.ad_sets[0].ads[1].creative_path)
    video.write_bytes(_mp4(20, 1920, 1080, rotate=True))     # хранится лёжа, показывается стоя
    assert _by(_audit(AuditMeta(), d))["media_vertical"]["status"] == "ok"
    video.write_bytes(_mp4(20, 1080, 1920, rotate=True))     # хранится стоя, показывается лёжа
    got = _by(_audit(AuditMeta(), d))["media_vertical"]
    assert got["status"] == "warning" and got["ads"] == [2]


def test_the_retry_of_an_unanswered_submission_goes_through_the_gate():
    page = TPL.read_text(encoding="utf-8")
    i = page.index("    e.resend = function () {")
    body = page[i:page.index("    e.dismiss = function () {", i)]
    assert "window.cbPreflightGate([{ form: e.form, slots: slots }]" in body
    # ACL-2353: замороженная отправка (из ревью) повторяется без ворот; живая карточка идёт через ворота.
    assert body.index("if (e.frozen)") < body.index("cbPreflightGate") < body.rindex("post(e, fd, skipped, sentNames)")
    assert "typeof window.cbPreflightGate !== 'function'" in body and "Pre-flight audit unavailable" in body


def test_a_rule_without_a_topic_lands_in_the_meta_topic():
    """Правило соседней задачи без строки в _TOPIC_OF не роняет таблицу (TEST9095, 18.10)."""
    rule = pf._r("rule_from_another_task", "Label", "error", "server", "hint")
    assert rule["topic"] == "meta"


def test_resolve_page_sets_the_account_default_source():
    # ACL-1897: прямая проверка источника; кабинет с несколькими Страницами не стопорит запуск.
    plan = cr.CampaignPlan.__new__(cr.CampaignPlan)
    plan.page_id, plan.page_source = "", ""
    facts = cr.AccountFacts(act=ACT, currency="USD", pages=["111", "222"], pixels=[])
    cr.resolve_page(plan, facts)
    assert (plan.page_id, plan.page_source) == ("111", "account default")


def test_adset_name_verdict_names_the_new_name_and_the_server_agrees():
    """ACL-3049: page note = server note (tense aside); empty names count as the campaign name."""
    v = {x["rule"]: x for x in pf.evaluate_client(
        _multi(_set("A"), _set(" a "), _set("A 2"), _set(""), _set(""), campaign_name="Camp"))}["adset_names_unique"]
    assert v["status"] == "warning" and v["sets"] == [2, 5]
    assert "Ad set 2 will be named 'a 3' because Ad set 1 has the same name" in v["detail"]
    assert "Ad set 5 will be named 'Camp 2' because Ad set 4 has the same name" in v["detail"]
    assert pf.unique_adset_names(["A", " a ", "A 2", "", ""]) == [("A", 0), ("a 3", 1), ("A 2", 0), ("", 0), (" 2".strip(), 4)]
    assert pf.RULE_BY_ID["adset_names_unique"]["severity"] == pf.WARNING

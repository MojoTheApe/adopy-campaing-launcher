"""ACL-3030: Check plan `feed_texts` blocks exactly what the publisher refuses, offline.

Ложная ошибка 2026-12-01: один текст + Stories/Reels файл без заголовка блокировался в Check plan, хотя план
сервера его не отказывает. Теперь такая лента уходит с одним пустым заголовком, как у Ads Manager (ACL-2584).
ACL-3121: и несколько текстов + Stories/Reels без заголовка у Website больше не блок. Живых вызовов нет.
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.fb_api import creator as cr  # noqa: E402
from src.fb_api import preflight_rules as pf  # noqa: E402
from src.fb_api import write_policy as wp  # noqa: E402
from tests.test_acl1761_api_create import ACT  # noqa: E402
from tests.test_acl2528_form_several_texts import _node_matrix  # noqa: E402
from tests.test_acl2611_texts_vertical import _creative, instant, run_instant, run_website, website  # noqa: E402


@pytest.fixture(autouse=True)
def _config_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path / "acl-config"))


def _no_headline(draft, *, extra: int):
    """Без заголовка; `extra` дополнительных основных текстов (0 - один текст)."""
    ad = draft.ad_sets[0].ads[0]
    ad.ad_title = ""
    ad.text_variants = [{"body": f"Body {i}", "headline": "", "description": ""} for i in range(2, 2 + extra)]
    return draft


def _client(dest: str, *, bodies: list[str]) -> dict:
    inp = {"destination": dest, "objective": "leads", "link": "https://example.invalid/l?a=1", "country": "US",
           "budget": 10, "age_min": 18, "age_max": 65,
           "ads": [{"name": "A", "file": "a.png", "vertical_file": "v.png", "body": bodies[0], "bodies": bodies,
                    "headline": "", "headlines": [], "cta": "LEARN_MORE",
                    **({"form_id": "7"} if dest == "instant_form" else {})}]}
    return {v["rule"]: v for v in pf.evaluate_client(inp)}["feed_texts"]


# ───────────────────────── one text + Stories/Reels, no headline: both pass ─────────────────────────

@pytest.mark.parametrize("video", [False, True])
def test_website_one_text_with_a_vertical_file_and_no_headline_publishes(tmp_path, video):
    assert _client("website", bodies=["Body"])["status"] == pf.OK
    meta, out = run_website(_no_headline(website(tmp_path, extra=0, video=video), extra=0), video)
    assert out.error == "", out.error
    assert out.readback["ok"], out.mismatches
    fs = _creative(meta)["asset_feed_spec"]
    assert fs["titles"] == [{"text": ""}]  # one empty title, like Ads Manager - not an empty list
    assert "asset_customization_rules" in fs and "adlabels" not in fs["titles"][0]


def test_instant_form_one_text_with_a_vertical_file_and_no_headline_passes(tmp_path):
    assert _client("instant_form", bodies=["Body"])["status"] == pf.OK
    meta, out = run_instant(_no_headline(instant(tmp_path, extra=0), extra=0))
    assert out.error == "", out.error
    assert [x["text"] for x in _creative(meta)["asset_feed_spec"]["titles"]] == [""]


# ───────────────────────── several texts + Stories/Reels, no headline ─────────────────────────

def test_website_several_texts_with_a_vertical_file_and_no_headline_passes_on_both_sides(tmp_path):
    """ACL-3121: no longer refused - the labelled feed goes with one empty headline carrying both labels."""
    verdict = _client("website", bodies=["Body", "Body 2"])
    assert verdict["status"] == pf.OK and verdict["ads"] == []
    cr.plan_from_draft(_no_headline(website(tmp_path, extra=0), extra=1))  # no PlanError
    meta, out = run_website(_no_headline(website(tmp_path, extra=0), extra=1))
    assert out.error == "", out.error
    assert [x["text"] for x in _creative(meta)["asset_feed_spec"]["titles"]] == [""]


def test_instant_form_several_texts_with_a_vertical_file_and_no_headline_is_a_warning(tmp_path):
    assert _client("instant_form", bodies=["Body", "Body 2"])["status"] == pf.WARNING
    meta, out = run_instant(_no_headline(instant(tmp_path, extra=0), extra=1))
    assert out.error == "", out.error


def test_the_rule_wording_names_only_the_instant_form_case():
    rule = next(r for r in pf.load_json()["rules"] if r["id"] == "feed_texts")
    assert rule["label"] == "Instant Form ad without a headline"  # ACL-3121: Website is never named
    assert rule["severity"] == pf.WARNING and "Website" not in rule["hint"]
    assert pf.JSON_PATH.read_text(encoding="utf-8") == pf.export_json()  # generated file is up to date


# ───────────────────────── write policy: exactly one empty title ─────────────────────────

def _site_creative(tmp_path):
    meta, out = run_website(_no_headline(website(tmp_path, extra=0), extra=0))
    assert out.error == "", out.error
    return {k: v for k, v in _creative(meta).items() if k in (
        "name", "object_story_spec", "asset_feed_spec", "degrees_of_freedom_spec", "contextual_multi_ads", "adlabels")}


def _titles(cre, titles):
    bad = copy.deepcopy(cre)
    if titles is None:
        bad["asset_feed_spec"].pop("titles")
    else:
        bad["asset_feed_spec"]["titles"] = titles
    return bad


BAD_TITLES = {"no_titles": None, "empty_list": [], "two_empty": [{"text": ""}, {"text": ""}],
              "blank": [{"text": " "}], "empty_with_label": [{"text": "", "adlabels": [{"name": "acl_main"}]}],
              "empty_and_real": [{"text": ""}, {"text": "Head"}]}


def test_policy_accepts_one_empty_title_and_nothing_else_empty(tmp_path):
    cre = _site_creative(tmp_path)
    assert wp.check(ACT, "POST", f"/{ACT}/adcreatives", cre) == "adcreatives"
    for name, titles in BAD_TITLES.items():
        with pytest.raises(wp.WriteRefused):
            wp.check(ACT, "POST", f"/{ACT}/adcreatives", _titles(cre, titles))


def test_page_helper_agrees_with_python_on_the_empty_title(tmp_path):
    cre = _site_creative(tmp_path)
    rows = [("acl3030_ok", cre, False, True, "")]
    rows += [(f"acl3030_{name}", _titles(cre, t), False, False, "") for name, t in BAD_TITLES.items()]
    out = _node_matrix(rows)
    for name, _params, _on_ad, allowed, _edge in rows:
        got = out[name]
        if allowed:
            assert got.get("body") == {"id": "5"}, (name, got)
        else:
            assert got.get("error") == "write_refused", (name, got)


def test_readback_ignores_the_empty_title(tmp_path):
    meta, out = run_website(_no_headline(website(tmp_path, extra=0), extra=0))
    assert out.readback["ok"], out.mismatches
    assert not [m for m in out.mismatches if "headline" in str(m)]

"""ACL-3080 (Q3, owner 2026-12-06): Website, one file, several texts, 2+ ads in the ad set.

Dynamic Creative takes one ad per ad set, so such ads go as the placement-labelled feed of ACL-2584/2611 with
one file carrying both labels; the ad set is ordinary. An ad set with a single ad stays Dynamic Creative.
Offline only: the Graph is the fake Meta of ACL-1761. Live acceptance is a PAUSED owner run before merge.
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.fb_api import creative_recovery as rec  # noqa: E402
from src.fb_api import creator as cr  # noqa: E402
from src.fb_api import preflight_rules as pf  # noqa: E402
from src.fb_api import write_policy as wp  # noqa: E402
from tests.test_acl1761_api_create import ACT, FakeMeta, _draft, _run  # noqa: E402
from tests.test_acl1774_texts_vertical import png  # noqa: E402
from tests.test_acl2528_form_several_texts import _node_matrix  # noqa: E402

MAIN, VERT = wp.instant_labels("images")


def _labels(item):
    return [x["name"] for x in item.get("adlabels", [])]


def _objs(meta, kind):
    return [o for o in meta.objects.values() if o["_kind"] == kind]


def _two_ads(tmp_path, *, texts=1, headline=True, placements=None):
    """Two ads in one Website ad set; ad 1 has 1 + `texts` texts of each kind, ad 2 one text."""
    d = _draft(tmp_path, ads=2)
    one = d.ad_sets[0].ads[0]
    one.text_variants = [{"name": f"T{i}", "body": f"Body variant {i}", "headline": f"Head variant {i}" if headline else "",
                          "description": f"Desc variant {i}"} for i in range(2, 2 + texts)]
    if not headline:
        one.ad_title = ""
    if placements is not None:
        d.ad_sets[0].placements = placements
    return d


def _creative_params(meta, n=0):
    cre = _objs(meta, "creative")[n]
    return {k: v for k, v in cre.items() if k in (
        "name", "object_story_spec", "asset_feed_spec", "degrees_of_freedom_spec", "contextual_multi_ads", "adlabels")}


# ───────────────────────── plan and shape ─────────────────────────

def test_two_ads_with_several_texts_and_one_file_use_the_labelled_feed(tmp_path):
    meta = FakeMeta()
    out, _ = _run(meta, _two_ads(tmp_path))
    assert out.error == "" and out.readback["ok"], (out.error, out.mismatches)
    adset, = _objs(meta, "adset")
    assert "is_dynamic_creative" not in adset
    assert len(_objs(meta, "ad")) == 2
    feeds = [c for c in _objs(meta, "creative") if "asset_feed_spec" in c]
    assert len(feeds) == 1, "ad 2 has one text and keeps the plain creative"
    fs = feeds[0]["asset_feed_spec"]
    assert fs["optimization_type"] == "PLACEMENT"
    assert len(fs["images"]) == 1 and _labels(fs["images"][0]) == [MAIN, VERT]
    for key in ("bodies", "titles", "descriptions"):
        main, vert = wp.instant_labels(key)
        assert [_labels(x) for x in fs[key]] == [[main, vert], [main]], key
    rules = fs["asset_customization_rules"]
    assert len(rules) == 2 and rules[0]["customization_spec"] == {}
    assert rules[1]["customization_spec"]["facebook_positions"]


def test_a_single_ad_with_several_texts_and_one_file_stays_dynamic_creative(tmp_path):
    d = _two_ads(tmp_path)
    d.ad_sets[0].ads.pop()
    meta = FakeMeta()
    out, _ = _run(meta, d)
    assert out.error == "" and out.readback["ok"], out.mismatches
    assert _objs(meta, "adset")[0]["is_dynamic_creative"] is True
    fs = _objs(meta, "creative")[0]["asset_feed_spec"]
    assert "asset_customization_rules" not in fs and "optimization_type" not in fs
    assert not cr.plan_from_draft(d).ad_sets[0].ads[0].one_file_labelled


def test_mixed_set_single_text_ads_stay_plain(tmp_path):
    plan_set = cr.plan_from_draft(_two_ads(tmp_path)).ad_sets[0]
    one, two = plan_set.ads
    assert one.one_file_labelled and not two.one_file_labelled and not two.uses_feed
    assert not plan_set.dynamic


def test_library_ads_with_several_texts_in_a_two_ad_set_use_the_labelled_feed(tmp_path):
    """BC-8: the library path changes too (owner decision): no `texts_dynamic` refusal any more."""
    d = _two_ads(tmp_path, texts=2)
    plan = cr.plan_from_draft(d)
    assert [a.one_file_labelled for a in plan.ad_sets[0].ads] == [True, False]


def test_check_plan_summary_names_the_placement_rules(tmp_path):
    from tests.test_acl1761_api_create import TOKEN  # noqa: F401  (keeps the shared fixture imported)
    meta = FakeMeta()
    out, client = _run(meta, _two_ads(tmp_path))
    assert out.error == ""
    plan = cr.plan_from_draft(_two_ads(tmp_path))
    facts = cr.preflight_account(client, ACT)
    creator = cr.CampaignCreator(client, facts, cr.TargetingResolver(client), sleep=lambda s: None)
    mode = creator.plan_summary(plan, [{}], {})["ad_sets"][0]["creative_mode"]
    assert "placement rules" in mode and "Dynamic Creative" not in mode


# ───────────────────────── headline ─────────────────────────

def test_one_file_labelled_without_headline_is_an_error_on_page_and_server(tmp_path):
    with pytest.raises(cr.PlanError, match="several texts in an ad set with several ads need a headline"):
        cr.plan_from_draft(_two_ads(tmp_path, headline=False))
    inp = {"destination": "website", "objective": "leads", "link": "https://example.invalid/l?utm_source=x",
           "country": "US", "budget": 20, "age_min": 25, "age_max": 55,
           "ads": [{"name": "A1", "file": "a.png", "bodies": ["a", "b"], "headlines": [], "body": "a",
                    "headline": "", "cta": "LEARN_MORE"},
                   {"name": "A2", "file": "b.png", "bodies": ["c"], "body": "c", "headline": "", "cta": "LEARN_MORE"}]}
    verdict = {v["rule"]: v for v in pf.evaluate_client(inp)}["feed_texts"]
    assert verdict["status"] == "error" and verdict["ads"] == [1]
    from tests.test_acl1819_preflight import _harness
    assert _harness("--evaluate", {"x": inp})["x"] == pf.evaluate_client(inp)


def test_texts_dynamic_is_gone_from_page_and_server():
    assert "texts_dynamic" not in {r["id"] for r in pf.RULES}
    assert "texts_dynamic" not in {r["id"] for r in pf.load_json()["rules"]}
    tpl = (ROOT / "src/web/templates/report.html").read_text(encoding="utf-8")
    assert "'texts_dynamic'" not in tpl


# ───────────────────────── manual placements of one group (BC-2) ─────────────────────────

FEED_ONLY = {"mode": "manual", "facebook_positions": ["feed"], "instagram_positions": ["stream"]}
STORIES_ONLY = {"mode": "manual", "facebook_positions": ["story"], "instagram_positions": ["story", "reels"]}


@pytest.mark.parametrize("placements", [FEED_ONLY, STORIES_ONLY])
def test_one_file_labelled_with_one_placement_group_publishes_first_texts_with_a_note(tmp_path, placements):
    meta = FakeMeta()
    out, _ = _run(meta, _two_ads(tmp_path, placements=placements))
    assert out.error == "", out.error
    assert not [c for c in _objs(meta, "creative") if "asset_feed_spec" in c], "no feed, never an empty {} rule"
    story = _objs(meta, "creative")[0]["object_story_spec"]
    assert "Body 0" in str(story) and "Body variant 2" not in str(story)
    assert any("only Feed or only Stories / Reels placements" in w for w in out.warnings), out.warnings
    assert any("primary text 1, headline 1 and description 1" in w for w in out.warnings)


def test_page_does_not_block_one_group_placements():
    from tests.test_acl1819_preflight import _harness
    inp = {"objective": "leads", "link": "https://example.invalid/l?utm_source=x", "country": "US", "budget": 20,
           "ad_sets": [{"name": "S", "destination": "website", "age_min": 25, "age_max": 55,
                        "placement_one_group": True,
                        "ads": [{"name": "A1", "file": "a.png", "bodies": ["a", "b"], "body": "a", "headline": "",
                                 "cta": "LEARN_MORE"},
                                {"name": "A2", "file": "b.png", "bodies": ["c"], "body": "c", "headline": "",
                                 "cta": "LEARN_MORE"}]}]}
    assert {v["rule"]: v for v in pf.evaluate_client(inp)}["feed_texts"]["status"] == "ok"
    assert _harness("--evaluate", {"x": inp})["x"] == pf.evaluate_client(inp)


# ───────────────────────── write policy and its page mirror (BC-1) ─────────────────────────

def _labelled_params(tmp_path):
    meta = FakeMeta()
    out, _ = _run(meta, _two_ads(tmp_path))
    assert out.error == ""
    cre = next(c for c in _objs(meta, "creative") if "asset_feed_spec" in c)
    return {k: v for k, v in cre.items() if k in (
        "name", "object_story_spec", "asset_feed_spec", "degrees_of_freedom_spec", "contextual_multi_ads", "adlabels")}


def _bad_variants(cre):
    out = {}
    no_opt = copy.deepcopy(cre)
    no_opt["asset_feed_spec"].pop("optimization_type")
    out["no_optimization_type"] = no_opt
    main_only = copy.deepcopy(cre)
    main_only["asset_feed_spec"]["images"][0]["adlabels"] = [{"name": MAIN}]
    out["file_with_only_the_main_label"] = main_only
    one_rule = copy.deepcopy(cre)
    one_rule["asset_feed_spec"]["asset_customization_rules"] = one_rule["asset_feed_spec"]["asset_customization_rules"][:1]
    out["one_rule"] = one_rule
    empty_vertical = copy.deepcopy(cre)
    empty_vertical["asset_feed_spec"]["asset_customization_rules"][1]["customization_spec"] = {}
    out["empty_vertical_rule"] = empty_vertical
    no_title = copy.deepcopy(cre)
    no_title["asset_feed_spec"].pop("titles")
    out["no_titles"] = no_title
    return out


def test_write_policy_accepts_the_one_file_labelled_website_feed_and_the_page_helper_agrees(tmp_path):
    cre = _labelled_params(tmp_path)
    assert wp.check(ACT, "POST", f"/{ACT}/adcreatives", cre) == "adcreatives"
    bad = _bad_variants(cre)
    rows = [("acl3080_ok", cre, False, True, "")] + [(f"acl3080_{k}", v, False, False, "") for k, v in bad.items()]
    out = _node_matrix(rows)
    for name, _params, _on_ad, allowed, _edge in rows:
        if allowed:
            assert out[name].get("body") == {"id": "5"}, (name, out[name])
        else:
            assert out[name].get("error") == "write_refused", (name, out[name])


def test_write_policy_refuses_one_file_with_only_the_main_label(tmp_path):
    bad = _bad_variants(_labelled_params(tmp_path))
    for name, params in bad.items():
        with pytest.raises(wp.WriteRefused):
            wp.check(ACT, "POST", f"/{ACT}/adcreatives", params)


def test_one_file_with_labelled_texts_but_no_optimization_type_is_refused(tmp_path):
    params = _bad_variants(_labelled_params(tmp_path))["no_optimization_type"]
    with pytest.raises(wp.WriteRefused, match="optimization_type"):
        wp.check(ACT, "POST", f"/{ACT}/adcreatives", params)


# ───────────────────────── readback and reuse (BC-3, BC-12) ─────────────────────────

def _split_file_rows(meta):
    """What Ads Manager's own readback showed (ACL-2584): one file as two rows with the same id."""
    for cre in _objs(meta, "creative"):
        fs = cre.get("asset_feed_spec")
        if fs and len(fs.get("images") or []) == 1:
            row = fs["images"][0]
            fs["images"] = [{**row, "adlabels": [{"name": MAIN}]}, {**row, "adlabels": [{"name": VERT}]}]


def test_readback_of_the_one_file_labelled_feed_matches_when_meta_splits_the_file(tmp_path):
    meta = FakeMeta()
    original = meta.request

    def request(*a, **kw):
        _split_file_rows(meta)
        return original(*a, **kw)

    meta.request = request
    out, _ = _run(meta, _two_ads(tmp_path))
    assert out.error == "" and out.readback["ok"], out.mismatches


@pytest.mark.parametrize("split", [False, True])
def test_reuse_of_an_earlier_one_file_labelled_creative(tmp_path, split):
    cre = _labelled_params(tmp_path)
    row = {"id": "123", "account_id": ACT.removeprefix("act_"), **copy.deepcopy(cre)}
    if split:
        img = row["asset_feed_spec"]["images"][0]
        row["asset_feed_spec"]["images"] = [{**img, "adlabels": [{"name": VERT}]}, {**img, "adlabels": [{"name": MAIN}]}]
    assert rec.matches(ACT, cre, row)
    other = copy.deepcopy(row)
    other["asset_feed_spec"]["images"][0]["hash"] = "f" * 32
    assert not rec.matches(ACT, cre, other)


# ───────────────────────── identical vertical copy (BC-7) ─────────────────────────

def test_identical_vertical_copy_in_a_two_ad_set_publishes_as_labelled_feed(tmp_path):
    d = _two_ads(tmp_path)
    ad = d.ad_sets[0].ads[0]
    Path(ad.creative_path).write_bytes(png(1080, 1080, salt="same"))
    copy_file = tmp_path / "1000_story.png"
    copy_file.write_bytes(png(1080, 1080, salt="same"))
    ad.vertical_filename, ad.vertical_path = copy_file.name, str(copy_file)
    meta = FakeMeta()
    out, _ = _run(meta, d)
    assert out.error == "" and out.readback["ok"], (out.error, out.mismatches)
    assert any("it will be used once as the main file" in w for w in out.warnings)
    fs = next(c for c in _objs(meta, "creative") if "asset_feed_spec" in c)["asset_feed_spec"]
    assert len(fs["images"]) == 1 and _labels(fs["images"][0]) == [MAIN, VERT]
    assert "is_dynamic_creative" not in _objs(meta, "adset")[0]


def test_identical_vertical_copy_of_a_single_ad_is_still_refused(tmp_path):
    d = _two_ads(tmp_path)
    d.ad_sets[0].ads.pop()
    ad = d.ad_sets[0].ads[0]
    Path(ad.creative_path).write_bytes(png(1080, 1080, salt="same"))
    copy_file = tmp_path / "1000_story.png"
    copy_file.write_bytes(png(1080, 1080, salt="same"))
    ad.vertical_filename, ad.vertical_path = copy_file.name, str(copy_file)
    out, _ = _run(FakeMeta(), d)
    assert "run as Dynamic Creative" in out.error

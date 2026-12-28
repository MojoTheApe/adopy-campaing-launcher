"""ACL-3047: two-file pair problems that Meta would accept publish with a note (owner rule: publishing beats blocking).

- An aspect ratio outside 1:1 / 4:5 (main) or 9:16 / 1:1 (Stories / Reels), or a size that cannot be read, is a
  note on the ad and a `vertical_ratio` warning; the pair is published with both labelled files.
- An image paired with a video stays an error (our feed structure needs one media type) whenever both files are used.
- Advantage+ placements or Manual placements of one group: the file that has no placement is dropped with a note
  (Stories-only placements run the Stories / Reels file as the only file).
- The Check plan page and the server agree on which Stories / Reels file is really used.
No live account: FakeMeta / FormMeta / AuditMeta only.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.fb_api import creator as cr  # noqa: E402
from src.fb_api import preflight_rules as pf  # noqa: E402
from tests.test_acl1761_api_create import ACT, FakeMeta, _run  # noqa: E402
from tests.test_acl1774_texts_vertical import _ad_with, _creative, png  # noqa: E402

ADVANTAGE = {"mode": "advantage_plus"}
FEED_ONLY = {"mode": "manual", "facebook_positions": ["feed"], "instagram_positions": ["stream"]}
STORIES_ONLY = {"mode": "manual", "facebook_positions": ["story"], "instagram_positions": ["story", "reels"]}
BOTH = {"mode": "manual", "facebook_positions": ["feed", "story"], "instagram_positions": ["stream", "story"]}


def _sub(tmp_path: Path, name: str) -> Path:
    p = tmp_path / name
    p.mkdir(exist_ok=True)
    return p


def _uploads(meta) -> list[str]:
    return [p for p, _ in meta.posts if p.endswith(("/adimages", "/advideos"))]


def _ad_notes(warnings, i=1) -> list[str]:
    return [w for w in warnings if w.startswith(f"Ad {i}:") and "Stories / Reels" in w]


# ───────────────────────── Task 1: ratios and unreadable size ─────────────────────────

@pytest.mark.parametrize("main,vertical,message", [
    ((1080, 1920), (1080, 1920), "the main file must be 1:1 or 4:5"),
    ((1920, 1080), (1080, 1920), "the main file must be 1:1 or 4:5"),
    ((1080, 1080), (1080, 1350), "or 1:1 (for example 1080x1080)"),
    ((1080, 1350), (1200, 628), "must be 9:16"),
])
def test_wrong_ratio_publishes_with_a_note(tmp_path, main, vertical, message):
    meta = FakeMeta()
    out, _ = _run(meta, _ad_with(tmp_path, main=main, vertical=vertical))
    assert out.error == "" and out.readback["ok"], (out.error, out.mismatches)
    assert any(message in w for w in out.warnings), out.warnings
    fs = _creative(meta)["asset_feed_spec"]
    assert [r["image_label"]["name"] for r in fs["asset_customization_rules"]] == ["acl_vertical", "acl_main"]
    assert len(_uploads(meta)) == 2


def test_unreadable_vertical_size_publishes_with_a_note(tmp_path):
    d = _ad_with(tmp_path)
    Path(d.ad_sets[0].ads[0].vertical_path).write_bytes(b"not an image at all")
    meta = FakeMeta()
    out, _ = _run(meta, d)
    assert out.error == "", out.error
    assert any("cannot be read" in w for w in out.warnings), out.warnings
    assert len(_uploads(meta)) == 2
    from tests.test_acl1819_preflight import _audit

    d2 = _ad_with(_sub(tmp_path, "audit"))
    Path(d2.ad_sets[0].ads[0].vertical_path).write_bytes(b"not an image at all")
    row = {v["rule"]: v for v in _audit(FakeMeta(), d2).audit}["vertical_ratio"]
    assert row["status"] == "warning" and "cannot be read" in row["detail"], row


def test_audit_ratio_row_is_a_warning(tmp_path):
    from tests.test_acl1819_preflight import _audit

    out = _audit(FakeMeta(), _ad_with(tmp_path, main=(1080, 1080), vertical=(1080, 1350)))
    row = {v["rule"]: v for v in out.audit}["vertical_ratio"]
    assert row["status"] == "warning" and "9:16" in row["detail"] and row["ads"] == [1], row
    ok = _audit(FakeMeta(), _ad_with(_sub(tmp_path, "ok")))
    assert {v["rule"]: v for v in ok.audit}["vertical_ratio"]["status"] == "ok"


def test_image_plus_video_pair_is_still_an_error(tmp_path):
    d = _ad_with(tmp_path)
    d.ad_sets[0].placements = BOTH
    d.ad_sets[0].ads[0].vertical_path = str(tmp_path / "x.mp4")
    with pytest.raises(cr.PlanError, match="two images or two videos"):
        cr.plan_from_draft(d)
    # Server row: a plan forced to mixed kinds (the plan check above stops it earlier in real runs).
    good = _ad_with(_sub(tmp_path, "srv"))
    plan = cr.plan_from_draft(good)
    plan.ad_sets[0].ads[0].vertical_kind = "video"
    from src.fb_api import facts_cache
    from src.fb_api import graph as g

    facts_cache.default().clear()
    meta = FakeMeta()
    client = g.GraphClient(meta, allow_writes=False, sleep=lambda s: None, min_interval_s=0.0, max_calls=60)
    creator = cr.CampaignCreator(client, cr.preflight_account(client, ACT), cr.TargetingResolver(client),
                                 sleep=lambda s: None)
    out = creator.plan_only(plan)
    row = {v["rule"]: v for v in out.audit}["vertical_ratio"]
    assert row["status"] == "error" and "video" in row["detail"], row


def test_vertical_ratio_rule_is_a_warning_in_the_table():
    assert pf.RULE_BY_ID["vertical_ratio"]["severity"] == "warning"
    assert pf.JSON_PATH.read_text(encoding="utf-8") == pf.export_json()


# ───────────────────────── Task 2: the unused file of a pair is dropped ─────────────────────────

def test_advantage_two_files_publish_without_the_vertical(tmp_path):
    d = _ad_with(tmp_path)
    d.ad_sets[0].placements = dict(ADVANTAGE)
    plan = cr.plan_from_draft(d)
    ad = plan.ad_sets[0].ads[0]
    assert ad.vertical_path == "" and ad.vertical_kind == ""
    assert cr.MSG_PAIR_ADVANTAGE.format(i=1) in plan.warnings
    assert _ad_notes(plan.warnings) == [cr.MSG_PAIR_ADVANTAGE.format(i=1)], "no second crop note"
    meta = FakeMeta()
    d2 = _ad_with(_sub(tmp_path, "run"))
    d2.ad_sets[0].placements = dict(ADVANTAGE)
    out, _ = _run(meta, d2)
    assert out.error == "" and out.readback["ok"], (out.error, out.mismatches)
    cre = _creative(meta)
    assert "asset_feed_spec" not in cre and "object_story_spec" in cre
    assert len(_uploads(meta)) == 1


def test_advantage_two_files_several_texts_one_ad_goes_dynamic_creative_without_vertical(tmp_path):
    d = _ad_with(tmp_path, texts=2)
    d.ad_sets[0].placements = dict(ADVANTAGE)
    meta = FakeMeta()
    out, _ = _run(meta, d)
    assert out.error == "" and out.readback["ok"], (out.error, out.mismatches)
    ad_set = next(o for o in meta.objects.values() if o["_kind"] == "adset")
    assert ad_set["is_dynamic_creative"] is True
    fs = _creative(meta)["asset_feed_spec"]
    assert "asset_customization_rules" not in fs and len(fs["images"]) == 1 and len(fs["bodies"]) == 3
    assert len(_uploads(meta)) == 1


def test_feed_only_two_files_drop_the_vertical(tmp_path):
    d = _ad_with(tmp_path)
    main = d.ad_sets[0].ads[0].creative_path
    d.ad_sets[0].placements = dict(FEED_ONLY)
    plan = cr.plan_from_draft(d)
    ad = plan.ad_sets[0].ads[0]
    assert ad.vertical_path == "" and ad.vertical_kind == "" and ad.path == main
    assert cr.MSG_PAIR_FEED_ONLY.format(i=1) in plan.warnings


def test_feed_only_two_files_publish_one_file(tmp_path):
    meta = FakeMeta()
    d = _ad_with(tmp_path)
    d.ad_sets[0].placements = dict(FEED_ONLY)
    out, _ = _run(meta, d)
    assert out.error == "" and out.readback["ok"], (out.error, out.mismatches)
    cre = _creative(meta)
    assert "asset_feed_spec" not in cre and "object_story_spec" in cre
    assert len(_uploads(meta)) == 1


def _two_ads_with_pairs(tmp_path, placements):
    from tests.test_acl1761_api_create import _draft

    d = _draft(tmp_path, ads=2)
    d.ad_sets[0].placements = dict(placements)
    for n, ad in enumerate(d.ad_sets[0].ads):
        Path(ad.creative_path).write_bytes(png(1080, 1080, salt=f"main{n}"))
        v = tmp_path / f"{1000 + n}_story.png"
        v.write_bytes(png(1080, 1920, salt=f"vert{n}"))
        ad.vertical_filename, ad.vertical_path = v.name, str(v)
        ad.text_variants = [{"name": f"T{n}{i}", "body": f"Body {n} {i}", "headline": f"Head {n} {i}",
                             "description": f"Desc {n} {i}"} for i in range(2, 4)]
    return d


def test_advantage_two_files_several_texts_two_ads_go_one_file_labelled(tmp_path):
    """Review Focus 1 for a 2+ ad set: the drop runs before `_plan_one_file_labelled` (ACL-3080 Q3)."""
    plan = cr.plan_from_draft(_two_ads_with_pairs(tmp_path, ADVANTAGE))
    st = plan.ad_sets[0]
    assert [a.vertical_path for a in st.ads] == ["", ""] and all(a.one_file_labelled for a in st.ads)
    assert not st.dynamic
    assert [cr.MSG_PAIR_ADVANTAGE.format(i=i) in plan.warnings for i in (1, 2)] == [True, True]
    meta = FakeMeta()
    out, _ = _run(meta, _two_ads_with_pairs(_sub(tmp_path, "run"), ADVANTAGE))
    assert out.error == "" and out.readback["ok"], (out.error, out.mismatches)
    ad_set = next(o for o in meta.objects.values() if o["_kind"] == "adset")
    assert "is_dynamic_creative" not in ad_set
    assert len(_uploads(meta)) == 2, "one file per ad"
    for cre in (o for o in meta.objects.values() if o["_kind"] == "creative"):
        fs = cre["asset_feed_spec"]
        assert len(fs["images"]) == 1
        assert len(fs["images"][0]["adlabels"]) == 2, "both rule labels on the one file (ACL-3080 Q3)"


def test_feed_only_two_files_several_texts_two_ads_publish_first_texts(tmp_path):
    plan = cr.plan_from_draft(_two_ads_with_pairs(tmp_path, FEED_ONLY))
    for a in plan.ad_sets[0].ads:
        assert a.vertical_path == "" and len(a.bodies) == 1 and not a.one_file_labelled
        assert cr.MSG_PAIR_FEED_ONLY.format(i=a.index) in plan.warnings
        assert cr.MSG_ONE_GROUP_FIRST_TEXTS.format(i=a.index) in plan.warnings
    meta = FakeMeta()
    out, _ = _run(meta, _two_ads_with_pairs(_sub(tmp_path, "run"), FEED_ONLY))
    assert out.error == "" and out.readback["ok"], (out.error, out.mismatches)
    assert len(_uploads(meta)) == 2
    assert all("asset_feed_spec" not in o for o in meta.objects.values() if o["_kind"] == "creative")


def test_stories_only_uses_the_vertical_as_the_only_file(tmp_path):
    d = _ad_with(tmp_path, main=(1080, 1350))
    vertical = d.ad_sets[0].ads[0].vertical_path
    d.ad_sets[0].placements = dict(STORIES_ONLY)
    plan = cr.plan_from_draft(d)
    ad = plan.ad_sets[0].ads[0]
    assert ad.path == vertical and ad.kind == "image"
    assert ad.vertical_path == "" and ad.vertical_kind == "" and not ad.uses_feed
    assert cr.MSG_PAIR_STORIES_ONLY.format(i=1) in plan.warnings
    assert _ad_notes(plan.warnings) == [cr.MSG_PAIR_STORIES_ONLY.format(i=1)], "no 'crop the main file' note"
    meta = FakeMeta()
    d2 = _ad_with(_sub(tmp_path, "run"), main=(1080, 1350))
    d2.ad_sets[0].placements = dict(STORIES_ONLY)
    out, _ = _run(meta, d2)
    assert out.error == "" and out.readback["ok"], (out.error, out.mismatches)
    assert len(_uploads(meta)) == 1
    assert "asset_customization_rules" not in json.dumps(_creative(meta))


def test_instant_form_one_group_two_files_several_texts_publishes_first_texts(tmp_path):
    from tests.test_acl2528_form_several_texts import _draft

    d = _draft(tmp_path, texts=2, vertical=True)
    d.ad_sets[0].placements = dict(FEED_ONLY)
    plan = cr.plan_from_draft(d)
    ad = plan.ad_sets[0].ads[0]
    assert cr.MSG_ONE_GROUP_FIRST_TEXTS.format(i=1) in plan.warnings
    assert cr.MSG_PAIR_FEED_ONLY.format(i=1) in plan.warnings
    assert len(ad.bodies) == 1 and ad.vertical_path == ""


def test_both_groups_keep_both_files(tmp_path):
    d = _ad_with(tmp_path)
    d.ad_sets[0].placements = dict(BOTH)
    plan = cr.plan_from_draft(d)
    ad = plan.ad_sets[0].ads[0]
    assert ad.vertical_path and ad.vertical_kind == "image"
    assert not any(m.format(i=1) in plan.warnings
                   for m in (cr.MSG_PAIR_ADVANTAGE, cr.MSG_PAIR_FEED_ONLY, cr.MSG_PAIR_STORIES_ONLY))


def test_manual_without_positions_adds_no_false_pair_note(tmp_path):
    """No position at all is refused by `_plan_placements`; no 'only Stories / Reels' note next to it."""
    d = _ad_with(tmp_path)
    d.ad_sets[0].placements = {"mode": "manual", "facebook_positions": [], "instagram_positions": []}
    with pytest.raises(cr.PlanError) as err:
        cr.plan_from_draft(d)
    assert "Placement selection is invalid" in str(err.value)
    plan_ad = cr.AdPlan(index=1, name="a", kind="image", path="m.png", title="", body="", description="",
                        form_id="", cta="LEARN_MORE")
    plan_ad.vertical_path, plan_ad.vertical_kind = "v.png", "image"
    notes: list[str] = []
    assert cr._drop_unused_pair_file(plan_ad, {"mode": "manual", "facebook_positions": [],
                                               "instagram_positions": []}, notes) is False
    assert notes == [] and plan_ad.path == "m.png" and plan_ad.vertical_path == "v.png"


def test_legacy_placements_keep_both_files(tmp_path):
    """`placements=None` is the legacy full manual list: both groups, both files."""
    d = _ad_with(tmp_path)
    d.ad_sets[0].placements = None
    ad = cr.plan_from_draft(d).ad_sets[0].ads[0]
    assert ad.vertical_path


def test_mixed_kinds_with_advantage_publish_the_main_file(tmp_path):
    d = _ad_with(tmp_path)
    d.ad_sets[0].placements = dict(ADVANTAGE)
    d.ad_sets[0].ads[0].vertical_path = str(tmp_path / "x.mp4")
    plan = cr.plan_from_draft(d)
    ad = plan.ad_sets[0].ads[0]
    assert ad.vertical_path == "" and ad.kind == "image"
    assert cr.MSG_PAIR_ADVANTAGE.format(i=1) in plan.warnings


def test_mixed_kinds_stories_only_are_refused_like_both_groups_before_any_write(tmp_path):
    """ACL-3527: the old Stories / Reels file of the other type never goes live alone."""
    said = []
    for n, placements in enumerate((BOTH, STORIES_ONLY)):
        d = _ad_with(_sub(tmp_path, str(n)))
        video = tmp_path / "x.mp4"
        video.write_bytes(b"0" * 64)
        d.ad_sets[0].ads[0].vertical_path = str(video)
        d.ad_sets[0].placements = dict(placements)
        meta = FakeMeta()
        with pytest.raises(cr.PlanError) as err:
            _run(meta, d)
        said.append(str(err.value))
        assert meta.posts == [] and d.ad_sets[0].ads[0].vertical_path == str(video)
    assert said[0] == said[1] and "the main file is image and the Stories / Reels file is video" in said[1], said


# ───────────────────────── Task 3: page and server agree ─────────────────────────

def _form_inp(**st) -> dict:
    row = {"name": "1000 - T", "file": "1000_img.png", "form_id": "1", "body": "b0", "headline": "",
           "bodies": ["b0", "b1", "b2"], "headlines": [], "cta": "SIGN_UP", "vertical_file": "1000_story.png"}
    a_set = {"name": "S", "destination": "instant_form", "age_min": 35, "age_max": 35, "ads": [row]}
    a_set.update(st)
    return {"objective": "leads", "link": "https://t.example.com/c", "country": "Mexico", "budget": "20",
            "ad_sets": [a_set]}


def _status(inp: dict, rule: str) -> str:
    return {v["rule"]: v for v in pf.evaluate_client(inp)}[rule]["status"]


@pytest.mark.parametrize("st,status", [
    ({"placement_auto": True}, "ok"),
    ({"placement_one_group": True}, "ok"),
    ({}, "warning"),
    ({"placement_auto": False}, "warning"),
])
def test_server_mirror_reads_the_effective_vertical(st, status):
    assert _status(_form_inp(**st), "feed_texts") == status


@pytest.mark.parametrize("st,status", [({"placement_auto": True}, "ok"), ({}, "warning")])
def test_stories_first_note_reads_the_effective_vertical(st, status):
    """A one-ad Website set with several texts: only a really sent vertical file makes a labelled feed."""
    inp = _form_inp(destination="website", **st)
    inp["ad_sets"][0]["ads"][0]["headline"] = "Head"
    assert _status(inp, "texts_stories_first") == status


def test_page_and_server_agree_on_dropped_vertical():
    from tests.test_acl1819_preflight import _harness

    fixtures = {"auto": _form_inp(placement_auto=True), "one": _form_inp(placement_one_group=True),
                "both": _form_inp(), "web_auto": _form_inp(placement_auto=True, destination="website"),
                "web_both": _form_inp(destination="website")}
    js = _harness("--evaluate", fixtures)
    for name, inp in fixtures.items():
        assert js[name] == pf.evaluate_client(inp), name
    assert {v["rule"]: v for v in js["auto"]}["feed_texts"]["status"] == "ok"
    assert {v["rule"]: v for v in js["both"]}["feed_texts"]["status"] == "warning"


def test_page_sends_placement_auto_only_for_advantage_plus():
    html = (ROOT / "src" / "web" / "templates" / "report.html").read_text(encoding="utf-8")
    assert "placement_auto: placementAuto(" in html
    assert "mode === 'advantage_plus'" in html or 'mode === "advantage_plus"' in html


def test_builder_placement_notes_no_longer_say_two_files_are_refused():
    html = (ROOT / "src" / "web" / "templates" / "report.html").read_text(encoding="utf-8")
    assert "Use one media file." not in html and "Two files require both Feed and Stories / Reels." not in html

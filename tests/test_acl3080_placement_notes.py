"""ACL-3080 (Q4, owner 2026-12-06): placement conflicts with several texts publish with a note, not a block.

- Instant Form, manual placements of one group, no vertical file: the first texts go as a plain creative.
- `texts_stories_first`: a labelled feed that reaches Stories / Reels shows there only text 1 and headline 1
  (grey note on the page, same verdict on the server).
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
from tests.test_acl1775_instant_forms import FormMeta, _run  # noqa: E402
from tests.test_acl1819_preflight import _harness  # noqa: E402
from tests.test_acl2528_form_several_texts import _draft  # noqa: E402

FEED_ONLY = {"mode": "manual", "facebook_positions": ["feed"], "instagram_positions": ["stream"]}
STORIES_ONLY = {"mode": "manual", "facebook_positions": ["story"], "instagram_positions": ["story", "reels"]}


def _objs(meta, kind):
    return [o for o in meta.objects.values() if o["_kind"] == kind]


# ───────────────────────── server: Instant Form, one placement group ─────────────────────────

@pytest.mark.parametrize("placements", [FEED_ONLY, STORIES_ONLY])
def test_instant_form_one_placement_group_publishes_the_first_texts_with_a_note(tmp_path, placements):
    d = _draft(tmp_path, texts=2)
    d.ad_sets[0].placements = placements
    meta = FormMeta()
    out, _ = _run(meta, d)
    assert out.error == "" and out.readback["ok"], (out.error, out.mismatches)
    cre, = _objs(meta, "creative")
    assert "asset_feed_spec" not in cre, "no feed: one placement group has no second rule"
    story = json.dumps(cre["object_story_spec"])
    assert "Body variant" not in story and "Head variant" not in story
    assert any("only Feed or only Stories / Reels placements are selected" in w for w in out.warnings), out.warnings


def test_instant_form_one_group_with_a_vertical_file_publishes_the_first_texts(tmp_path):
    """ACL-3047 (was: refused): the unused Stories / Reels file is dropped, then the first texts go with a note."""
    d = _draft(tmp_path, texts=1, vertical=True)
    d.ad_sets[0].placements = FEED_ONLY
    plan = cr.plan_from_draft(d)
    ad = plan.ad_sets[0].ads[0]
    assert ad.vertical_path == "" and len(ad.bodies) == 1
    assert cr.MSG_PAIR_FEED_ONLY.format(i=1) in plan.warnings
    assert cr.MSG_ONE_GROUP_FIRST_TEXTS.format(i=1) in plan.warnings


# ───────────────────────── page and server: texts_stories_first ─────────────────────────

def _ad(name, *, texts=2, vertical=""):
    bodies = [f"body {name} {i}" for i in range(texts)]
    return {"name": name, "file": f"{name}.png", "vertical_file": vertical, "body": bodies[0], "bodies": bodies,
            "headline": "Head", "headlines": ["Head"], "cta": "LEARN_MORE", "form_id": "1"}


def _inp(ads, *, dest="website", **set_keys):
    return {"objective": "leads", "link": "https://example.invalid/l?utm_source=x", "country": "US", "budget": 20,
            "ad_sets": [{"name": "S", "destination": dest, "age_min": 25, "age_max": 55, "ads": ads, **set_keys}]}


def _verdict(inp):
    return {v["rule"]: v for v in pf.evaluate_client(inp)}.get("texts_stories_first")


CASES = {
    "vertical_file": (_inp([_ad("A1", vertical="A1_story.png")]), "warning", [1]),
    "instant_form_default_placements": (_inp([_ad("A1")], dest="instant_form"), "warning", [1]),
    "two_website_ads": (_inp([_ad("A1"), _ad("A2", texts=1)]), "warning", [1]),
    "one_text": (_inp([_ad("A1", texts=1, vertical="A1_story.png")]), "ok", []),
    "single_website_ad_dynamic_creative": (_inp([_ad("A1")]), "ok", []),
    # Review follow-up: one placement group cuts the ad to the first texts - the same grey note says so.
    "feed_only_manual": (_inp([_ad("A1"), _ad("A2", texts=1)], placement_one_group=True), "warning", [1]),
    "stories_only_manual": (_inp([_ad("A1"), _ad("A2", texts=1)], placement_one_group=True), "warning", [1]),
    "instant_form_feed_only": (_inp([_ad("A1")], dest="instant_form", placement_one_group=True), "warning", [1]),
}


@pytest.mark.parametrize("name", list(CASES))
def test_stories_note_on_page_and_server(name):
    inp, status, ads = CASES[name]
    v = _verdict(inp)
    assert v["status"] == status and v["ads"] == ads, v
    assert _harness("--evaluate", {name: inp})[name] == pf.evaluate_client(inp)


def test_no_stories_note_for_one_text():
    assert _verdict(CASES["one_text"][0])["status"] == "ok"


def test_feed_only_manual_placements_note_the_first_texts():
    """Plan named this `..._have_no_stories_note`; review (2026-12-06): the page must say the texts are cut."""
    assert _verdict(CASES["feed_only_manual"][0])["status"] == "warning"


def test_stories_note_is_a_grey_info_line_on_the_page():
    rule = next(r for r in pf.RULES if r["id"] == "texts_stories_first")
    assert rule["severity"] == pf.WARNING and rule["topic"] == "creative" and rule["side"] == "client"
    assert "Stories / Reels show only primary text 1 and headline 1" in rule["hint"]
    assert "goes with primary text 1, headline 1 and description 1" in rule["hint"]
    assert "texts_stories_first" in {r["id"] for r in json.loads(pf.JSON_PATH.read_text(encoding="utf-8"))["rules"]}
    tpl = (ROOT / "src/web/templates/report.html").read_text(encoding="utf-8")
    assert "texts_stories_first: 1" in tpl

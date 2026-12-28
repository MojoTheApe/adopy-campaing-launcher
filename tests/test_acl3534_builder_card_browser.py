"""ACL-3534: форма билда наполняет пустую карточку билдера всеми полями (настоящая страница, без сети)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_acl3532_builder_card_browser import FILL, POST  # noqa: E402
from test_drawer_review_browser import browser, ui, add  # noqa: E402,F401
from test_acl3534_best_builds_api import record, spec_row  # noqa: E402

from src.fb_api.preflight_rules import ALLOWED_CTA  # noqa: E402
from src.web import best_builds as page_code, build_records as br  # noqa: E402

WRITE = """(card) => { const slot = document.querySelectorAll('.cb-slot')[1];
  cbKeep.writeSlot(slot, card); return cbKeep.readSlot(slot); }"""


def lost(sent, after):
    """Пустые набираемые тексты и «daily» карточка в черновик не пишет."""
    return {k: (v, after["fields"].get(k)) for k, v in sent["fields"].items()
            if (after["fields"].get(k) or "") != v and (k, v) != ("budget_type", "daily")}


def test_form_of_a_saved_build_refills_an_empty_card(ui):  # noqa: F811
    page, _ = ui
    add(page, count=2)
    page.evaluate(FILL)
    before = page.evaluate("() => cbKeep.readSlot(document.querySelectorAll('.cb-slot')[0])")
    saved = br.forms_from_post(dict(page.evaluate(POST)), {"C": 0})["C"]
    launch = page_code.from_record("One", record(form=saved))
    form, missing = page_code.form_of(launch, "Nvidia", None)
    after = page.evaluate(WRITE, form)
    assert missing[0] == "end_time" and form["fields"]["end_time"] == "" == form["fields"]["start_time"]
    assert not lost(form, after)
    kept = {k: v for k, v in before["fields"].items() if after["fields"].get(k) != v}
    assert set(kept) <= {"end_time", "name"}, kept       # кроме дат, пустая карточка получила всё
    assert after["fields"]["ad_0_tbody1"] == "Typed body" and after["shown"]["targeting"] == "T1" and after["hints"] == before["hints"]


def test_form_of_an_old_campaign_refills_an_empty_card(ui):  # noqa: F811
    page, _ = ui
    page.evaluate("(cta) => { window.ACL_FB_BACKEND = 'api'; window.CB_PREFLIGHT_RULES = {consts: {allowed_cta: cta}}; }",
                  {k: list(v) for k, v in ALLOWED_CTA.items()})
    add(page, count=2)
    row = spec_row()
    row["spec"]["adsets"][0].update(gender="men", device="mobile", os_min="14", languages=["English"],
                                    placements={"mode": "manual", "facebook_positions": ["feed"], "instagram_positions": ["stream"]})
    row["spec"]["adsets"].append({**row["spec"]["adsets"][0], "index": 2, "name": "Second", "age_min": 40, "destination": "instant_form"})
    row["spec"]["ads"].append({**row["spec"]["ads"][0], "index": 2, "name": "coffee - Own", "kind": "image", "cta": "SIGN_UP"})
    form, missing = page_code.form_of(page_code.from_spec(row), "Nvidia", page_code.Library([("V/1_es_2543_story.mp4", "1_es_2543_story.mp4")]))
    assert missing == ["page_id", "pixel_id", "adset_1_language", "ad_1_form_id", "ad_1_creative_file"]
    after = page.evaluate(WRITE, form)
    assert not lost(form, after), lost(form, after)
    assert (after["ads"], after["fields"]["ad_1_adset"], after["fields"]["ad_1_tname"]) == (2, "1", "Own")

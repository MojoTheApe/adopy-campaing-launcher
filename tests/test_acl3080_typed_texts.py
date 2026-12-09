"""ACL-3080 phase 1: primary texts, headlines and descriptions typed straight into the ad card.

The Type mode of an ad sends `typed_texts` (independent lists of up to 5 primary texts, headlines and
descriptions plus a Text name). The library path stays as it was. No Meta and no browser here: the form
parser, the draft, `enrich_draft` with a library that must not be read, and the plan.
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.fb_ads_rpa.draft import AdDraft, AdSetDraft, CampaignDraft, share_first_headline, typed_text_name  # noqa: E402
from src.fb_api import creator as cr  # noqa: E402
from tests.test_acl1761_api_create import _draft  # noqa: E402


def _fields(**over):
    f = {"country": "Mexico", "account_label": "Acc", "tracking_link": "https://t.invalid/x", "camp_count": "1",
         "camp_0_name": "MX_test", "camp_0_ad_count": "1", "camp_0_budget": "20",
         "camp_0_ad_0_creative_file": "2613_7_clip.mp4", "camp_0_ad_0_copy": "T1"}
    f.update(over)
    return f


def _typed(name="", bodies=(), headlines=(), descriptions=()):
    return {"name": name, "bodies": list(bodies), "headlines": list(headlines),
            "descriptions": list(descriptions)}


def _plan_ads(draft):
    return cr.plan_from_draft(draft).ad_sets[0].ads


def _make_typed(ad, **kw):
    ad.typed_texts = _typed(**kw)
    ad.copy_name = ""
    ad.ad_body = (kw.get("bodies") or [""])[0]
    ad.ad_title = (kw.get("headlines") or [""])[0]
    ad.ad_link_description = (kw.get("descriptions") or [""])[0]


# ───────────────────────── form → slot ─────────────────────────

def test_form_without_text_mode_builds_the_same_slot_as_before():
    from src.web import app as web

    _, _, (slot,) = web._parse_build_upload_form(_fields(camp_0_ad_0_copy2="T2", camp_0_ad_0_copy3="T3"))
    assert slot["copy"] == "T1" and slot["copy2"] == "T2" and slot["copy_more"] == ["T3"]
    assert "typed_texts" not in slot
    # Library mode sent explicitly (or the typed fields left behind in the form) changes nothing.
    _, _, (same,) = web._parse_build_upload_form(_fields(
        camp_0_ad_0_copy2="T2", camp_0_ad_0_copy3="T3", camp_0_ad_0_text_mode="library",
        camp_0_ad_0_tbody1="typed but not sent", camp_0_ad_0_thead1="H", camp_0_ad_0_tname="N"))
    assert same == slot


def test_typed_form_builds_typed_texts_and_drops_empty_lines():
    from src.web import app as web

    _, _, (slot,) = web._parse_build_upload_form(_fields(
        camp_0_ad_0_text_mode="typed", camp_0_ad_0_tbody1=" A ", camp_0_ad_0_tbody2="  ",
        camp_0_ad_0_tbody3="B", camp_0_ad_0_thead1="H1", camp_0_ad_0_thead2="H2", camp_0_ad_0_thead3="H3",
        camp_0_ad_0_tdesc1="", camp_0_ad_0_tname=" My name ",
        camp_0_ad_0_copy2="Library T2", camp_0_ad_0_copy3="Library T3"))
    assert slot["typed_texts"] == {"name": "My name", "bodies": ["A", "B"], "headlines": ["H1", "H2", "H3"],
                                   "descriptions": []}
    # The library fields left in the form are ignored: `copy` is empty, no `copy2` / `copy_more`.
    assert slot["copy"] == "" and "copy2" not in slot and "copy_more" not in slot


def test_more_than_five_typed_lines_reach_the_slot_for_the_plan_to_refuse():
    from src.web import app as web

    extra = {f"camp_0_ad_0_thead{n}": f"H{n}" for n in range(1, 7)}
    _, _, (slot,) = web._parse_build_upload_form(_fields(camp_0_ad_0_text_mode="typed", **extra))
    assert slot["typed_texts"]["headlines"] == [f"H{n}" for n in range(1, 7)]


def test_typed_ad_is_refused_on_the_rpa_backend(monkeypatch):
    from src.web import app as web
    from src.web import publish_api

    monkeypatch.setattr(publish_api, "api_enabled", lambda: False)
    refusal = web._api_only_fields_refusal([{"name": "x", "typed_texts": _typed(bodies=["A"])}])
    assert refusal is not None and refusal.status_code == 409
    assert "Typed texts" in refusal.body.decode()
    assert web._api_only_fields_refusal([{"name": "x", "copy": "T1"}]) is None


def test_slot_to_draft_carries_typed_texts():
    from src.fb_ads_rpa.build_draft import slots_to_campaign_drafts

    slot = {"name": "MX_test", "targeting": "", "os": "All", "age": "25-55", "budget": "20",
            "creative_type": "Video", "creative_file": "a.mp4", "copy": "",
            "typed_texts": _typed("N", ["A"], ["H1", "H2"], [])}
    (draft,) = slots_to_campaign_drafts([slot], country="MX", account_label="Acc")
    ad = draft.ad_sets[0].ads[0]
    assert ad.typed_texts == _typed("N", ["A"], ["H1", "H2"], [])
    assert ad.typed_texts is not slot["typed_texts"]
    assert ad.copy_name == "" and ad.set_titles is None and ad.set_descriptions is None


def test_event_log_keeps_the_typed_texts_slot_key():
    from src.acl_event_log import events

    assert "typed_texts" in events._SLOT_KEYS


# ───────────────────────── enrich ─────────────────────────

def _enrich(monkeypatch, tmp_path, ads, lib=None):
    from src.fb_ads_rpa import enrich_draft as en

    def lookup(name):
        if lib is None:
            raise AssertionError(f"the library was read for {name!r}")
        return lib[name]

    monkeypatch.setattr(en, "load_ad_account_map", lambda p: {})
    monkeypatch.setattr(en, "resolve_account_entry",
                        lambda *a: SimpleNamespace(ad_account_id="act_test", page_id="page", profile_id="profile"))
    monkeypatch.setattr(en, "lookup_ad_copy_by_title", lookup)
    draft = CampaignDraft("SA_x", "SA", "Acc", ad_sets=[AdSetDraft("SA_x", ads=ads)])
    en.enrich_campaign_drafts([draft], account_label="Acc", upload_fb_path=str(tmp_path / "none.xlsx"),
                              ad_account_map_path=str(tmp_path / "map.csv"), creatives_root=str(tmp_path),
                              preview_mode=True)
    return draft


def test_enrich_does_not_read_the_library_for_a_typed_ad(monkeypatch, tmp_path):
    ad = AdDraft(creative_filename="2613_7_clip.mp4", creative_type="Video",
                 typed_texts=_typed("", ["Body one", "Body two"], ["H1", "H2"], ["D1"]))
    draft = _enrich(monkeypatch, tmp_path, [ad])
    assert (ad.ad_body, ad.ad_title, ad.ad_link_description, ad.ad_body2) == ("Body one", "H1", "D1", "")
    assert ad.copy_name == "" and ad.copy2_name == "" and ad.more_copy_names == [] and ad.text_variants == []
    assert not [e for e in draft.errors if "text" in e.lower()], draft.errors
    # The rest of the loop still runs for a typed ad: the file is found.
    assert ad.creative_path and ad.creative_path.endswith("2613_7_clip.mp4")


def test_typed_ad_without_headline_has_no_headline(monkeypatch, tmp_path):
    ad = AdDraft(creative_filename="a.png", typed_texts=_typed("Named text", ["Body"], [], []))
    _enrich(monkeypatch, tmp_path, [ad])
    assert ad.ad_title == "", "the Text name never becomes a headline"
    assert ad.ad_name().endswith("Named text")


def test_empty_typed_set_is_a_warning_not_an_error(monkeypatch, tmp_path):
    ad = AdDraft(creative_filename="a.png", typed_texts=_typed())
    draft = _enrich(monkeypatch, tmp_path, [ad])
    assert any("Typed texts of ad" in w and "the ad goes without text" in w for w in draft.warnings), draft.warnings
    assert not [e for e in draft.errors if "text" in e.lower()], draft.errors


def test_typed_ad_next_to_a_library_ad_reads_the_library_only_for_the_library_ad(monkeypatch, tmp_path):
    lib = {"T1": {"headline": "Lib head", "body": "Lib body", "description": "Lib desc"}}
    one = AdDraft(creative_filename="a.png", copy_name="T1")
    two = AdDraft(creative_filename="b.png", typed_texts=_typed("", ["Typed body"], ["Own head"], []))
    _enrich(monkeypatch, tmp_path, [one, two], lib=lib)
    assert (one.ad_title, one.ad_body) == ("Lib head", "Lib body")
    # ACL-2406: ad 2 takes the headline and description of the library Ad 1.
    assert (two.ad_body, two.ad_title, two.ad_link_description) == ("Typed body", "Lib head", "Lib desc")
    assert two.set_titles == ["Lib head"] and two.set_descriptions == ["Lib desc"]


# ───────────────────────── plan ─────────────────────────

def test_plan_takes_independent_lists(tmp_path):
    d = _draft(tmp_path, ads=1)
    _make_typed(d.ad_sets[0].ads[0], bodies=["Only body"], headlines=["H1", "H2", "H3"])
    ad, = _plan_ads(d)
    assert ad.bodies == ["Only body"] and ad.titles == ["H1", "H2", "H3"] and ad.descriptions == []
    assert (ad.body, ad.title, ad.description) == ("Only body", "H1", "")
    assert ad.multi_text


def test_typed_texts_ignore_stale_library_variants(tmp_path):
    d = _draft(tmp_path, ads=1, body2="Library body two")
    ad = d.ad_sets[0].ads[0]
    ad.text_variants = [{"name": "T3", "body": "Library three", "headline": "LH", "description": "LD"}]
    _make_typed(ad, bodies=["Typed"], headlines=["H"])
    plan_ad, = _plan_ads(d)
    assert (plan_ad.bodies, plan_ad.titles, plan_ad.descriptions) == (["Typed"], ["H"], [])


def test_six_headlines_are_a_plan_problem(tmp_path):
    d = _draft(tmp_path, ads=1)
    _make_typed(d.ad_sets[0].ads[0], bodies=["B"], headlines=[f"H{n}" for n in range(1, 7)])
    with pytest.raises(cr.PlanError) as exc:
        cr.plan_from_draft(d)
    assert "up to 5 headlines per ad (got 6)" in str(exc.value)


def test_headline_over_255_is_a_plan_problem(tmp_path):
    d = _draft(tmp_path, ads=1)
    _make_typed(d.ad_sets[0].ads[0], bodies=["B"], headlines=["ok", "x" * 256])
    with pytest.raises(cr.PlanError) as exc:
        cr.plan_from_draft(d)
    assert "headline 2 is 256 characters long, the limit is 255" in str(exc.value)


def test_primary_text_over_1024_is_a_plan_problem(tmp_path):
    d = _draft(tmp_path, ads=1)
    _make_typed(d.ad_sets[0].ads[0], bodies=["y" * 1025], headlines=["H"])
    with pytest.raises(cr.PlanError) as exc:
        cr.plan_from_draft(d)
    assert "primary text 1 is 1025 characters long, the limit is 1024" in str(exc.value)


def test_library_draft_plan_is_unchanged(tmp_path):
    """The library path keeps its plan: explicit expectations taken on main before ACL-3080."""
    d = _draft(tmp_path, ads=2)
    d.ad_sets[0].ads[0].ad_link_description = "Desc one"
    d.ad_sets[0].ads[1].ad_title = "Own headline that is not used"
    one, two = _plan_ads(d)
    assert (one.title, one.body, one.description) == ("Head 0", "Body 0", "Desc one")
    assert (one.bodies, one.titles, one.descriptions) == (["Body 0"], ["Head 0"], ["Desc one"])
    assert (two.title, two.body, two.description) == ("Head 0", "Body 1", "Desc one")
    assert (two.bodies, two.titles, two.descriptions) == (["Body 1"], ["Head 0"], ["Desc one"])
    assert one.name == "1000 - Text0" and two.name == "1001 - Text1"
    single, = _plan_ads(_draft(tmp_path, ads=1, body2="Second body"))
    assert (single.title, single.body, single.description) == ("Head 0", "Body 0", "Desc")
    assert (single.bodies, single.titles, single.descriptions) == (["Body 0", "Second body"], ["Head 0"], ["Desc"])
    # Library ad 2 with an empty Primary text 1 keeps its empty `body` (ACL-2528), only `bodies` has the variant.
    d = _draft(tmp_path, ads=2)
    d.ad_sets[0].ads[1].ad_body = ""
    _, two = _plan_ads(d)
    assert two.body == "" and two.bodies == []


# ───────────────────────── Text name ─────────────────────────

@pytest.mark.parametrize("name,bodies,headlines,expected", [
    ("", ["Buscas una segunda oportunidad hoy mismo"], ["H"], "Buscas una segunda oportunidad"),
    ("", ["  Buscas   una\nsegunda  "], [], "Buscas una segunda"),
    ("", ["Supercalifragilisticexpialidocious-and-more"], [], "Supercalifragilisticexpialidoc"),
    ("", [], ["Only a headline here"], "Only a headline here"),
    ("", ["", "  "], ["Headline wins when bodies are blank"], "Headline wins when bodies are"),
    ("  My own name  ", ["Body"], ["H"], "My own name"),
    ("", [], [], ""),
    ("", ["Exactly thirty characters long"], [], "Exactly thirty characters long"),
])
def test_typed_text_name(name, bodies, headlines, expected):
    got = typed_text_name(name, bodies, headlines)
    assert got == expected
    assert name.strip() or len(got) <= 30


def test_ad_name_uses_the_typed_text_name():
    ad = AdDraft(creative_filename="7_es_2613_post.mp4", typed_texts=_typed("", ["Buscas una segunda vida"], ["H"]))
    assert ad.ad_name() == "2613 7 - Buscas una segunda vida"
    named = AdDraft(creative_filename="7_es_2613_post.mp4", typed_texts=_typed("Promo A", ["Body"]))
    assert named.ad_name() == "2613 7 - Promo A"


# ───────────────────────── ACL-2406 with a typed Ad 1 ─────────────────────────

def test_ads_2_plus_inherit_all_headlines_of_a_typed_ad_1(tmp_path):
    d = _draft(tmp_path, ads=3)
    one, two, three = d.ad_sets[0].ads
    _make_typed(one, bodies=["Body A"], headlines=["H1", "H2", "H3"], descriptions=["D1", "D2"])
    _make_typed(two, bodies=["Body B"], headlines=["Own head ignored"])
    share_first_headline(d)
    assert one.set_titles is None and one.set_descriptions is None
    for ad in (two, three):
        assert ad.set_titles == ["H1", "H2", "H3"] and ad.set_descriptions == ["D1", "D2"]
        assert (ad.ad_title, ad.ad_link_description) == ("H1", "D1")
    # Each ad's texts are planned on their own: the set-level rules of several ads are Task 4's tests.
    for ad, body in ((two, "Body B"), (three, "Body 2")):
        pa = cr.AdPlan(index=2, name="x", kind="image", path="", title=ad.ad_title, body=ad.ad_body,
                       description=ad.ad_link_description)
        problems: list[str] = []
        cr._plan_texts_and_vertical(pa, ad, cr.AdSetPlan(name="s", age_min=18, age_max=65, os="All",
                                                         interest_groups=[]), problems)
        assert pa.titles == ["H1", "H2", "H3"] and pa.descriptions == ["D1", "D2"], problems
        assert pa.bodies == [body]


def test_share_first_headline_is_idempotent_for_a_typed_ad_1(tmp_path):
    d = _draft(tmp_path, ads=2)
    _make_typed(d.ad_sets[0].ads[0], bodies=["Body A"], headlines=["H1", "H2"])
    share_first_headline(d)
    share_first_headline(d)
    two = d.ad_sets[0].ads[1]
    assert two.set_titles == ["H1", "H2"] and two.set_descriptions == []


def test_typed_ad_1_without_headlines_gives_ads_2_plus_none(tmp_path):
    d = _draft(tmp_path, ads=2)
    _make_typed(d.ad_sets[0].ads[0], bodies=["Body A"])
    _make_typed(d.ad_sets[0].ads[1], bodies=["Body B"], headlines=["Own"])
    share_first_headline(d)
    two = d.ad_sets[0].ads[1]
    assert two.set_titles == [] and two.set_descriptions == []
    assert (two.ad_title, two.ad_link_description) == ("", "")
    _, p_two = _plan_ads(d)
    assert p_two.titles == [] and p_two.title == ""


def test_library_ad_1_still_shares_only_its_first_headline(tmp_path):
    d = _draft(tmp_path, ads=2)
    d.ad_sets[0].ads[0].text_variants = [{"name": "T2", "body": "Body 0 b", "headline": "Second head",
                                          "description": "Second desc"}]
    share_first_headline(d)
    two = d.ad_sets[0].ads[1]
    assert two.set_titles == ["Head 0"] and two.set_descriptions == ["Desc"]


def test_typed_ad_2_under_library_ad_1_takes_ad_1_headline(tmp_path):
    d = _draft(tmp_path, ads=2)
    _make_typed(d.ad_sets[0].ads[1], bodies=["Typed body"], headlines=["Own 1", "Own 2"])
    one, two = _plan_ads(d)
    assert two.titles == ["Head 0"] and two.descriptions == ["Desc"] and two.bodies == ["Typed body"]
    assert (two.title, two.body, two.description) == ("Head 0", "Typed body", "Desc")
    assert not two.multi_text


def test_typed_text_name_parity_with_the_page():
    """`cbPreflight.typedName` on the page gives the same Text name as `draft.typed_text_name`."""
    from tests.test_acl1819_preflight import _harness

    cases = [
        ["", ["Buscas una segunda oportunidad hoy mismo"], ["H"]],
        ["", ["  Buscas   una\nsegunda  "], []],
        ["", ["Supercalifragilisticexpialidocious-and-more"], []],
        ["", [], ["Only a headline here"]],
        ["", ["", "  "], ["Headline wins when bodies are blank"]],
        ["  My own name  ", ["Body"], ["H"]],
        ["", [], []],
        ["", ["Exactly thirty characters long"], []],
        ["", ["¿Buscas una segunda opinión? 🔥🔥 Habla hoy con un especialista"], []],
        ["", ["🔥" * 40], []],
        ["", ["Tab\tand nbsp spaces between the many words"], []],
    ]
    got = _harness("--typed-names", cases)["names"]
    assert got == [typed_text_name(*c) for c in cases]


def _audit(first: dict, second: dict, dest: str = "website") -> dict:
    base = {"file": "a.png", "cta": "LEARN_MORE", "form_id": "1" if dest == "instant_form" else ""}
    return {"destination": dest, "objective": "leads", "link": "https://example.invalid/l?utm_source=x",
            "country": "US", "budget": 20, "age_min": 25, "age_max": 55,
            "ads": [dict(base, name="A1", **first), dict(base, name="A2", file="b.png", **second)]}


TYPED_AD_1 = {"typed": True, "bodies": ["Body A"], "headlines": ["H1", "H2", "H3"], "descriptions": ["D1", "D2"],
              "body": "Body A", "headline": "H1"}
LIBRARY_AD_1 = {"bodies": ["Body A"], "headlines": ["Lib head"], "descriptions": ["Lib desc"], "body": "Body A",
                "headline": "Lib head"}
AD_2 = {"typed": True, "bodies": ["Body B"], "headlines": ["Own"], "descriptions": [], "body": "Body B",
        "headline": "Own"}


def test_shared_headline_takes_every_headline_of_a_typed_ad_1_and_one_of_a_library_ad_1():
    from src.fb_api import preflight_rules as pf

    typed = pf.shared_headline_ad(AD_2, TYPED_AD_1)
    assert (typed["headline"], typed["headlines"], typed["descriptions"]) == ("H1", ["H1", "H2", "H3"], ["D1", "D2"])
    lib = pf.shared_headline_ad(AD_2, LIBRARY_AD_1)
    assert (lib["headline"], lib["headlines"], lib["descriptions"]) == ("Lib head", ["Lib head"], ["Lib desc"])
    assert typed["bodies"] == ["Body B"] and lib["bodies"] == ["Body B"]


@pytest.mark.parametrize("dest", ["website", "instant_form"])
def test_shared_headline_parity_typed_and_library(dest):
    from src.fb_api import preflight_rules as pf
    from tests.test_acl1819_preflight import _harness

    cases = {"typed": _audit(TYPED_AD_1, AD_2, dest), "library": _audit(LIBRARY_AD_1, AD_2, dest),
             "typed_no_heads": _audit(dict(TYPED_AD_1, headlines=[], headline="", descriptions=[]), AD_2, dest)}
    page = _harness("--evaluate", cases)
    for name, inp in cases.items():
        assert page[name] == pf.evaluate_client(inp), name


# ───────────────────────── review follow-ups ─────────────────────────

def test_every_typed_line_reaches_the_slot_even_past_ten():
    from src.web import app as web

    extra = {f"camp_0_ad_0_tbody{n}": f"B{n}" for n in range(1, 12)}
    _, _, (slot,) = web._parse_build_upload_form(_fields(camp_0_ad_0_text_mode="typed", **extra))
    assert slot["typed_texts"]["bodies"] == [f"B{n}" for n in range(1, 12)]


def test_typed_ad_2_under_a_library_ad_1_keeps_its_own_prefix():
    from src.web import app as web

    _, _, slots = web._parse_build_upload_form(_fields(
        camp_0_ad_count="2", camp_0_ad_1_creative_file="2614_7_clip.mp4", camp_0_ad_1_text_mode="typed",
        camp_0_ad_1_tbody1="Own body", camp_0_ad_1_thead1="Own head"))
    first, second = slots
    assert "typed_texts" not in first and first["copy"] == "T1"
    assert second["typed_texts"]["bodies"] == ["Own body"] and second["typed_texts"]["headlines"] == ["Own head"]


def test_slot_to_draft_drops_none_lines():
    from src.fb_ads_rpa.build_draft import _typed_texts_of

    got = _typed_texts_of({"typed_texts": {"name": None, "bodies": [None, " A "], "headlines": None}})
    assert got == {"name": "", "bodies": ["A"], "headlines": [], "descriptions": []}


def test_upload_fb_refuses_typed_texts_by_name(monkeypatch):
    from tests.test_web_build_upload import _upload

    resp = _upload(monkeypatch, [("camp_0_ad_count", "1"), ("camp_0_ad_0_creative_file", "2613_7_clip.mp4"),
                                 ("camp_0_ad_0_text_mode", "typed"), ("camp_0_ad_0_tbody1", "Own body")])
    assert b"Typed texts cannot be exported to Upload FB" in resp.body

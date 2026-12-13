"""ACL-3048: a language Meta cannot match, a targeting label the library cannot resolve and a
missing saved text 2-5 no longer stop the plan: the item is dropped with a note (ACL-2925 pattern).

Graph is an in-memory fake; no live account.
"""
from __future__ import annotations

import copy
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.fb_api import creator as cr  # noqa: E402
from src.fb_api import facts_cache  # noqa: E402
from src.fb_api import graph as g  # noqa: E402
from src.fb_api import preflight_rules as pf  # noqa: E402
from src.fb_api import targeting_resolver as tr  # noqa: E402
from src.fb_ads_rpa import enrich_draft as en  # noqa: E402
from src.fb_ads_rpa.draft import AdDraft, AdSetDraft, CampaignDraft  # noqa: E402
from tests.test_acl1761_api_create import ACT, _draft  # noqa: E402
from tests.test_acl1767_audience_fields import AudienceMeta, _adset, _creator  # noqa: E402
from tests.test_acl1819_preflight import AuditMeta, _audit  # noqa: E402


def _by(out) -> dict:
    return {v["rule"]: v for v in out.audit}


def _lang_notes(out) -> list[str]:
    return [w for w in out.warnings if "language" in w]


class CountingMeta(AudienceMeta):
    """AudienceMeta that counts the adlocale searches."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.locale_searches: list[str] = []

    def _get(self, path, params):
        if params.get("type") == "adlocale":
            self.locale_searches.append(str(params.get("q")))
        return super()._get(path, params)


class LooseNameMeta(AudienceMeta):
    """Meta answers 'Spanish (All)' for any query: the draft's spelling differs only in case and spaces."""

    def _get(self, path, params):
        if params.get("type") == "adlocale":
            return {"data": [{"key": 23, "name": "Spanish (All)"}, {"key": 999, "name": "Spanish (US)"}]}
        return super()._get(path, params)


class LocaleErrorMeta(AuditMeta):
    def _get(self, path, params):
        if path == "/search" and params.get("type") == "adlocale":
            return {"error": {"code": 100, "type": "OAuthException", "message": "(#100) Invalid parameter"}}
        return super()._get(path, params)


def _two_sets(d, language: str):
    d.language = language
    second = copy.deepcopy(d.ad_sets[0])
    second.name = "MX Leads 2"
    d.ad_sets.append(second)
    return d


# ───────────────────────── Task 1: language ─────────────────────────

def test_unknown_language_is_a_warning_and_publish_goes_on(tmp_path):
    out = _audit(AuditMeta(locale=False), _draft(tmp_path, ads=1))
    v = _by(out)["language_resolves"]
    assert v["status"] == "warning", v
    assert "removed language 'Spanish'" in v["detail"] and "'MX Leads 1'" in v["detail"], v["detail"]
    assert pf.blocks(out.audit) is False
    assert out.error == "", out.error
    assert any("removed language 'Spanish'" in w for w in out.warnings), out.warnings


def test_unknown_language_filled_from_country_is_dropped_too(tmp_path):
    d = _draft(tmp_path, ads=1)
    d.language = en._geo_language_for_country("SA")     # no buyer choice: filled from the country
    assert d.language == "Arabic"
    out = _audit(AuditMeta(locale=False), d)
    v = _by(out)["language_resolves"]
    assert v["status"] == "warning" and "removed language 'Arabic'" in v["detail"], v
    assert out.error == ""


def test_published_ad_set_has_no_locales_when_its_language_is_dropped(tmp_path):
    meta = AudienceMeta()
    creator, _ = _creator(meta)
    d = _draft(tmp_path, ads=1)
    d.language = "Klingon"
    out = creator.run(cr.plan_from_draft(d))
    assert out.error == "" and out.readback["ok"], (out.error, out.mismatches)
    assert "locales" not in _adset(meta)["targeting"]
    assert any("removed language 'Klingon'" in w and "'MX Leads 1'" in w for w in out.warnings), out.warnings


def test_dropped_main_language_keeps_the_extra_languages(tmp_path):
    meta = AudienceMeta()
    creator, _ = _creator(meta)
    d = _draft(tmp_path, ads=1)
    d.language = "Klingon"
    d.ad_sets[0].languages = ["Portuguese"]
    out = creator.run(cr.plan_from_draft(d))
    assert out.error == "" and out.readback["ok"], (out.error, out.mismatches)
    assert _adset(meta)["targeting"]["locales"] == [31]
    notes = _lang_notes(out)
    assert any("Klingon" in n for n in notes) and not any("Portuguese" in n for n in notes), notes


def test_normalised_language_match_is_used_with_a_note(tmp_path):
    meta = LooseNameMeta()
    creator, _ = _creator(meta)
    d = _draft(tmp_path, ads=1)
    d.language = "spanish  (all)"
    out = creator.plan_only(cr.plan_from_draft(d))
    assert out.error == "", out.error
    assert out.plan["ad_sets"][0]["targeting"]["locales"] == [23]
    assert "Ad set 'MX Leads 1': used 'Spanish (All)' for language 'spanish  (all)'" in out.warnings, out.warnings
    v = _by(out)["language_resolves"]
    assert v["status"] == "ok" and "used 'Spanish (All)'" in v["detail"], v


def test_a_similar_but_different_language_is_never_taken(tmp_path):
    meta = LooseNameMeta()
    creator, _ = _creator(meta)
    d = _draft(tmp_path, ads=1)
    d.language = "Spanis"
    out = creator.plan_only(cr.plan_from_draft(d))
    assert "locales" not in out.plan["ad_sets"][0]["targeting"]
    assert _by(out)["language_resolves"]["status"] == "warning"


def test_unknown_language_is_searched_once_and_never_cached(tmp_path):
    facts_cache.default().clear()
    meta = CountingMeta()
    creator, _ = _creator(meta)
    d = _two_sets(_draft(tmp_path, ads=1), "Klingon")
    out = creator.plan_only(cr.plan_from_draft(d))
    assert out.error == "", out.error
    assert meta.locale_searches == ["Klingon"], meta.locale_searches
    notes = _lang_notes(out)
    assert len(notes) == 2 and len(set(notes)) == 2, notes
    assert any("'MX Leads 1'" in n for n in notes) and any("'MX Leads 2'" in n for n in notes)
    assert len(_by(out)["language_resolves"]["detail"].split("; ")) == 2, "one line per ad set, no repeats"
    key = facts_cache.default().term_key("locale", tr.norm("Klingon"))
    assert facts_cache.default().get_term(key) is None, "a miss must never be remembered"
    # a later run searches again (the buyer may have fixed the spelling, or Meta may know it now)
    creator2, _ = _creator(meta)
    creator2.plan_only(cr.plan_from_draft(d))
    assert meta.locale_searches == ["Klingon", "Klingon"]


def test_language_note_does_not_leak_to_the_next_campaign(tmp_path):
    meta = CountingMeta()
    creator, _ = _creator(meta)
    bad = _draft(tmp_path, ads=1)
    bad.language = "Klingon"
    first = creator.plan_only(cr.plan_from_draft(bad))
    assert _lang_notes(first)
    good = _draft(tmp_path, ads=1)
    good.name = good.ad_sets[0].name = "MX Leads 9"
    second = creator.plan_only(cr.plan_from_draft(good))
    assert _lang_notes(second) == [], second.warnings
    v = _by(second)["language_resolves"]
    assert v["status"] == "ok" and "Klingon" not in v["detail"], v
    # the miss memo is per campaign: the same bad language is searched again next campaign
    third = creator.plan_only(cr.plan_from_draft(bad))
    assert _lang_notes(third)
    assert meta.locale_searches.count("Klingon") == 2, meta.locale_searches


def test_language_note_is_not_in_the_interests_row(tmp_path):
    out = _audit(AuditMeta(locale=False), _draft(tmp_path, ads=1))
    got = _by(out)
    assert got["interests_resolve"]["status"] == "ok"
    assert "language" not in got["interests_resolve"]["detail"], got["interests_resolve"]["detail"]


def test_bulk_edit_still_refuses_an_unknown_language(tmp_path):
    from src.fb_api import bulk_edit as be
    from src.fb_api import commands as cmd
    from tests.test_acl1800_campaign_commands import ACCOUNT, make_client
    from tests.test_acl2457_bulk_edit import C1, BulkMeta

    class NoLocaleMeta(BulkMeta):
        def request(self, method, path, params=None):
            if path == "/search":
                self.gets.append(path)
                return {"status": 200, "body": {"data": []}}
            return super().request(method, path, params)

    meta = NoLocaleMeta()

    @contextmanager
    def open_session(account, commands):
        yield SimpleNamespace(client=make_client(meta, commands=commands), act=ACT)

    store = cmd.OperationStore(tmp_path / "history.jsonl")
    real = lambda client: cr.TargetingResolver(client, facts=facts_cache.FactsCache(tmp_path / "facts.json"))  # noqa: E731
    with pytest.raises(cmd.CommandRefused, match="Klingon"):
        be.preview(store, open_session, account=ACCOUNT, actor="Dana", changes={"languages": ["Klingon"]},
                   campaigns=[C1], resolver_factory=real)
    assert "/search" in meta.gets, "the real resolver searched"
    assert meta.posts == []


def test_plan_summary_language_is_empty_when_dropped_without_extras(tmp_path):
    meta = AudienceMeta()
    creator, _ = _creator(meta)
    d = _draft(tmp_path, ads=1)
    d.language = "Klingon"
    out = creator.plan_only(cr.plan_from_draft(d))
    row = out.plan["summary"]["ad_sets"][0]
    assert row["language"] == "" and "languages_picked" not in row, row


def test_plan_summary_does_not_list_a_dropped_language(tmp_path):
    meta = AudienceMeta()
    creator, _ = _creator(meta)
    d = _draft(tmp_path, ads=1)
    d.language = "Klingon"
    d.ad_sets[0].languages = ["Portuguese"]
    out = creator.plan_only(cr.plan_from_draft(d))
    assert out.plan["summary"]["ad_sets"][0]["languages_picked"] == ["Portuguese (All)"]


def test_language_search_graph_error_is_unknown_not_dropped(tmp_path):
    out = _audit(LocaleErrorMeta(), _draft(tmp_path, ads=1))
    v = _by(out)["language_resolves"]
    assert v["status"] == "unknown", v
    assert not any("removed language" in w for w in out.warnings), out.warnings


class LocaleErrorAudienceMeta(AudienceMeta):
    def _get(self, path, params):
        if params.get("type") == "adlocale":
            return {"error": {"code": 100, "type": "OAuthException", "message": "(#100) Invalid parameter"}}
        return super()._get(path, params)


def test_language_search_graph_error_stops_the_publish_not_drops_the_language(tmp_path):
    meta = LocaleErrorAudienceMeta()
    creator, _ = _creator(meta)
    out = creator.run(cr.plan_from_draft(_draft(tmp_path, ads=1)))
    assert out.error != ""
    assert not [o for o in meta.objects.values() if o["_kind"] == "adset"], "no ad set without its language"
    assert not any("removed language" in w for w in out.warnings), out.warnings


def test_normalised_language_note_is_given_per_ad_set_and_per_campaign(tmp_path):
    meta = LooseNameMeta()
    creator, _ = _creator(meta)
    d = _two_sets(_draft(tmp_path, ads=1), "spanish  (all)")
    d.name = "Camp"
    for _ in range(2):          # the second campaign on the same resolver gets its notes back
        out = creator.plan_only(cr.plan_from_draft(d))
        for name in ("MX Leads 1", "MX Leads 2"):
            line = f"Ad set '{name}': used 'Spanish (All)' for language 'spanish  (all)'"
            assert line in out.warnings, out.warnings
            assert line in _by(out)["language_resolves"]["detail"]


def test_normalised_language_note_survives_a_warm_cache_hit(tmp_path):
    facts_cache.default().clear()

    class CountingLoose(LooseNameMeta):
        searches = 0

        def _get(self, path, params):
            if params.get("type") == "adlocale":
                type(self).searches += 1
            return super()._get(path, params)

    meta = CountingLoose()
    d = _draft(tmp_path, ads=1)
    d.language = "spanish  (all)"
    _creator(meta)[0].plan_only(cr.plan_from_draft(d))
    out = _creator(meta)[0].plan_only(cr.plan_from_draft(d))
    assert CountingLoose.searches == 1, "the second run used the warm cache"
    assert "Ad set 'MX Leads 1': used 'Spanish (All)' for language 'spanish  (all)'" in out.warnings
    assert "used 'Spanish (All)'" in _by(out)["language_resolves"]["detail"]


def test_ad_set_own_language_is_checked_and_named_per_set(tmp_path):
    meta = AudienceMeta()
    creator, _ = _creator(meta)
    d = _two_sets(_draft(tmp_path, ads=1), "Spanish")
    d.name = "Camp"
    d.ad_sets[0].language = "Klingon"
    out = creator.plan_only(cr.plan_from_draft(d))
    v = _by(out)["language_resolves"]
    assert v["status"] == "warning" and "Ad set 'MX Leads 1': removed language 'Klingon'" in v["detail"], v
    assert "MX Leads 2" not in v["detail"] and "'Camp'" not in v["detail"]
    sets = out.plan["ad_sets"]
    assert "locales" not in sets[0]["targeting"] and sets[1]["targeting"]["locales"] == [23]


def test_unused_campaign_language_is_not_checked(tmp_path):
    meta = AudienceMeta()
    creator, _ = _creator(meta)
    d = _two_sets(_draft(tmp_path, ads=1), "Klingon")
    for s in d.ad_sets:
        s.language = "Spanish"
    out = creator.plan_only(cr.plan_from_draft(d))
    assert _by(out)["language_resolves"]["status"] == "ok" and _lang_notes(out) == [], out.warnings
    assert all(s["targeting"]["locales"] == [23] for s in out.plan["ad_sets"])


def test_language_rule_is_a_warning_in_the_table():
    rule = pf.RULE_BY_ID["language_resolves"]
    assert rule["severity"] == "warning" and rule["side"] == "server"
    assert "runs without it" in rule["hint"]
    assert pf.JSON_PATH.read_text(encoding="utf-8") == pf.export_json()


# ───────────────────────── Task 2: targeting library label ─────────────────────────

LIBRARY = {"Text6": {"headline": "Head", "body": "Body one", "description": ""},
           "Text7": {"headline": "Other", "body": "Body two", "description": ""},
           "Text8": {"headline": "Third", "body": "Body three", "description": ""}}


@pytest.fixture
def enrich(monkeypatch, tmp_path):
    from src.analysis_agent import targeting_registry as reg

    monkeypatch.setattr(en, "load_ad_account_map", lambda p: {})
    monkeypatch.setattr(en, "resolve_account_entry",
                        lambda *a: SimpleNamespace(ad_account_id="act_test", page_id="page", profile_id="profile"))

    def lookup(name):
        from src.analysis_agent.ad_text_registry import AdTextError, AdTextMissing

        if name == "Amb":
            raise AdTextError("The ad text “Amb” is missing or its title is ambiguous.")
        if name not in LIBRARY:
            raise AdTextMissing(f"{name!r} is not in the ad text library")
        return LIBRARY[name]

    monkeypatch.setattr(en, "lookup_ad_copy_by_title", lookup)
    state = {"exc": None, "resolved": "Day trading", "synced": True}

    def pull_state(kind, pull, info):
        if state["synced"]:
            return {"connected": True, "ok": True}
        return {"connected": True, "ok": False, "error": "offline", "synced_at": "yesterday"}

    monkeypatch.setattr(en, "_pull_unless_just_pulled", pull_state)

    def resolve(name):
        if state["exc"] is not None:
            raise state["exc"]
        return state["resolved"]

    monkeypatch.setattr(reg, "resolve_interests", resolve)

    def run(*ads, label=""):
        draft = CampaignDraft("SA_x", "SA", "Acc",
                              ad_sets=[AdSetDraft("SA set", targeting_label=label, ads=list(ads))])
        en.enrich_campaign_drafts([draft], account_label="Acc",
                                  upload_fb_path=str(tmp_path / "none.xlsx"),
                                  ad_account_map_path=str(tmp_path / "map.csv"),
                                  creatives_root=str(tmp_path), preview_mode=True)
        return draft

    run.state = state
    return run


REMOVED = "The target “Old target” was removed from the library. Restore it in Targeting or choose another target."


def _label_error(enrich):
    from src.analysis_agent.targeting_registry import TargetingLabelUnavailable
    enrich.state["exc"] = TargetingLabelUnavailable(REMOVED)


def test_unresolved_label_is_a_warning_not_an_error(enrich):
    _label_error(enrich)
    d = enrich(AdDraft(copy_name="Text6", creative_filename="1_a.png"), label="Old target")
    assert d.errors == [], d.errors
    assert d.ad_sets[0].targeting_label == ""
    hit = [w for w in d.warnings if "Old target" in w]
    assert hit == [f"Ad set 'SA set': targeting 'Old target' could not be used ({REMOVED}); "
                   "the ad set runs without detailed targeting"], d.warnings


def test_unresolved_label_still_maps_the_ads_of_that_ad_set(enrich):
    _label_error(enrich)
    d = enrich(AdDraft(copy_name="Text6", copy2_name="Text7", creative_filename="1_a.png"), label="Old target")
    ad = d.ad_sets[0].ads[0]
    assert ad.ad_body == "Body one" and ad.ad_title == "Head"
    assert ad.ad_body2 == "Body two"
    assert ad.creative_path.endswith("1_a.png"), ad.creative_path


def test_unresolved_label_plan_has_no_interests(enrich, tmp_path):
    _label_error(enrich)
    d = enrich(AdDraft(copy_name="Text6", creative_filename="1_a.png"), label="Old target")
    api = _draft(tmp_path, ads=1)
    api.ad_sets[0].targeting_label = d.ad_sets[0].targeting_label
    plan = cr.plan_from_draft(api)
    assert plan.ad_sets[0].interest_groups == []


def test_library_pull_failure_is_still_an_error(enrich):
    enrich.state["exc"] = OSError("network unreachable")
    d = enrich(AdDraft(copy_name="Text6", creative_filename="1_a.png"), label="Old target")
    assert any(e.startswith("Targeting library could not resolve 'Old target'") for e in d.errors), d.errors
    ad = d.ad_sets[0].ads[0]
    assert ad.ad_body == "Body one", "the set's ads are still mapped"


def test_unreadable_targeting_registry_is_still_an_error(enrich):
    from src.analysis_agent.targeting_registry import TargetingError
    enrich.state["exc"] = TargetingError("Could not read the targeting registry. The file was left unchanged.")
    d = enrich(AdDraft(copy_name="Text6", creative_filename="1_a.png"), label="Old target")
    assert any(e.startswith("Targeting library could not resolve 'Old target'") for e in d.errors), d.errors
    assert not any("runs without detailed targeting" in w for w in d.warnings), d.warnings


def test_real_corrupt_registry_raises_the_base_error_not_the_drop(monkeypatch, tmp_path):
    from src.analysis_agent import targeting_registry as reg
    monkeypatch.setattr(reg, "pull", lambda *a, **k: None)
    monkeypatch.setattr(reg, "_load_raw", lambda: (_ for _ in ()).throw(reg.TargetingError("Could not read")))
    with pytest.raises(reg.TargetingError) as got:
        reg.resolve_interests("Any target")
    assert not isinstance(got.value, reg.TargetingLabelUnavailable)


def test_label_missing_after_a_failed_team_sync_stays_an_error(enrich):
    _label_error(enrich)
    enrich.state["synced"] = False
    d = enrich(AdDraft(copy_name="Text6", creative_filename="1_a.png"), label="Old target")
    assert any(e.startswith("Targeting library could not resolve 'Old target'") for e in d.errors), d.errors
    assert d.ad_sets[0].ads[0].ad_body == "Body one"


# ───────────────────────── Task 3: saved texts 2-5 ─────────────────────────

def test_missing_text_2_is_skipped_with_a_warning(enrich):
    d = enrich(AdDraft(copy_name="Text6", copy2_name="Gone", creative_filename="1_a.png"))
    ad = d.ad_sets[0].ads[0]
    assert d.errors == [], d.errors
    assert ad.ad_body2 == "" and ad.text_variants == []
    assert any(w.startswith("Ad '") and "primary text 2 'Gone' is not in the text library" in w
               and w.endswith("it is skipped") for w in d.warnings), d.warnings


def test_missing_text_2_is_warned_once(enrich):
    d = enrich(AdDraft(copy_name="Text6", copy2_name="Gone", creative_filename="1_a.png"))
    assert len([w for w in d.warnings if "'Gone'" in w]) == 1, d.warnings


def test_missing_text_4_is_skipped_and_text_5_still_used(enrich):
    d = enrich(AdDraft(copy_name="Text6", more_copy_names=["Text7", "Gone", "Text8"],
                       creative_filename="1_a.png"))
    ad = d.ad_sets[0].ads[0]
    assert d.errors == [], d.errors
    assert [v["name"] for v in ad.text_variants] == ["Text7", "Text8"]
    assert any("primary text 4 'Gone' is not in the text library" in w for w in d.warnings), d.warnings


def test_ambiguous_text_2_or_5_is_still_an_error(enrich):
    d = enrich(AdDraft(copy_name="Text6", copy2_name="Amb", creative_filename="1_a.png"),
               AdDraft(copy_name="Text6", more_copy_names=["Text7", "", "Amb"], creative_filename="2_a.png"))
    assert any(e.startswith("Primary text 2 'Amb'") for e in d.errors), d.errors
    assert any(e.startswith("Primary text 5 'Amb'") for e in d.errors), d.errors


def test_missing_text_after_a_failed_team_sync_stays_an_error(enrich):
    enrich.state["synced"] = False
    d = enrich(AdDraft(copy_name="Text6", copy2_name="Gone", more_copy_names=["Gone4"], creative_filename="1_a.png"))
    assert any(e.startswith("Primary text 2 'Gone'") for e in d.errors), d.errors


def test_missing_text_1_is_still_an_error(enrich):
    d = enrich(AdDraft(copy_name="Gone", creative_filename="1_a.png"))
    assert any(e.startswith("Ad text 'Gone'") for e in d.errors), d.errors


def test_lookup_tells_missing_from_ambiguous(monkeypatch):
    from src.analysis_agent import ad_text_registry as ar
    from src.web import ad_copy
    entry = {"headline": "H", "body": "B", "description": ""}
    monkeypatch.setattr(ad_copy, "load_ad_copy", lambda: {"Same": entry, "same ": entry, "One": entry})
    with pytest.raises(ar.AdTextMissing):
        ad_copy.lookup_ad_copy_by_title("Gone")
    with pytest.raises(ar.AdTextError) as got:
        ad_copy.lookup_ad_copy_by_title("Same")
    assert not isinstance(got.value, ar.AdTextMissing), "an ambiguous title is never a skip"
    assert ad_copy.lookup_ad_copy_by_title("One")["body"] == "B"

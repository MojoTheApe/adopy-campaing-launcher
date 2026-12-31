"""ACL-3135: 368/1404155 (the Facebook Page is restricted from advertising) is a definite refusal of that Page,
not a temporary account block. Fake Meta only."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.fb_api import creator as cr, error_catalog as ec, graph as g, plain_errors as pe  # noqa: E402
from src.web import publish_review  # noqa: E402
from tests.test_acl1761_api_create import ACT, ScriptedTransport, _draft, _publisher, _run  # noqa: E402
from tests.test_acl2105_profile_pages import ProfileMeta, _advertise  # noqa: E402
from tests.test_acl1776_create_forms import _saved, _seeded, _tpl_draft  # noqa: E402
from tests.test_acl2814_definite_refusal import PixelGoneMeta  # noqa: E402

META_TEXT = "You can't create ads for this Page because it's restricted from advertising."


def _restricted():
    return {"status": 400, "body": {"error": {"message": META_TEXT, "type": "OAuthException", "code": 368,
                                              "error_subcode": 1404155}}}


def test_the_write_is_a_refusal_not_a_policy_stop():
    c = g.GraphClient(ScriptedTransport([_restricted()]), allow_writes=True, sleep=lambda s: None,
                      min_interval_s=0.0)
    with pytest.raises(g.GraphError):
        c.post(f"/{ACT}/ads", {"name": "x"})
    assert not c.unreconciled
    assert g.classify(368, 1404155) == "other"
    assert g.classify(368) == "policy" and g.classify(368, 1) == "policy"


def test_the_stop_names_the_page_the_fix_and_what_was_left(tmp_path):
    meta = PixelGoneMeta(_restricted())
    out, _client = _run(meta, _draft(tmp_path, ads=2))
    assert meta.ad_posts == 1 and out.stop_kind == "graph_error"
    text = out.failure.text()
    assert "restricted from advertising" in text and "https://fb.me/PageAdRestricted" in text
    assert "Page " in out.failure.short and "(" in out.failure.short
    assert "Left in Meta" in text and "1 ad set" in text
    for line in (text, out.error, out.problems[0]["title"] + out.problems[0]["action"]):
        assert "temporarily" not in line and "then Publish again" not in line
    assert "restricted from advertising" in out.error


def test_other_368_subcodes_keep_todays_text():
    exc = g.PolicyBlocked("Graph API refused (368): x", code=368, subcode=1)
    assert pe.classify(exc, kind=exc.kind).key == "policy_block"
    assert ec.explain(368, 1404999).message_en == ec.explain(368).message_en


def test_automatic_skips_a_page_refused_earlier_in_the_job():
    facts = cr.AccountFacts(act=ACT, currency="USD", pages=["111", "222"], pixels=[])
    plan = lambda: SimpleNamespace(page_id="", page_source="", ad_sets=[])  # noqa: E731
    facts.restricted_pages.add("111")
    second = plan()
    cr.resolve_page(second, facts)
    assert second.page_id == "222"
    facts.restricted_pages.add("222")          # nothing else left: Meta answers, ACL does not block
    third = plan()
    cr.resolve_page(third, facts)
    assert third.page_id == "111"


def test_the_refused_page_is_remembered_for_the_job(tmp_path):
    seen = {}
    original = cr.CampaignCreator.__init__

    def spy(self, client, facts, *a, **kw):
        seen["facts"] = facts
        original(self, client, facts, *a, **kw)

    cr.CampaignCreator.__init__ = spy
    try:
        _run(PixelGoneMeta(_restricted()), _draft(tmp_path, ads=1))
    finally:
        cr.CampaignCreator.__init__ = original
    assert seen["facts"].restricted_pages


def test_leaving_the_refused_page_is_not_a_changed_review():
    review = {"campaigns": {"c": {"page_id": "111", "pixel_id": ""}}}
    assert publish_review.ids_mismatch(review, "c", page_id="222", pixel_id="")
    assert not publish_review.ids_mismatch(review, "c", page_id="222", pixel_id="", restricted={"111"})


@pytest.fixture
def _forms_library(tmp_path, monkeypatch):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path / "acl"))


def _pinning(meta):
    """The session pins one Page, as `token_capture.pin_page` does."""
    pinned = []

    def pin_page(page, *, timeout=30.0):
        if pinned and pinned[0] != page:
            raise ValueError("a different Page is already pinned for this session")
        pinned[:] = [page]
        return {"kind": "ads_manager", "has_token": True, "pinned": True}

    meta.pin_page = pin_page
    return pinned


def test_an_instant_form_campaign_keeps_its_page_and_meta_answers(tmp_path, _forms_library):
    meta = _seeded()
    original = meta.write

    def write(path, params, files=None, filename="", **kw):
        return _restricted() if path.endswith("/ads") else original(path, params, files=files, filename=filename, **kw)

    meta.write = write
    pinned = _pinning(meta)
    pub = _publisher(meta)
    pub._facts.pages = ["111", "222"]
    tid = _saved()["id"]
    results = []
    for name in ("Forms one", "Forms two"):
        draft = _tpl_draft(tmp_path, [tid], name=name)
        draft.page_id = ""
        results.append(pub.publish_draft(draft))
    assert pinned == ["111"]
    for result in results:
        assert "restricted from advertising" in result["error"], result["error"]
        assert "cannot be used in this run" not in result["error"]


def test_the_note_names_the_skipped_page_and_the_used_one():
    facts = cr.AccountFacts(act=ACT, currency="USD", pages=["111", "222"], pixels=[],
                            page_names={"111": "Alpha", "222": "Beta"})
    facts.restricted_pages.add("111")
    plan = SimpleNamespace(page_id="", page_source="", ad_sets=[])
    note = cr.resolve_page(plan, facts)[0]
    assert '"Alpha" (111)' in note and "restricted from advertising" in note and '"Beta" (222)' in note
    assert "first available" not in note


def test_a_profile_page_refused_at_the_check_is_remembered(tmp_path):
    class Meta(ProfileMeta):
        def validate_page(self, act, page_id, link):
            got = super().validate_page(act, page_id, link)
            return _restricted() if page_id == "777" else got

    meta = Meta(pages=(), profile=[_advertise("777", name="Alpha"), _advertise("888", name="Beta")])
    client = g.GraphClient(meta, allow_writes=True, sleep=lambda s: None, min_interval_s=0.0, max_calls=200)
    creator = cr.CampaignCreator(client, cr.preflight_account(client, ACT), cr.TargetingResolver(client),
                                 sleep=lambda s: None)
    outs = []
    for name in ("Profile one", "Profile two"):
        draft = _draft(tmp_path, ads=1)
        draft.name, draft.page_id = name, ""
        outs.append(creator.run(cr.plan_from_draft(draft)))
    first, second = outs
    assert not first.campaign_id and client.stopped is None
    assert first.failure.key == "page_restricted"
    for text in (first.error, first.failure.text()):
        assert '"Alpha" (777)' in text and "https://fb.me/PageAdRestricted" in text
        assert "to the ad account" not in text
    assert meta.validations[-1][1] == "888" and second.campaign_id and not second.error, second.error
    assert any('"Alpha" (777) skipped' in w and '"Beta" (888) is used' in w for w in second.warnings)

    chosen = _draft(tmp_path, ads=1)             # a Page chosen by hand is never switched
    chosen.name, chosen.page_id = "By hand", "777"
    out = creator.run(cr.plan_from_draft(chosen))
    assert not out.campaign_id and out.failure.key == "page_restricted"
    assert [v[1] for v in meta.validations].count("777") == 2

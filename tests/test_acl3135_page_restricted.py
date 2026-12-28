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
from tests.test_acl1761_api_create import ACT, ScriptedTransport, _draft, _run  # noqa: E402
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

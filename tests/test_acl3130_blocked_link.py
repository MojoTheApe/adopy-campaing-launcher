"""ACL-3130: Meta 1885260 "blocked content" names the link and its domain, and a blocked host stops the pile-up.

The Publish result line keeps Meta's own words for the ad (ACL-3121 D4) and adds the link without its query and
the domain; the next step is the Sharing Debugger hint from the catalog. The later campaigns of the same job that
use the same link host are not started (no write at all). The stop message names the published leftover, has no
double period and, for a leftover without ads, says ACL never deletes. Graph is the fake Meta of ACL-1761; no
network, no DNS, config in a temp folder.
"""
from __future__ import annotations

import json
import socket
import sys
from pathlib import Path
from dataclasses import replace
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.fb_api import creator as cr  # noqa: E402
from src.fb_api import error_catalog as cat  # noqa: E402
from src.fb_api import graph as g  # noqa: E402
from src.fb_api import plain_errors as pe  # noqa: E402
from src.fb_api import write_policy as wp  # noqa: E402
from src.web import publish_api  # noqa: E402
from tests.test_acl1761_api_create import ACT, FakeMeta, _draft, _publisher, _run  # noqa: E402
from tests.test_acl1775_instant_forms import FORM, FormMeta  # noqa: E402
from tests.test_acl2814_definite_refusal import _client  # noqa: E402


@pytest.fixture(autouse=True)
def _offline(tmp_path, monkeypatch):
    """No network and no DNS; config in a temp folder (never %LOCALAPPDATA%\\ACL)."""
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path / "acl-config"))

    def _blocked(*_a, **_k):
        raise AssertionError("network is blocked in ACL-3130 tests")

    monkeypatch.setattr(socket, "getaddrinfo", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(socket.socket, "connect", _blocked)


HOST = "trk.example.com"
LINK = f"https://{HOST}/abc?sub_id={{{{ad.id}}}}&cid=12345678901"
TITLE = "Ad operation failed"
MSG = "This ad contains or refers to content that has been blocked by our security systems."


def _blocked_reply(*, transient=False, sub=1885260, msg=MSG, title=TITLE):
    """The live answer of F1: HTTP 400, code 500, subcode 1885260, `is_transient=False`."""
    return {"status": 400, "body": {"error": {
        "message": "Message contains banned content", "type": "OAuthException", "code": 500,
        "error_subcode": sub, "is_transient": transient, "error_user_title": title, "error_user_msg": msg,
        "fbtrace_id": "AbCdEfGh"}}}


def _refusal(reply=None, what="ad 1: creative"):
    c = _client(reply or _blocked_reply())
    with pytest.raises((g.GraphError, g.GraphStop)) as caught:
        c.post(f"/{ACT}/adcreatives", {"name": "x"})
    caught.value.stage = pe.stage_of(what)
    return caught.value


# ───────────────────────── Task 1: the line names the link and the domain ─────────────────────────

def test_t1_blocked_content_line_names_the_link_and_domain_with_the_sharing_debugger_hint():
    f = pe.classify(_refusal(), kind="graph_error", ctx={"link": LINK})
    assert f.key == "meta_ad_refusal"
    assert f.short.startswith(f"Ad 1: Meta: {TITLE} — This ad contains"), f.short
    assert f"link https://{HOST}/abc (domain {HOST}" in f.short, f.short
    assert "tracker link" in f.short
    assert "Sharing Debugger" in f.next_step and "developers.facebook.com/tools/debug" in f.next_step
    assert f.details["blocked_host"] == HOST
    assert f.details.get("raw"), "the raw Meta text stays in the details"


def test_t2_the_link_shown_has_no_query_no_macros_and_no_long_numbers():
    link = f"https://{HOST}/12345678901/x?sub_id={{{{ad.id}}}}#frag"
    f = pe.classify(_refusal(), kind="graph_error", ctx={"link": link})
    for bad in ("?", "sub_id", "{{", "#frag", "12345678901"):
        assert bad not in f.line(), (bad, f.line())
    assert f"domain {HOST}" in f.short


def test_t3_transient_or_other_refusals_get_no_link_and_no_host():
    transient = pe.classify(_refusal(_blocked_reply(transient=True)), kind="graph_error", ctx={"link": LINK})
    assert transient.key == "catalog"
    assert transient.short == cat.explain(500, 1885260, "").message_en
    assert "(domain " not in transient.line() and "blocked_host" not in transient.details
    other = pe.classify(_refusal(_blocked_reply(sub=1885999, msg="The ad needs a headline.", title="Headline")),
                        kind="graph_error", ctx={"link": LINK})
    assert other.key == "meta_ad_refusal" and "(domain " not in other.line() and "blocked_host" not in other.details
    # P2: the text rule is only at the ad write: the same words at the ad set stage get no link.
    adset = pe.classify(_refusal(what="ad set 'S'"), kind="graph_error", ctx={"link": LINK})
    assert "(domain " not in adset.line() and "blocked_host" not in adset.details


def test_the_text_rule_covers_a_sibling_subcode_with_metas_words():
    f = pe.classify(_refusal(_blocked_reply(sub=1885999)), kind="graph_error", ctx={"link": LINK})
    assert f.key == "meta_ad_refusal" and f.details["blocked_host"] == HOST
    assert f"(domain {HOST}" in f.short


def test_without_a_link_the_line_has_no_suffix_and_no_host():
    for ctx in (None, {"link": ""}, {"link": "not a url"}):
        f = pe.classify(_refusal(), kind="graph_error", ctx=ctx)
        assert f.key == "meta_ad_refusal" and "(domain " not in f.short and "blocked_host" not in f.details


def test_catalog_entry_is_an_observed_blocked_content_entry():
    x = cat.explain(500, 1885260, "")
    assert x.known and "blocked" in x.message_en.lower() and "Sharing Debugger" in x.action_en
    entry = cat.CATALOG[(1885260, None)]
    assert entry.documented is False and entry.source_url.startswith("tests/") and entry.retryable is False


# ───────────────────────── end to end through the creator ─────────────────────────

class BlockedMeta(FormMeta):
    """Meta refuses every creative whose link uses a blocked host, with the live 1885260 answer (Page forms readable)."""

    def __init__(self, hosts=(HOST,), reply=None):
        super().__init__()
        self.hosts = tuple(hosts)
        self.reply = reply or _blocked_reply()
        self.refused = 0

    def write(self, path, params, files=None, filename="", **kw):
        if path.endswith("/adcreatives") and any(h in json.dumps(params) for h in self.hosts):
            wp.check(ACT, "POST", path, params, files)  # the policy accepts it; Meta is the one refusing
            self.posts.append((path, dict(params)))
            self.refused += 1
            return self.reply
        return super().write(path, params, files=files, filename=filename, **kw)


def _d(tmp_path, name, link=f"https://{HOST}/abc"):
    d = _draft(tmp_path, ads=1)
    d.name = d.ad_sets[0].name = name
    d.link = link
    return d


def test_e2e_publish_result_names_link_domain_and_the_empty_leftover(tmp_path):
    meta = BlockedMeta()
    out, _client_ = _run(meta, _d(tmp_path, "MX Leads 1"))
    assert out.stop_kind == "graph_error" and out.failure.key == "meta_ad_refusal"
    res = publish_api.result_dict(out)
    assert f"(domain {HOST}" in res["error"] and "Sharing Debugger" in res["error"]
    assert '"MX Leads 1"' in res["error"]
    assert "It has no ads: delete it in Ads Manager if you will not publish again (ACL never deletes)." \
        in res["error"]
    assert ".." not in res["error"]
    assert res["failure"]["details"]["left_campaign_id"] == out.campaign_id
    # T9 (N/A by D1): a definite refusal sends no DELETE and no status edit, only the creates.
    edges = [p.rsplit("/", 1)[1] for p, _ in meta.posts]
    assert set(edges) <= {"campaigns", "adsets", "adimages", "adcreatives"}, edges
    assert meta.refused == 1, "a definite refusal is never re-sent"
    assert not any("status" in prm and prm.get("status") not in ("PAUSED", "ACTIVE") for _p, prm in meta.posts)


# ───────────────────────── Task 2: later campaigns with the blocked host are not started ─────────────────────────

def test_t4_later_campaigns_with_the_blocked_host_are_not_started(tmp_path):
    meta = BlockedMeta()
    pub = _publisher(meta)
    first = pub.publish_draft(_d(tmp_path, "MX Leads 1"))
    assert first["failure"]["key"] == "meta_ad_refusal"
    assert not pub.blocked, "a definite refusal does not block the job by itself"
    assert pub.blocked_link_hosts == {HOST: "MX Leads 1"}
    n = len(meta.posts)
    for name in ("MX Leads 2", "MX Leads 3"):
        res = pub.publish_draft(_d(tmp_path, name, link=f"https://{HOST}/other-landing"))
        assert res["not_started"] is True and res["campaign_id"] is None
        assert res["error"] == (f"Not started: Meta refused 'MX Leads 1' as blocked content, most likely its link "
                                f"domain {HOST}. Check it in the Sharing Debugger, change the link, then Publish again.")
    assert len(meta.posts) == n, "the skipped campaigns write nothing"
    assert meta.refused == 1


def test_t5_a_campaign_with_another_host_publishes(tmp_path):
    meta = BlockedMeta()
    pub = _publisher(meta)
    pub.publish_draft(_d(tmp_path, "MX Leads 1"))
    other = pub.publish_draft(_d(tmp_path, "MX Leads 2", link="https://other.example.com/abc"))
    assert other["not_started"] is False and other["success"] is True, other["error"]


def test_host_match_ignores_case_and_port_free_differences(tmp_path):
    meta = BlockedMeta()
    pub = _publisher(meta)
    pub.publish_draft(_d(tmp_path, "MX Leads 1"))
    res = pub.publish_draft(_d(tmp_path, "MX Leads 2", link=f"https://TRK.Example.com/x"))
    assert res["not_started"] is True


def test_t6_a_transient_answer_records_no_host_and_a_new_publisher_starts_empty(tmp_path):
    meta = BlockedMeta(reply=_blocked_reply(transient=True))
    pub = _publisher(meta)
    first = pub.publish_draft(_d(tmp_path, "MX Leads 1"))
    assert first["failure"]["key"] == "catalog"
    assert pub.blocked_link_hosts == {}
    second = pub.publish_draft(_d(tmp_path, "MX Leads 2"))
    assert second["not_started"] is False and meta.refused == 2, "the next campaign runs as today"
    assert _publisher(FakeMeta()).blocked_link_hosts == {}


# ───────────────────────── Task 3: the stop message ─────────────────────────

def test_t7_a_copy_leftover_is_named_and_no_guessed_copy_name():
    left, = pe.left_in_meta(campaign=True, adsets=1, name="X copy 2", is_copy=True)
    assert '"X copy 2"' in left and "copy 1" not in left and "X copy 2 copy" not in left
    assert "next free copy number" in left


def test_t7_failure_uses_the_published_name_and_the_campaign_id(tmp_path):
    plan = cr.plan_from_draft(_d(tmp_path, "X"))
    out = cr.Outcome(campaign_name="X", published_as="X copy 2", copy_number=2, campaign_id="120000",
                     adset_ids=["2"])
    f = cr.CampaignCreator._failure(SimpleNamespace(facts=None), plan, out, _refusal(), kind="graph_error")
    text = f.text()
    assert '"X copy 2"' in text and '"X copy 1"' not in text and "next free copy number" in text
    assert f.details["left_campaign_id"] == "120000"
    assert f"(domain {HOST}" in text and ".." not in text


def test_t8_no_ads_says_acl_never_deletes_and_no_double_period():
    left, = pe.left_in_meta(campaign=True, adsets=1, ads=0, name="X")
    assert left.endswith("It has no ads: delete it in Ads Manager if you will not publish again "
                         "(ACL never deletes).")
    with_ads, = pe.left_in_meta(campaign=True, adsets=1, ads=1, name="X")
    assert "It has no ads" not in with_ads


def test_failure_text_has_no_double_period():
    f = pe.Failure("meta_refusal", "Meta: A", "Fix it in the draft, then Publish again.",
                   left=["Left in Meta: a paused campaign.", "Second."])
    assert ".." not in f.text()
    assert f.text() == ("Meta: A - Fix it in the draft, then Publish again. Left in Meta: a paused campaign. "
                        "Second.")


# ───────────────────────── review additions ─────────────────────────

def test_an_instant_form_ad_blames_no_tracker_domain(tmp_path):
    """An Instant Form ad sends INSTANT_FORM_LINK, not the tracker link: no link suffix and no host to skip."""
    plan = cr.plan_from_draft(_d(tmp_path, "X"))
    assert cr.CampaignCreator._sent_link(plan, "while creating ad 1 creative") == f"https://{HOST}/abc"
    plan.ad_sets[0].destination = cr.DEST_FORM
    assert cr.CampaignCreator._sent_link(plan, "while creating ad 1 creative") == ""
    assert cr.CampaignCreator._sent_link(plan, "while creating ad 7") == f"https://{HOST}/abc"  # not in a form set
    out = cr.Outcome(campaign_name="X", published_as="X", campaign_id="120000", adset_ids=["2"])
    f = cr.CampaignCreator._failure(SimpleNamespace(facts=None), plan, out, _refusal(), kind="graph_error")
    assert f.key == "meta_ad_refusal" and "(domain " not in f.short and "blocked_host" not in f.details


def test_user_info_and_query_never_reach_the_line_but_the_port_stays():
    f = pe.classify(_refusal(), kind="graph_error", ctx={"link": f"https://u:secret@{HOST}:8443/p?q=1"})
    assert "secret" not in f.line() and "u:" not in f.line() and "q=1" not in f.line()
    assert f"link https://{HOST}:8443/p (domain {HOST};" in f.short
    assert f.details["blocked_host"] == HOST


def test_the_empty_targeting_leftover_keeps_its_reuse_line_without_delete_advice():
    left, = pe.left_in_meta(campaign=True, empty_note=True, name="X")
    assert left == "Left in Meta: an empty paused campaign. Publishing again reuses it, you do not need to delete it."


def test_failure_text_keeps_the_join_for_parts_without_a_period():
    f = pe.Failure("k", "Meta: A", "Publish again", left=["Left in Meta: x", "Not created: ad 2."])
    assert f.text() == "Meta: A - Publish again. Left in Meta: x. Not created: ad 2."
    assert pe.Failure("k", "Meta: A", "B.").text() == "Meta: A - B."


# ───────────────────────── round 2 (review R1209U F1): Instant Form campaigns send no tracker link ─────────────────────────

def _form_set(s_):
    s_.destination = "instant_form"
    for ad in s_.ads:
        ad.lead_form_id = FORM


def test_f1_a_form_only_campaign_with_the_blocked_link_is_started(tmp_path):
    meta = BlockedMeta()
    pub = _publisher(meta)
    pub.publish_draft(_d(tmp_path, "MX Leads 1"))
    assert HOST in pub.blocked_link_hosts
    n = len(meta.posts)
    d = _d(tmp_path, "MX Form 2")
    _form_set(d.ad_sets[0])
    res = pub.publish_draft(d)
    assert res["not_started"] is False and "blocked content" not in (res["error"] or ""), res["error"]
    assert len(meta.posts) > n, res["error"]


def test_f1_a_mixed_campaign_with_the_blocked_link_is_still_skipped(tmp_path):
    from src.fb_ads_rpa.draft import AdSetDraft

    meta = BlockedMeta()
    pub = _publisher(meta)
    pub.publish_draft(_d(tmp_path, "MX Leads 1"))
    n = len(meta.posts)
    d = _d(tmp_path, "MX Mixed 2")
    web = d.ad_sets[0]
    form = AdSetDraft(**{**web.__dict__, "name": "MX Mixed form", "ads": [replace(a) for a in web.ads]})
    _form_set(form)
    d.ad_sets.append(form)
    res = pub.publish_draft(d)
    assert res["not_started"] is True and "blocked content" in res["error"], res["error"]
    assert len(meta.posts) == n


def test_the_text_rule_ignores_case_and_publishers_do_not_share_hosts(tmp_path):
    f = pe.classify(_refusal(_blocked_reply(sub=1885999, msg="Content BLOCKED BY OUR SECURITY SYSTEMS")),
                    kind="graph_error", ctx={"link": LINK})
    assert f.details["blocked_host"] == HOST
    meta = BlockedMeta()
    first = _publisher(meta)
    first.publish_draft(_d(tmp_path, "MX Leads 1"))
    assert first.blocked_link_hosts and _publisher(meta).blocked_link_hosts == {}

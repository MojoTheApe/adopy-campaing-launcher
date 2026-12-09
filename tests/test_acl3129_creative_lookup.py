"""ACL-3129 (owner 2026-12-09): the creative listing never blocks Publish.

An account with more than `CREATIVE_LOOKUP_PAGES` pages of creatives, or a listing Meta answers badly, used to
stop with "The creative lookup is incomplete". The owner accepts a duplicate creative instead («у меня нет
проблема создать дубль»): the listing is best-effort, a creative not found in it is written, and a creative
that IS found still has to pass the full content check before it is reused. Graph is fully mocked.
"""
from __future__ import annotations

import copy
import logging
import socket
from pathlib import Path

import pytest

from src.fb_api import creator as cr
from tests.test_acl1761_api_create import FakeMeta, _draft, _run
from tests.test_acl2231_creative_recovery import UntaggedMeta


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """No test here reaches a real host: DNS and outgoing connections are refused (loopback stays usable)."""
    real_connect = socket.socket.connect

    def connect(self, address):
        host = address[0] if isinstance(address, tuple) else address
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError(f"ACL-3129 tests must not reach the network ({host})")
        return real_connect(self, address)

    def refuse(*a, **kw):
        raise AssertionError("ACL-3129 tests must not resolve names")

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket, "gethostbyname", refuse)


GRAPH_ERROR = {"error": {"code": 1, "type": "OAuthException", "message": "(#1) An unknown error occurred"}}
RATE_LIMIT = {"error": {"code": 17, "type": "OAuthException", "message": "(#17) User request limit reached"}}


def _foreign(meta, n):
    for i in range(n):
        meta._new("creative", name=f"someone else's {i}", account_id="1")


def _listing_gets(meta):
    return [q for p, q in meta.gets if p.endswith("/adcreatives")]


def _creative_posts(meta):
    return [p for p, _ in meta.posts if p.endswith("/adcreatives")]


def _ours(meta, plan):
    return [o for o in meta.objects.values() if o["_kind"] == "creative" and plan.label in o.get("name", "")]


def _drop_creative_receipts(meta):
    gone = list(Path(meta._machine_config.name).rglob("creative_receipts/*.json"))
    for f in gone:
        f.unlink()
    return gone


# ── T1–T4: the size of the account never stops Publish ──

@pytest.mark.parametrize("foreign, gets, complete", [(0, 1, True), (300, 3, True), (301, 3, False),
                                                     (5000, 3, False)])
def test_any_number_of_creatives_publishes_with_at_most_the_page_cap(tmp_path, foreign, gets, complete):
    meta = FakeMeta()
    _foreign(meta, foreign)
    out, _ = _run(meta, _draft(tmp_path, ads=2))
    assert out.error == "" and out.readback["ok"] is True, out.error
    assert out.stop_kind != "creative_unknown"
    assert len(_listing_gets(meta)) == gets <= cr.CREATIVE_LOOKUP_PAGES
    assert len(_creative_posts(meta)) == 2 and len(out.ad_ids) == 2
    told = [s for s in out.steps if "most recent creatives" in s]
    # T3/T4: an incomplete listing says so once per campaign (a step, not a warning); a complete one says nothing.
    assert len(told) == (0 if complete else 1), out.steps
    assert not any("most recent creatives" in w for w in out.warnings)


def test_300_creatives_is_a_complete_listing(tmp_path):
    meta = FakeMeta()
    _foreign(meta, 300)
    out, _ = _run(meta, _draft(tmp_path, ads=1))
    assert out.error == ""
    # three full pages, the last one without `next`
    assert [q.get("after") for q in _listing_gets(meta)] == [None, "100", "200"]


# ── T5: a failing page keeps what was read; a Graph stop still stops ──

def _fail_page(meta, page_after, body):
    original = meta._get

    def get(path, params):
        if path.endswith("/adcreatives") and str(params.get("after") or "") == page_after:
            return copy.deepcopy(body)
        return original(path, params)
    meta._get = get


def test_a_graph_error_on_page_two_keeps_page_one_and_publishes(tmp_path, caplog):
    meta = FakeMeta()
    _foreign(meta, 250)
    _fail_page(meta, "100", GRAPH_ERROR)
    with caplog.at_level(logging.WARNING, logger=cr.log.name):
        out, _ = _run(meta, _draft(tmp_path, ads=1))
    assert out.error == "" and out.readback["ok"] is True, out.error
    assert len(_listing_gets(meta)) == 2 and len(_creative_posts(meta)) == 1
    assert any("most recent creatives" in s for s in out.steps)
    assert any("creative listing page 2 failed" in r.getMessage() for r in caplog.records)


def test_a_reused_creative_on_page_one_survives_a_failing_page_two(tmp_path):
    meta = FakeMeta()
    _foreign(meta, 250)                                   # older than ours: ours is newest, on page 1
    draft = _draft(tmp_path, ads=1)
    meta.fail_next["ads"] = "unsent_stuck"
    first, _ = _run(meta, draft)
    assert first.stop_kind == "unknown"
    assert _drop_creative_receipts(meta)
    _fail_page(meta, "100", GRAPH_ERROR)
    posts = len(_creative_posts(meta))
    second, _ = _run(meta, draft)
    assert second.error == "" and len(second.ad_ids) == 1, second.error
    assert len(_creative_posts(meta)) == posts                     # page 1 had it: reused, not sent again


def test_a_graph_stop_on_the_listing_still_stops(tmp_path):
    meta = FakeMeta()
    _foreign(meta, 250)
    _fail_page(meta, "100", RATE_LIMIT)
    out, _ = _run(meta, _draft(tmp_path, ads=1))
    assert out.error and out.stop_kind == "rate_limited", (out.stop_kind, out.error)
    assert _creative_posts(meta) == []


def test_t5b_a_failed_readback_after_an_unknown_creative_write_still_stops(tmp_path):
    """B6: right after an unknown write a failing listing is not "absent": no blind resend."""
    meta = FakeMeta()
    meta.fail_next["adcreatives"] = "unsent"
    original = meta._get
    state = {"posted": False}
    real_write = meta.write

    def write(path, params, *a, **k):
        if path.endswith("/adcreatives"):
            state["posted"] = True
        return real_write(path, params, *a, **k)

    def get(path, params):
        if path.endswith("/adcreatives") and state["posted"]:
            return copy.deepcopy(GRAPH_ERROR)
        return original(path, params)
    meta.write, meta._get = write, get
    out, _ = _run(meta, _draft(tmp_path, ads=1))
    assert out.stop_kind == "unknown" and "readback failed" in out.error, (out.stop_kind, out.error)
    assert len(_creative_posts(meta)) == 1


# ── T6: absence is relaxed, a match is not ──

def test_our_earlier_creative_on_page_one_is_reused_in_a_large_account(tmp_path):
    meta = FakeMeta()
    _foreign(meta, 500)                                   # older than ours: ours is newest, on page 1
    draft = _draft(tmp_path, ads=1)
    meta.fail_next["ads"] = "unsent_stuck"
    first, _ = _run(meta, draft)
    assert first.stop_kind == "unknown"
    assert _drop_creative_receipts(meta)                  # the local receipt is lost (another machine)
    posts = len(_creative_posts(meta))
    second, _ = _run(meta, draft)
    assert second.error == "" and len(second.ad_ids) == 1, second.error
    assert len(_creative_posts(meta)) == posts
    assert any("creative found from a previous run" in s for s in second.steps)
    assert not any("most recent creatives" in s for s in second.steps)     # something matched: no note


def _set_message(spec, text):
    for key in ("link_data", "video_data"):
        if isinstance(spec.get(key), dict) and "message" in spec[key]:
            spec[key]["message"] = text
            return True
    return False


def test_a_foreign_tagged_or_changed_same_name_creative_is_never_adopted(tmp_path):
    meta = FakeMeta()
    draft = _draft(tmp_path, ads=1)
    plan = cr.plan_from_draft(draft)
    meta.fail_next["ads"] = "unsent_stuck"
    first, _ = _run(meta, draft)
    assert first.stop_kind == "unknown"
    (ours,) = _ours(meta, plan)
    foreign = meta._new("creative", **{k: copy.deepcopy(v) for k, v in ours.items() if k not in ("id", "_kind")})
    meta.objects[foreign]["adlabels"] = [{"name": "acl-ffffffffffff"}]
    assert _set_message(ours["object_story_spec"], "edited in Ads Manager")
    _drop_creative_receipts(meta)
    posts = len(_creative_posts(meta))
    second, _ = _run(meta, draft)
    assert second.error == "" and len(second.ad_ids) == 1, second.error
    assert len(_creative_posts(meta)) == posts + 1
    assert ours["id"] not in second.creative_ids and foreign not in second.creative_ids
    ad = meta.objects[second.ad_ids[0]]
    assert ad["creative"]["creative_id"] not in (ours["id"], foreign)


# ── T7: the owner-accepted duplicate ──

class FloodAfterCreativeMeta(FakeMeta):
    """After the first creative POST the account receives 400 newer creatives: ours falls past page 3."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.flooded = False

    def write(self, path, params, *a, **k):
        reply = super().write(path, params, *a, **k)
        if path.endswith("/adcreatives") and not self.flooded:
            self.flooded = True
            _foreign(self, 400)
        return reply


def test_a_lost_creative_write_not_found_in_three_pages_is_sent_once_more(tmp_path):
    meta = FloodAfterCreativeMeta()
    meta.fail_next["adcreatives"] = "lost"                 # created, the answer is lost
    draft = _draft(tmp_path, ads=1)
    plan = cr.plan_from_draft(draft)
    out, _ = _run(meta, draft)
    assert out.error == "" and out.readback["ok"] is True, out.error
    assert len(_creative_posts(meta)) == 2                 # exactly one resend, no third
    first, second = sorted(_ours(meta, plan), key=lambda o: int(o["id"]))
    ad = meta.objects[out.ad_ids[0]]
    assert ad["creative"]["creative_id"] == second["id"]
    assert out.creative_ids == [second["id"]]


# ── T8: an unreadable listing body goes ahead with a new creative ──

@pytest.mark.parametrize("body", [{}, {"data": None}, {"data": {}}, {"data": [None]},
                                  {"data": [{"id": "123"}]}, {"data": [], "paging": []}])
def test_an_unreadable_listing_goes_ahead_with_one_new_creative(tmp_path, body):
    meta = UntaggedMeta()
    original = meta._get
    meta._get = lambda path, params: copy.deepcopy(body) if path.endswith("/adcreatives") else original(path, params)
    out, _ = _run(meta, _draft(tmp_path, ads=1))
    assert out.error == "" and out.stop_kind != "creative_unknown", out.error
    assert len(_creative_posts(meta)) == 1 and len(out.ad_ids) == 1
    assert len(_listing_gets(meta)) == 1                 # R1209O F3: an unreadable page is not read again


def test_valid_rows_next_to_unreadable_ones_are_kept():
    """Unreadable rows are dropped; the valid ones still count, and the listing is marked incomplete."""
    meta = FakeMeta()
    body = {"data": [{"id": "123", "name": "kept"}, {"id": "x1", "name": "bad id"}, {"id": "124", "name": 5}, None]}
    meta._get = lambda path, params: copy.deepcopy(body)
    from src.fb_api import graph as g
    client = g.GraphClient(meta, allow_writes=False, sleep=lambda s: None, min_interval_s=0.0)
    creator = cr.CampaignCreator.__new__(cr.CampaignCreator)
    creator.client = client
    creator._recovery_rows = None

    class Plan:
        act = "act_1"
    rows = creator._creative_listing(Plan())
    assert rows == [{"id": "123", "name": "kept"}]
    assert creator._recovery_complete is False


def test_a_malformed_readback_after_an_unknown_write_resends_once_and_never_more(tmp_path):
    """Owner 2026-12-09: a malformed (not failing) readback is "not found": one resend, no third POST."""
    meta = FakeMeta()
    meta.fail_next["adcreatives"] = "unsent"
    original = meta._get
    real_write = meta.write
    state = {"posted": False}

    def write(path, params, *a, **k):
        if path.endswith("/adcreatives"):
            state["posted"] = True
        return real_write(path, params, *a, **k)
    meta.write = write
    meta._get = lambda path, params: ({"data": None} if path.endswith("/adcreatives") and state["posted"]
                                      else original(path, params))
    out, _ = _run(meta, _draft(tmp_path, ads=1))
    assert out.error == "" and len(out.ad_ids) == 1, out.error
    assert len(_creative_posts(meta)) == 2


@pytest.mark.parametrize("paging", [{"next": "more"}, {"next": "more", "cursors": {"after": ""}},
                                    {"next": "more", "cursors": "x"}])
def test_a_next_without_a_usable_cursor_ends_the_listing(tmp_path, paging):
    meta = FakeMeta()
    original = meta._get
    meta._get = lambda path, params: ({"data": [], "paging": dict(paging)} if path.endswith("/adcreatives")
                                      else original(path, params))
    out, _ = _run(meta, _draft(tmp_path, ads=1))
    assert out.error == "" and len(_creative_posts(meta)) == 1
    assert len(_listing_gets(meta)) == 1
    assert any("most recent creatives" in s for s in out.steps)


def test_a_repeated_cursor_ends_the_listing(tmp_path):
    meta = FakeMeta()
    original = meta._get
    meta._get = lambda path, params: ({"data": [], "paging": {"next": "more", "cursors": {"after": "100"}}}
                                      if path.endswith("/adcreatives") else original(path, params))
    out, _ = _run(meta, _draft(tmp_path, ads=1))
    assert out.error == "" and len(_creative_posts(meta)) == 1
    assert len(_listing_gets(meta)) == 2


def test_one_failed_listing_is_read_again_for_the_next_ad_not_cached(tmp_path):
    """A transient error on page 1 is not cached for the campaign: the next ad reads the listing again."""
    meta = FakeMeta()
    draft = _draft(tmp_path, ads=2)
    meta.fail_next["ads"] = "unsent_stuck"              # both creatives written, no ad
    first, _ = _run(meta, draft)
    assert first.stop_kind == "unknown"
    plan = cr.plan_from_draft(draft)
    before = len(_ours(meta, plan))
    _drop_creative_receipts(meta)
    original = meta._get
    state = {"failed": False}

    def get(path, params):
        if path.endswith("/adcreatives") and not state["failed"]:
            state["failed"] = True
            return copy.deepcopy(GRAPH_ERROR)
        return original(path, params)
    meta._get = get
    gets = len(_listing_gets(meta))
    second, _ = _run(meta, draft)
    assert second.error == "" and len(second.ad_ids) == 2, second.error
    # ad 1: listing failed -> one duplicate; ad 2 (never written before) lists again instead of using a cached []
    assert len(_ours(meta, plan)) == before + 2
    assert len(_listing_gets(meta)) - gets == 2
    told = [s for s in second.steps if "most recent creatives" in s]
    assert len(told) <= 1 and all("error" in s for s in told)

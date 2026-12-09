"""ACL-3129: a retry reuses its own leftover when only the builder's rolled start hour differs.

The builder sets today's start to the next whole hour and rolls it forward every hour, so a retry an hour after
a stopped run carries a start one hour later than the ad set already in Meta. That used to count as "differs from
the builder" and made "copy N+1". The leftover is now resumed when ALL hold: not Lifetime, the plan start is
still ahead, the Meta start is earlier, on the same day (plan start's zone) and on a whole hour. Anything else
still makes a new copy. Graph is `FakeMeta` in memory; times are New York (`_at`).
"""
from __future__ import annotations

import socket

import pytest

from src.fb_api import creator as cr
from tests.test_acl1443_lifetime_budget import ZoneMeta, _at, _creator, _life, _plan
from tests.test_acl1761_api_create import _draft


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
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


@pytest.fixture(autouse=True)
def _team_zone_is_the_account_zone(monkeypatch):
    monkeypatch.setenv("ACL_TEAM_TIMEZONE", "America/New_York")


def _daily(tmp_path, start):
    d = _draft(tmp_path, ads=1)
    d.ad_sets[0].start_time = start
    return d


def _campaigns(meta):
    return meta._of("campaign")


def _kept(out):
    return [w for w in out.warnings if "keeps the start" in w]


def _stopped_after_the_ad_set(tmp_path, meta, draft, now):
    """First run: campaign + ad set are written, the creative write stays unknown -> stop (leftover in Meta)."""
    meta.fail_next["adcreatives"] = "unsent_stuck"
    first = _creator(meta, now=now).run(_plan(draft))
    assert first.stop_kind == "unknown", (first.stop_kind, first.error)
    assert len(_campaigns(meta)) == 1 and len(meta._of("adset")) == 1 and not meta._of("ad")
    return first


# ── T9: one hour later the builder rolled the start; the same campaign is resumed ──

def test_a_retry_an_hour_later_resumes_the_leftover_instead_of_a_copy(tmp_path):
    meta = ZoneMeta()
    first = _stopped_after_the_ad_set(tmp_path, meta, _daily(tmp_path, "2026-10-20T10:00"), _at(9, 0))
    second = _creator(meta, now=_at(10, 0)).run(_plan(_daily(tmp_path, "2026-10-20T11:00")))
    assert second.error == "" and second.readback["ok"] is True, second.error or second.mismatches
    assert len(_campaigns(meta)) == 1 and len(meta._of("adset")) == 1
    assert second.campaign_id == first.campaign_id and second.copy_number == 0
    assert len(second.ad_ids) == 1
    assert [p.rsplit("/", 1)[1] for p, _ in meta.posts].count("campaigns") == 1
    assert [p.rsplit("/", 1)[1] for p, _ in meta.posts].count("adsets") == 1
    [note] = _kept(second)
    assert "10:00" in note and "11:00" in note and "earlier run" in note, note
    assert any("keeps the start" in s for s in second.steps)
    assert not second.start_moved                     # ACL-3044's plan-cache flag is not touched


def test_a_retry_resumes_also_when_the_name_receipt_is_lost(tmp_path, monkeypatch):
    """The family search path (`_resolve_name` top row) uses the same tolerance as the receipt path."""
    meta = ZoneMeta()
    first = _stopped_after_the_ad_set(tmp_path, meta, _daily(tmp_path, "2026-10-20T10:00"), _at(9, 0))
    monkeypatch.setattr(cr.CampaignCreator, "_read_name_receipt", lambda self, plan: None)
    second = _creator(meta, now=_at(10, 0)).run(_plan(_daily(tmp_path, "2026-10-20T11:00")))
    assert second.error == "" and second.campaign_id == first.campaign_id and second.copy_number == 0
    assert len(_kept(second)) == 1


# ── T10: anything else is still a new copy ──

@pytest.mark.parametrize("first_start, first_at, again_start, again_at", [
    ("2026-10-20T10:00", _at(9, 0), "2026-10-21T11:00", _at(10, 0)),     # another day
    ("2026-10-20T11:00", _at(9, 0), "2026-10-20T10:00", _at(9, 30)),     # the Meta start is later
    ("2026-10-20T10:30", _at(9, 0), "2026-10-20T11:00", _at(10, 0)),     # the Meta start is not a whole hour
    ("2026-10-20T09:00", _at(8, 0), "2026-10-20T10:00", _at(10, 30)),    # the plan start has passed (ACL-3044)
])
def test_other_start_changes_still_make_a_new_copy(tmp_path, first_start, first_at, again_start, again_at):
    meta = ZoneMeta()
    first = _stopped_after_the_ad_set(tmp_path, meta, _daily(tmp_path, first_start), first_at)
    second = _creator(meta, now=again_at).run(_plan(_daily(tmp_path, again_start)))
    assert second.error == "", second.error
    assert second.copy_number == 1 and second.campaign_id != first.campaign_id
    assert len(_campaigns(meta)) == 2 and not _kept(second)


def test_a_lifetime_ad_set_compares_its_start_strictly(tmp_path):
    meta = ZoneMeta()
    first = _stopped_after_the_ad_set(tmp_path, meta, _life(tmp_path, start="2026-10-20T10:00"), _at(9, 0))
    second = _creator(meta, now=_at(10, 0)).run(_plan(_life(tmp_path, start="2026-10-20T11:00")))
    assert second.error == "", second.error
    assert second.copy_number == 1 and second.campaign_id != first.campaign_id and not _kept(second)


def test_another_difference_next_to_a_rolled_start_still_makes_a_copy_without_the_note(tmp_path):
    meta = ZoneMeta()
    first = _stopped_after_the_ad_set(tmp_path, meta, _daily(tmp_path, "2026-10-20T10:00"), _at(9, 0))
    again = _daily(tmp_path, "2026-10-20T11:00")
    again.ad_sets[0].age_min = 30
    second = _creator(meta, now=_at(10, 0)).run(_plan(again))
    assert second.error == "", second.error
    assert second.copy_number == 1 and second.campaign_id != first.campaign_id
    assert not _kept(second) and not any("keeps the start" in s for s in second.steps)


def test_a_half_hour_zone_matches_on_its_own_whole_hour():
    """B9: the whole hour is checked in the plan start's zone, not in UTC (+05:30 never sits on a UTC hour)."""
    c = cr.CampaignCreator.__new__(cr.CampaignCreator)
    from datetime import datetime, timedelta, timezone
    zone = timezone(timedelta(hours=5, minutes=30))
    plan_start = datetime(2026, 10, 20, 11, 0, tzinfo=zone)
    c.now = lambda: plan_start - timedelta(minutes=30)
    c._start_dt = lambda ad_set: plan_start

    class Plan:
        lifetime = False

    class Set:
        start_time, end_time = "2026-10-20T11:00", ""
    assert c._rolled_start_matches(Plan(), Set(), "2026-10-20T10:00:00+0530")
    assert not c._rolled_start_matches(Plan(), Set(), "2026-10-20T10:30:00+0530")
    assert not c._rolled_start_matches(Plan(), Set(), "2026-10-19T10:00:00+0530")
    assert not c._rolled_start_matches(Plan(), Set(), "2026-10-20T11:00:00+0530")
    assert not c._rolled_start_matches(Plan(), Set(), "garbage")


# ── T11: Check plan agrees with Publish ──

def test_check_plan_on_the_leftover_says_resume_not_copy(tmp_path):
    meta = ZoneMeta()
    first = _stopped_after_the_ad_set(tmp_path, meta, _daily(tmp_path, "2026-10-20T10:00"), _at(9, 0))
    out = _creator(meta, now=_at(10, 0)).plan_only(_plan(_daily(tmp_path, "2026-10-20T11:00")))
    assert out.error == "", out.error
    assert out.plan["existing_campaign_id"] == first.campaign_id
    assert not any("Will be published as" in w for w in out.warnings), out.warnings
    assert len(_kept(out)) == 1


# ── review round: the decision is taken once, and a switch to a copy drops the note ──

def test_the_readback_accepts_the_kept_start_after_the_plan_start_has_come(tmp_path):
    """The resume is decided at 10:59; the readback runs at 11:01, after the plan start 11:00 has come."""
    meta = ZoneMeta()
    first = _stopped_after_the_ad_set(tmp_path, meta, _daily(tmp_path, "2026-10-20T10:00"), _at(9, 0))
    clock = {"now": _at(10, 59)}
    creator = _creator(meta, now=_at(10, 59))
    creator.now = lambda: clock["now"]
    real_readback = creator._adset_checks

    def checks(*a, **k):
        if not k.get("note_rolled"):
            clock["now"] = _at(11, 1)                   # the writes took past the hour
        return real_readback(*a, **k)
    creator._adset_checks = checks
    second = creator.run(_plan(_daily(tmp_path, "2026-10-20T11:00")))
    assert second.error == "" and second.campaign_id == first.campaign_id, second.error
    assert clock["now"] == _at(11, 1)
    assert second.readback["ok"] is True, second.mismatches


def test_a_switch_to_a_copy_drops_the_keeps_the_start_note():
    c = cr.CampaignCreator.__new__(cr.CampaignCreator)
    c.progress = lambda text: None
    out = cr.Outcome(campaign_name="C")
    out.warnings.append("other warning")
    c._start_move_notes = []
    c._rolled_start_notes = ["Ad set 'S': keeps the start 10:00 (zone) from the earlier run (the builder now has 11:00)."]
    c._drain_start_move_notes(out)
    assert len(_kept(out)) == 1 and any("keeps the start" in st for st in out.steps)
    c._rolled_kept = {"1": "x"}
    c._drop_rolled_start_notes(out)
    assert out.warnings == ["other warning"] and not any("keeps the start" in st for st in out.steps)
    assert c._rolled_kept == {}

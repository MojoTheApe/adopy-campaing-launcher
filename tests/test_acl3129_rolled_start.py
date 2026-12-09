"""ACL-3129: a retry reuses its own leftover when only the builder's rolled start hour differs.

The builder sets today's start to the next whole hour and rolls it forward every hour, so a retry an hour after
a stopped run carries a start one hour later than the ad set already in Meta. That used to count as "differs from
the builder" and made "copy N+1". The leftover is now resumed when ALL hold: not Lifetime, the plan start is
still ahead, the Meta start is earlier, on the same day (plan start's zone) and on a whole hour. Anything else
still makes a new copy. Graph is `FakeMeta` in memory; times are New York (`_at`).
"""
from __future__ import annotations

import socket
from datetime import datetime
from zoneinfo import ZoneInfo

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


# ── review R1209O F1: every clear of the "keeps the start" note is pinned ──

def _no_note(out):
    return not _kept(out) and not any("keeps the start" in st for st in out.steps)


def test_a_complete_leftover_with_a_rolled_start_makes_a_copy_without_the_note(tmp_path, monkeypatch):
    """Family path: our top campaign matches (rolled start) but is complete -> copy 1; the note is dropped."""
    meta = ZoneMeta()
    first = _creator(meta, now=_at(9, 0)).run(_plan(_daily(tmp_path, "2026-10-20T10:00")))
    assert first.error == "" and len(first.ad_ids) == 1, first.error
    monkeypatch.setattr(cr.CampaignCreator, "_read_name_receipt", lambda self, plan: None)
    second = _creator(meta, now=_at(10, 0)).run(_plan(_daily(tmp_path, "2026-10-20T11:00")))
    assert second.error == "", second.error
    assert second.copy_number == 1 and second.campaign_id != first.campaign_id
    assert _no_note(second)


def _leftover(tmp_path):
    meta = ZoneMeta()
    first = _stopped_after_the_ad_set(tmp_path, meta, _daily(tmp_path, "2026-10-20T10:00"), _at(9, 0))
    creator = _creator(meta, now=_at(10, 0))
    creator._rolled_start_notes, creator._rolled_kept = [], {}
    return meta, first, creator


def _targetings(creator, plan):
    """What `run` prepares before the name choice: the account pixel and the resolved targetings."""
    cr.resolve_pixel(plan, creator.facts)
    return [cr.targeting_for(plan, s, creator.resolver) for s in plan.ad_sets]


def test_resume_state_starts_from_no_notes(tmp_path):
    meta, first, creator = _leftover(tmp_path)
    plan = _plan(_daily(tmp_path, "2026-10-20T10:00"))          # same start: nothing rolled, no note of its own
    creator._rolled_start_notes = ["stale note of an earlier candidate"]
    _sets, _partial, why = creator._resume_state(plan, _targetings(creator, plan), first.campaign_id)
    assert why == [] and creator._rolled_start_notes == []


def test_resume_state_keeps_the_note_only_for_a_matching_candidate(tmp_path):
    meta, first, creator = _leftover(tmp_path)
    good = _plan(_daily(tmp_path, "2026-10-20T11:00"))
    _s, _p, why = creator._resume_state(good, _targetings(creator, good), first.campaign_id)
    assert why == [] and len(creator._rolled_start_notes) == 1
    bad = _daily(tmp_path, "2026-10-20T11:00")
    bad.ad_sets[0].age_min = 30                                  # rolled start AND another difference
    bad = _plan(bad)
    _s, _p, why = creator._resume_state(bad, _targetings(creator, bad), first.campaign_id)
    assert why and creator._rolled_start_notes == []


def test_resolve_name_without_a_family_drops_a_note(tmp_path, monkeypatch):
    meta, first, creator = _leftover(tmp_path)
    monkeypatch.setattr(cr.CampaignCreator, "_read_name_receipt", lambda self, plan: None)
    monkeypatch.setattr(cr.CampaignCreator, "_family_rows", lambda self, plan: [])
    plan = _plan(_daily(tmp_path, "2026-10-20T11:00"))
    creator._rolled_start_notes = ["stale note"]
    choice = creator._resolve_name(plan, _targetings(creator, plan))
    assert choice.existing is None and creator._rolled_start_notes == []


def test_resolve_name_taking_a_new_copy_drops_a_note(tmp_path, monkeypatch):
    meta = ZoneMeta()
    first = _creator(meta, now=_at(9, 0)).run(_plan(_daily(tmp_path, "2026-10-20T10:00")))
    assert first.error == ""
    monkeypatch.setattr(cr.CampaignCreator, "_read_name_receipt", lambda self, plan: None)
    creator = _creator(meta, now=_at(10, 0))
    creator._rolled_start_notes, creator._rolled_kept = [], {}
    plan = _plan(_daily(tmp_path, "2026-10-20T11:00"))
    choice = creator._resolve_name(plan, _targetings(creator, plan))   # complete leftover: not resumed
    assert choice.existing is None and choice.copy_number == 1
    assert creator._rolled_start_notes == []


def test_the_drain_empties_the_pending_notes():
    c = cr.CampaignCreator.__new__(cr.CampaignCreator)
    c.progress = lambda text: None
    out = cr.Outcome(campaign_name="C")
    c._start_move_notes = []
    c._rolled_start_notes = ["Ad set 'S': keeps the start 10:00 (zone) from the earlier run (the builder now has 11:00)."]
    c._drain_start_move_notes(out)
    assert c._rolled_start_notes == [] and len(_kept(out)) == 1


@pytest.mark.parametrize("switch", ["copy", "alive_unknown"])
def test_a_journal_switch_after_a_rolled_resume_drops_the_note(tmp_path, monkeypatch, switch):
    """End to end: the name choice resumed the leftover (note drained), then the journal moves the run to a copy."""
    meta, first, _creator_unused = _leftover(tmp_path)
    real_open = cr.CampaignCreator._open_operation
    calls = {"n": 0}

    def open_operation(self, plan, out, files, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            assert _kept(out), "the rolled resume note is drained before the journal opens"
            if switch == "copy":
                raise cr._SwitchCopy(1)
            raise cr._AliveUnknown(0, first.campaign_id)
        return real_open(self, plan, out, files, **kw)
    monkeypatch.setattr(cr.CampaignCreator, "_open_operation", open_operation)
    creator = _creator(meta, now=_at(10, 0))
    second = creator.run(_plan(_daily(tmp_path, "2026-10-20T11:00")))
    assert calls["n"] >= 2
    assert second.copy_number == 1 and second.campaign_id != first.campaign_id, (second.copy_number, second.error)
    assert _no_note(second)
    assert creator._rolled_kept == {}


# ── review R1209O F2: date boundaries in the plan start's zone ──

def _unit(plan_start, now, *, end_time=""):
    c = cr.CampaignCreator.__new__(cr.CampaignCreator)
    c.now = lambda: now
    c._start_dt = lambda ad_set: plan_start

    class Plan:
        lifetime = False

    class Set:
        start_time = plan_start.strftime("%Y-%m-%dT%H:%M")

    Set.end_time = end_time
    return lambda meta_start: c._rolled_start_matches(Plan(), Set(), meta_start)


NY = ZoneInfo("America/New_York")


@pytest.mark.parametrize("plan_start, now, meta_start, expected", [
    # the day before, one hour earlier: another day -> strict
    (datetime(2026, 10, 20, 0, 0, tzinfo=NY), datetime(2026, 10, 19, 23, 30, tzinfo=NY), "2026-10-19T23:00:00-0400", False),
    (datetime(2026, 10, 20, 1, 0, tzinfo=NY), datetime(2026, 10, 20, 0, 30, tzinfo=NY), "2026-10-19T23:00:00-0400", False),
    # midnight of the same day
    (datetime(2026, 10, 20, 1, 0, tzinfo=NY), datetime(2026, 10, 20, 0, 30, tzinfo=NY), "2026-10-20T00:00:00-0400", True),
    # 19:00 -> 20:00 New York crosses the UTC date (23:00Z -> 00:00Z): still the same local day
    (datetime(2026, 10, 20, 20, 0, tzinfo=NY), datetime(2026, 10, 20, 19, 30, tzinfo=NY), "2026-10-20T19:00:00-0400", True),
    (datetime(2026, 10, 20, 20, 0, tzinfo=NY), datetime(2026, 10, 20, 19, 30, tzinfo=NY), "2026-10-20T23:00:00+0000", True),
    # the same UTC date but another local day
    (datetime(2026, 10, 20, 1, 0, tzinfo=NY), datetime(2026, 10, 20, 0, 30, tzinfo=NY), "2026-10-20T03:00:00+0000", False),
    # the plan start is exactly now: not "still ahead"
    (datetime(2026, 10, 20, 11, 0, tzinfo=NY), datetime(2026, 10, 20, 11, 0, tzinfo=NY), "2026-10-20T10:00:00-0400", False),
    # half a minute past the hour is not a whole hour
    (datetime(2026, 10, 20, 11, 0, tzinfo=NY), datetime(2026, 10, 20, 10, 30, tzinfo=NY), "2026-10-20T10:00:30-0400", False),
    (datetime(2026, 10, 20, 11, 0, tzinfo=NY), datetime(2026, 10, 20, 10, 30, tzinfo=NY), "2026-10-20T10:00:00-0400", True),
])
def test_the_day_and_the_whole_hour_are_judged_in_the_plan_start_zone(plan_start, now, meta_start, expected):
    assert _unit(plan_start, now)(meta_start) is expected


def test_an_end_time_without_lifetime_is_compared_strictly():
    plan_start = datetime(2026, 10, 20, 11, 0, tzinfo=NY)
    match = _unit(plan_start, datetime(2026, 10, 20, 10, 30, tzinfo=NY), end_time="2026-10-25T00:00")
    assert match("2026-10-20T10:00:00-0400") is False

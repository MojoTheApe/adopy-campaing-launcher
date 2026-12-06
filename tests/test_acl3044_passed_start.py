"""ACL-3044: a start time that has passed is moved forward with a note, not refused (Daily and Lifetime).

The server moves any passed start (today or an earlier day, Daily or Lifetime) to the next quarter hour
at least 5 minutes ahead; the page and the Python mirror of the client rules show the same warning with
the predicted time; the Check plan cache never serves a verdict whose start may have passed since.
No Meta and no Multilogin: Graph is `FakeMeta` in memory; all server times are New York (`_at`).
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.fb_api import creator as cr  # noqa: E402
from tests.test_acl1443_lifetime_budget import ZoneMeta, _at, _creator, _life, _plan  # noqa: E402
from tests.test_acl1761_api_create import _draft  # noqa: E402


@pytest.fixture(autouse=True)
def _team_zone_is_the_account_zone(monkeypatch):
    """Team zone = account zone (New York), as in test_acl1443: one clock for Daily and Lifetime."""
    monkeypatch.setenv("ACL_TEAM_TIMEZONE", "America/New_York")


def _daily(tmp_path, start):
    d = _draft(tmp_path, ads=1)
    d.ad_sets[0].start_time = start
    return d


def _notes(out):
    return [w for w in out.warnings if "had passed" in w]


def _n_campaigns(meta):
    return len(meta._of("campaign"))


# ───────────────────────── Task 1: server ─────────────────────────

def test_daily_start_earlier_today_is_moved(tmp_path):
    plan = _plan(_daily(tmp_path, "2026-10-20T09:00"))
    out = _creator(ZoneMeta(), now=_at(9, 30)).plan_only(plan)
    assert out.error == "", out.error
    assert plan.ad_sets[0].start_time == "2026-10-20T09:45"
    [note] = _notes(out)
    assert "moved to 09:45" in note and "ad account time zone" in note and " on " not in note


def test_daily_start_on_an_earlier_day_is_moved(tmp_path):
    plan = _plan(_daily(tmp_path, "2026-10-18T09:00"))
    out = _creator(ZoneMeta(), now=_at(9, 30)).plan_only(plan)
    assert out.error == "", out.error
    assert plan.ad_sets[0].start_time == "2026-10-20T09:45"
    [note] = _notes(out)
    assert "2026-10-18 09:00" in note and "moved to 09:45" in note


def test_lifetime_start_on_an_earlier_day_is_moved(tmp_path):
    plan = _plan(_life(tmp_path, start="2026-10-18T00:00", end="2026-10-25T00:00"))
    out = _creator(ZoneMeta(), now=_at(9, 30)).plan_only(plan)
    assert out.error == "", out.error
    assert plan.ad_sets[0].start_time == "2026-10-20T09:45"
    [note] = _notes(out)
    assert "2026-10-18 00:00" in note and "moved to 09:45" in note


def test_lifetime_today_start_is_still_moved(tmp_path):
    plan = _plan(_life(tmp_path, start="2026-10-20T09:00"))
    out = _creator(ZoneMeta(), now=_at(9, 30)).plan_only(plan)
    assert out.error == "" and plan.ad_sets[0].start_time == "2026-10-20T09:45"
    [note] = _notes(out)
    assert "the start 09:00 (" in note and "moved to 09:45." in note
    assert "waited in the queue" not in note


@pytest.mark.parametrize("kind", ["daily", "lifetime"])
@pytest.mark.parametrize("now,expected", [
    (_at(9, 6), "2026-10-20T09:15"),
    (_at(9, 10), "2026-10-20T09:15"),
    (_at(9, 10, 30), "2026-10-20T09:30"),
    (_at(9, 11), "2026-10-20T09:30"),
])
def test_moved_start_is_the_next_quarter_hour_at_least_five_minutes_ahead(tmp_path, kind, now, expected):
    draft = (_daily(tmp_path, "2026-10-19T09:00") if kind == "daily"
             else _life(tmp_path, start="2026-10-19T09:00"))
    plan = _plan(draft)
    creator = _creator(ZoneMeta(), now=now)
    out = creator.plan_only(plan)
    assert out.error == "", out.error
    assert plan.ad_sets[0].start_time == expected
    assert creator._start_dt(plan.ad_sets[0]) - now >= timedelta(minutes=5)


def test_lifetime_end_before_the_moved_start_is_refused_naming_both(tmp_path):
    plan = _plan(_life(tmp_path, start="2026-10-18T09:00", end="2026-10-20T09:40"))
    out = _creator(ZoneMeta(), now=_at(9, 30)).plan_only(plan)
    assert "2026-10-20T09:40" in out.error and "2026-10-20T09:45" in out.error, out.error
    assert "moved from 2026-10-18 09:00" in out.error


@pytest.mark.parametrize("kind", ["daily", "lifetime"])
def test_the_move_crosses_midnight_for_daily_and_lifetime(tmp_path, kind):
    draft = (_daily(tmp_path, "2026-10-20T23:00") if kind == "daily"
             else _life(tmp_path, start="2026-10-20T23:00", end="2026-10-25T09:00"))
    plan = _plan(draft)
    out = _creator(ZoneMeta(), now=_at(23, 56)).plan_only(plan)
    assert out.error == "" and plan.ad_sets[0].start_time == "2026-10-21T00:15"
    [note] = _notes(out)
    assert "moved to 00:15 on 2026-10-21" in note


def test_lifetime_end_at_midnight_before_a_move_across_midnight_is_refused(tmp_path):
    # Last day 10-20 (end 10-21 00:00); at 23:56 the start moves to 00:15 of 10-21 - after the end.
    plan = _plan(_life(tmp_path, start="2026-10-20T00:00", end="2026-10-21T00:00"))
    out = _creator(ZoneMeta(), now=_at(23, 56)).plan_only(plan)
    assert "2026-10-21T00:00" in out.error and "2026-10-21T00:15" in out.error, out.error
    assert "moved from 2026-10-20 00:00" in out.error


def test_budget_floor_counts_from_the_moved_start(tmp_path):
    # Start 10-15, end 10-22 00:00, now 10-20 12:00: the period left is under 2 days; budget = minimum x 2.
    draft = _life(tmp_path, budget=2.0, start="2026-10-15T00:00", end="2026-10-22T00:00")
    out = _creator(ZoneMeta(min_daily="100"), now=_at(12, 0)).plan_only(_plan(draft))
    assert out.error == "", out.error
    assert {v["rule"]: v for v in out.audit}["budget_min"]["status"] == "ok"
    # Without the account fact the table minimum ($1 a day) is counted over the same shortened period.
    out = _creator(ZoneMeta(min_daily=None), now=_at(12, 0)).plan_only(_plan(draft))
    assert {v["rule"]: v for v in out.audit}["budget_min"]["status"] == "ok"


def test_budget_floor_problem_and_lifetime_days_do_not_change_the_plan(tmp_path):
    plan = _plan(_life(tmp_path, budget=2.0, start="2026-10-15T00:00", end="2026-10-22T00:00"))
    creator = _creator(ZoneMeta(min_daily="100"), now=_at(12, 0))
    assert creator.budget_floor_problem(plan) == "" and creator.lifetime_days(plan) == 2
    assert plan.ad_sets[0].start_time == "2026-10-15T00:00"


def test_a_repeat_of_a_start_moved_from_an_earlier_day_reuses_the_campaign(tmp_path):
    meta = ZoneMeta()
    kw = dict(start="2026-10-18T09:00", end="2026-10-25T09:00")
    first = _creator(meta, now=_at(9, 30)).run(_plan(_life(tmp_path, **kw)))
    assert first.error == "" and first.published_as == "MX Leads 1", first.error
    n = _n_campaigns(meta)
    again = _creator(meta, now=_at(10, 0, day=21)).run(_plan(_life(tmp_path, **kw)))
    assert again.error == "" and again.published_as == "MX Leads 1", (again.published_as, again.error)
    assert _n_campaigns(meta) == n


def test_a_repeat_of_a_moved_daily_start_reuses_the_campaign(tmp_path):
    meta = ZoneMeta()
    first = _creator(meta, now=_at(9, 30)).run(_plan(_daily(tmp_path, "2026-10-19T09:00")))
    assert first.error == "" and first.published_as == "MX Leads 1", first.error
    n = _n_campaigns(meta)
    again = _creator(meta, now=_at(9, 40)).run(_plan(_daily(tmp_path, "2026-10-19T09:00")))
    assert again.error == "" and again.published_as == "MX Leads 1", (again.published_as, again.error)
    assert _n_campaigns(meta) == n


@pytest.mark.parametrize("edited", [
    "2026-10-18T08:00:00-0400",      # before the start of the plan
    "2026-10-20T10:15:00-0400",      # later than now + 20 minutes
    "2026-10-20T09:47:00-0400",      # not on a quarter hour
])
def test_a_real_start_edit_in_meta_is_still_a_difference_for_an_earlier_day_start(tmp_path, edited):
    meta = ZoneMeta()
    kw = dict(start="2026-10-18T09:00", end="2026-10-25T09:00")
    assert _creator(meta, now=_at(9, 30)).run(_plan(_life(tmp_path, **kw))).error == ""
    [row] = meta._of("adset")
    row["start_time"] = edited
    out = _creator(meta, now=_at(9, 40)).run(_plan(_life(tmp_path, **kw)))
    assert out.published_as == "MX Leads 1 copy 1", (edited, out.published_as)


def test_format_error_and_lifetime_without_start_stay_errors(tmp_path):
    with pytest.raises(cr.PlanError, match="not a date and time"):
        _plan(_daily(tmp_path, "tomorrow"))
    with pytest.raises(cr.PlanError, match="start"):
        _plan(_life(tmp_path, start=""))


def test_unknown_account_zone_still_refuses_a_daily_start(tmp_path):
    meta = ZoneMeta(tz=None)
    out = _creator(meta, now=_at(9, 30)).run(_plan(_daily(tmp_path, "2026-10-18T09:00")))
    assert "time zone" in out.error and meta.posts == []

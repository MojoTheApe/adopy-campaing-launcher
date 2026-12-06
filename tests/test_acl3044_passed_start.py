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


def test_a_copy_name_rescue_keeps_the_move_note(tmp_path, monkeypatch):
    """ACL-2583 rescue (`_CampaignRewrite`): the run goes on as "<name> copy 1"; the moved start keeps its note."""
    from tests.test_acl1856_operation_journal import Clock
    from tests.test_acl1856_operation_journal import _creator as _jcreator
    from tests.test_acl2583_transient_alive import Crashy
    from src.fb_api import operation_journal as oj

    clock = Clock()
    journal = oj.OperationJournal(tmp_path / "ops", clock=clock)
    kw = dict(start="2026-10-18T09:00", end="2026-10-25T09:00")
    meta = Crashy()
    meta.crash_at, meta.phase = 1, "after"
    first_creator, _c = _jcreator(meta, journal, now=lambda: _at(9, 30))
    first = first_creator.run(_plan(_life(tmp_path, **kw)))
    assert meta.posts[-1][0].endswith("/campaigns"), first.error
    meta.crash_at = None
    monkeypatch.setattr(cr.CampaignCreator, "_campaign_rows", lambda self, act, name: [])
    monkeypatch.setattr(cr.CampaignCreator, "_find_campaign", lambda self, plan, after_unknown=False: None)
    monkeypatch.setattr(cr.CampaignCreator, "_family_rows", lambda self, plan: [])
    creator, _c = _jcreator(meta, journal, now=lambda: _at(9, 31))
    creator.sleep = lambda s: setattr(clock, "t", clock.t + s)
    clock.t += 60
    again = creator.run(_plan(_life(tmp_path, **kw)))
    assert again.error == "", again.error
    assert again.published_as.endswith(" copy 1"), again.published_as
    assert again.start_moved
    notes = _notes(again)
    assert notes and all("2026-10-18 09:00" in n and "moved to 09:45" in n for n in notes), again.warnings


# ───────────────────────── Task 2: client rules, page and Python ─────────────────────────

from src.fb_api import preflight_rules as pf  # noqa: E402
from tests.test_acl1819_preflight import _harness, _multi, _set, _with  # noqa: E402


def _rule(inp, rid):
    return {v["rule"]: v for v in pf.evaluate_client(inp)}[rid]


def _js_rule(inp, rid):
    return {v["rule"]: v for v in _harness("--evaluate", {"x": inp})["x"]}[rid]


def _warning_text(start, moved):
    return (f"Start {start[:10]} {start[11:]} has passed; Publish moves it to the next quarter hour at least "
            f"5 minutes ahead (about {moved[:10]} {moved[11:]})")


MOVED_CASES = [
    ("2026-10-12T12:00", "2026-10-12T12:15"),
    ("2026-10-12T12:09", "2026-10-12T12:15"),
    ("2026-10-12T12:10", "2026-10-12T12:30"),     # the server rounds the seconds of 12:10 up: 12:16 -> 12:30
    ("2026-10-12T12:11", "2026-10-12T12:30"),
    ("2026-10-12T23:50", "2026-10-13T00:00"),
    ("2026-10-12T23:56", "2026-10-13T00:15"),
    ("2026-12-31T23:58", "2027-01-01T00:15"),
    ("2028-02-28T23:56", "2028-02-29T00:15"),
]


@pytest.mark.parametrize("now,moved", MOVED_CASES)
def test_moved_start_wall_in_python(now, moved):
    assert pf.moved_start_wall(now) == moved


def test_moved_start_wall_matches_in_python_and_js():
    js = _harness("--moved", [now for now, _ in MOVED_CASES])["moved"]
    assert js == [moved for _, moved in MOVED_CASES] == [pf.moved_start_wall(now) for now, _ in MOVED_CASES]


def test_the_page_gets_the_move_constants():
    consts = pf.export_rules()["consts"]
    assert consts["start_move_margin_min"] == 5 and consts["start_move_step_min"] == 15
    assert cr.CampaignCreator.TODAY_START_MARGIN == timedelta(minutes=5)
    assert cr.CampaignCreator.TODAY_START_STEP_MIN == 15
    assert pf.JSON_PATH.read_text(encoding="utf-8") == pf.export_json()


CLIENT_WARNINGS = {
    "daily_earlier_today": (_with(start_time="2026-10-12T08:00", now="2026-10-12T12:00"), "2026-10-12T08:00"),
    "daily_earlier_day": (_with(start_time="2026-10-01T08:00", now="2026-10-12T12:00"), "2026-10-01T08:00"),
    "lifetime_earlier_day": (_with(budget_type="lifetime", start_time="2026-10-01T00:00",
                                   end_time="2026-10-25T00:00", now="2026-10-12T12:00"), "2026-10-01T00:00"),
    "start_equal_to_now": (_with(start_time="2026-10-12T12:00", now="2026-10-12T12:00"), "2026-10-12T12:00"),
}


@pytest.mark.parametrize("name", sorted(CLIENT_WARNINGS))
def test_client_passed_start_is_a_warning_in_python_and_js(name):
    inp, start = CLIENT_WARNINGS[name]
    want = {"rule": "start_time_valid", "status": "warning",
            "detail": _warning_text(start, "2026-10-12T12:15"), "ads": []}
    assert _rule(inp, "start_time_valid") == want
    assert _js_rule(inp, "start_time_valid") == want


def test_client_passed_starts_of_two_sets_name_each_set():
    inp = _multi(_set("A"), _set("B", start_time="2026-10-01T10:00"), _set("C", start_time="2026-10-12T11:00"),
                 now="2026-10-12T12:00")
    got = _rule(inp, "start_time_valid")
    assert got["status"] == "warning" and got["sets"] == [2, 3]
    assert got["detail"] == ("Ad set 2: " + _warning_text("2026-10-01T10:00", "2026-10-12T12:15")
                             + "; Ad set 3: " + _warning_text("2026-10-12T11:00", "2026-10-12T12:15"))
    assert _js_rule(inp, "start_time_valid") == got
    # A format error of one set beats a warning of another: the verdict is an error naming the bad set.
    bad = _multi(_set("A", start_time="soon"), _set("B", start_time="2026-10-01T10:00"), now="2026-10-12T12:00")
    got = _rule(bad, "start_time_valid")
    assert got["status"] == "error" and got["detail"] == "Ad set 1" and got["sets"] == [1]
    assert _js_rule(bad, "start_time_valid") == got


def test_client_future_start_is_ok():
    inp = _with(start_time="2026-10-12T12:01", now="2026-10-12T12:00")
    assert _rule(inp, "start_time_valid")["status"] == "ok" == _js_rule(inp, "start_time_valid")["status"]


def test_client_daily_without_a_clock_is_never_an_error():
    for now in ("", "12.10.2026"):
        inp = _with(start_time="2020-01-01T08:00", now=now)
        assert _rule(inp, "start_time_valid")["status"] == "ok" == _js_rule(inp, "start_time_valid")["status"]


@pytest.mark.parametrize("inp,code", [
    (_with(start_time="20.10.2026 10:00", now="2026-10-12T12:00"), "format"),
    (_with(budget_type="lifetime", end_time="2026-10-25T10:00", now="2026-10-12T12:00"), "required"),
])
def test_client_format_and_lifetime_missing_start_stay_errors(inp, code):
    want = {"rule": "start_time_valid", "status": "error", "detail": code, "ads": []}
    assert _rule(inp, "start_time_valid") == want == _js_rule(inp, "start_time_valid")


@pytest.mark.parametrize("start,end,now,code", [
    ("2026-10-20T00:00", "2026-10-21T00:00", "2026-10-20T23:56", "before_moved_start"),   # midnight
    ("2026-10-18T00:00", "2026-10-20T12:10", "2026-10-20T12:00", "before_moved_start"),
    ("2026-10-18T00:00", "2026-10-20T12:15", "2026-10-20T12:00", "before_moved_start"),   # equal - not after
    ("2026-10-18T00:00", "2026-10-20T12:16", "2026-10-20T12:00", ""),
    ("2026-10-01T10:00", "2026-10-05T10:00", "2026-10-12T12:00", "past"),                # R7: stays "past"
    ("2026-10-20T10:00", "2026-10-20T09:00", "2026-10-12T12:00", "before_start"),
])
def test_client_lifetime_end_before_the_moved_start_is_an_error(start, end, now, code):
    inp = _with(budget_type="lifetime", start_time=start, end_time=end, now=now)
    want = {"rule": "end_time_valid", "status": "error" if code else "ok", "detail": code, "ads": []}
    assert _rule(inp, "end_time_valid") == want == _js_rule(inp, "end_time_valid")


def _server_input(kind, start, now_wall):
    if kind == "daily":
        return _with(start_time=start, now=now_wall)
    return _with(budget_type="lifetime", start_time=start, end_time="2026-10-25T00:00", now=now_wall)


@pytest.mark.parametrize("kind,start", [
    ("daily", "2026-10-18T09:00"), ("lifetime", "2026-10-20T09:00"), ("lifetime", "2026-10-18T00:00")])
def test_page_python_and_server_agree_on_a_passed_start(tmp_path, kind, start):
    inp = _server_input(kind, start, "2026-10-20T09:30")            # New York wall clock = `_at(9, 30)`
    py, js = _rule(inp, "start_time_valid"), _js_rule(inp, "start_time_valid")
    assert py == js and py["status"] == "warning" and "about 2026-10-20 09:45" in py["detail"]
    draft = _daily(tmp_path, start) if kind == "daily" else _life(tmp_path, start=start, end="2026-10-25T00:00")
    plan = _plan(draft)
    out = _creator(ZoneMeta(), now=_at(9, 30)).plan_only(plan)
    assert out.error == "" and any("had passed; moved to 09:45" in w for w in out.warnings), out.error
    assert plan.ad_sets[0].start_time == "2026-10-20T09:45"


def test_the_start_rule_hint_says_a_passed_start_is_moved():
    rule = pf.RULE_BY_ID["start_time_valid"]
    assert rule["severity"] == pf.ERROR
    assert "moved to the next quarter hour at least 5 minutes ahead" in rule["hint"]


# ── page (Chromium): Lifetime card and the Daily audit clock ──

from tests.test_acl1448_israel_time import REPORT, browser, lt  # noqa: E402,F401


def test_lifetime_card_has_no_lt_past_problem(lt):
    for start in ("2020-01-01T10:00", "2999-01-01T10:00"):
        lt.evaluate("(v) => { document.querySelector('[name$=\"_start_time\"]').value = v; }", start)
        assert not any(p["id"] == "lt_past" for p in
                       lt.evaluate("cbLifetime.problems(document.getElementById('slot'))"))
    assert "lt_past" not in REPORT.read_text(encoding="utf-8")


def test_now_for_slot_uses_the_ad_account_zone_or_gives_null(lt):
    got = lt.evaluate("""() => {
        const slot = document.getElementById('slot');
        const fmt = (zone) => { const p = {}; new Intl.DateTimeFormat('en-GB', {timeZone: zone, hourCycle: 'h23',
            year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit'})
            .formatToParts(new Date()).forEach(x => { p[x.type] = x.value; });
            return p.year + '-' + p.month + '-' + p.day + 'T' + p.hour + ':' + p.minute; };
        window.CB_ACCOUNT_FACTS.NY.timezone_name = 'Pacific/Kiritimati';
        const kiri = [cbLifetime.nowForSlot(slot), fmt('Pacific/Kiritimati')];
        window.CB_ACCOUNT_FACTS.NY = {currency: 'USD'};
        const none = cbLifetime.nowForSlot(slot);
        return {kiri, none}; }""")
    assert got["kiri"][0] == got["kiri"][1] and got["none"] is None


_FMT_JS = """(zone) => { const p = {}; new Intl.DateTimeFormat('en-GB', {timeZone: zone || undefined, hourCycle: 'h23',
    year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit'})
    .formatToParts(new Date()).forEach(x => { p[x.type] = x.value; });
    return p.year + '-' + p.month + '-' + p.day + 'T' + p.hour + ':' + p.minute; }"""


def _builder(browser):
    from tests.test_acl1819_preflight_browser import _first, _open
    p, state = _open(browser, "api")
    _first(p)
    return p, state


def _audit_now(p, facts):
    """`cbAuditInput(slot).now` of the open Daily card with these account facts, and the clocks around the call."""
    return p.evaluate("""([facts, fmtSrc]) => { const fmt = eval(fmtSrc);
        const slot = document.querySelector('.cbd-host .cb-slot:not([hidden])');
        // The drawer keeps the account in the form field account_label, not in a .cb-acc-row.
        const label = slot.closest('form').querySelector('[name="account_label"]').value;
        window.CB_ACCOUNT_FACTS = {}; if (facts) window.CB_ACCOUNT_FACTS[label] = facts;
        const zone = facts && facts.timezone_name;
        const before = fmt(zone), now = cbAuditInput(slot).now, after = fmt(zone);
        return {label, before, now, after}; }""", [facts, _FMT_JS])


def test_daily_audit_uses_the_account_zone_when_known(browser):
    p, state = _builder(browser)
    try:
        got = _audit_now(p, {"timezone_name": "Pacific/Kiritimati"})
        assert got["label"] and got["now"] in (got["before"], got["after"]), got
        browser_clock = p.evaluate(f"({_FMT_JS})('')")
        assert got["now"][:13] != browser_clock[:13]          # UTC+14 is never the clock of the test machine
        assert not state["errors"], state["errors"]
    finally:
        state["ctx"].close()


def test_daily_audit_falls_back_to_the_browser_clock(browser):
    p, state = _builder(browser)
    try:
        got = _audit_now(p, None)
        assert got["now"] in (got["before"], got["after"]), got
        assert not state["errors"], state["errors"]
    finally:
        state["ctx"].close()


def test_daily_audit_ignores_a_disabled_lifetime_start_field(browser):
    p, state = _builder(browser)
    try:
        got = p.evaluate("""() => { const slot = document.querySelector('.cbd-host .cb-slot:not([hidden])');
            const sec = slot.querySelector('.cb-adset-sec') || slot;
            const old = document.createElement('input');
            old.type = 'hidden'; old.name = 'camp_0_start_time'; old.value = '2020-01-01T10:00'; old.disabled = true;
            sec.insertBefore(old, sec.firstChild);
            const inp = cbAuditInput(slot);
            return {start: inp.ad_sets[0].start_time,
                    verdict: cbPreflight.evaluate(inp).filter(v => v.rule === 'start_time_valid')[0].status}; }""")
        assert got == {"start": "", "verdict": "ok"}, got
        assert not state["errors"], state["errors"]
    finally:
        state["ctx"].close()


# ───────────────────────── Task 3: Check plan cache and Publish ─────────────────────────

from src.web import plan_cache as pc  # noqa: E402
from tests.test_acl2266_plan_cache import _row  # noqa: E402

T0 = datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)       # 08:00 New York


def _named(draft, name):
    draft.name = draft.ad_sets[0].name = name
    return draft


def test_a_moved_start_row_is_not_cached():
    assert pc.put("Acc", "MX", "", "d1", "MX Leads 1", _row(start_moved=True)) == "start_moved"
    assert pc.peek("Acc", "MX", "", "d1") is None
    assert pc.put("Acc", "MX", "", "d1", "MX Leads 1", _row(start_moved=False)) == ""


def test_dry_run_result_carries_start_moved(tmp_path):
    from src.web import publish_api

    moved = _creator(ZoneMeta(), now=_at(9, 30)).plan_only(_plan(_daily(tmp_path, "2026-10-20T09:00")))
    still = _creator(ZoneMeta(), now=_at(8, 0)).plan_only(_plan(_daily(tmp_path, "2026-10-20T09:00")))
    assert moved.start_moved and not still.start_moved
    assert publish_api.dry_run_result(moved)["start_moved"] is True
    assert publish_api.dry_run_result(still)["start_moved"] is False


@pytest.mark.parametrize("kind,start,due", [
    ("lifetime", "2026-10-20T08:10", False),     # 12:10 UTC - after T0
    ("lifetime", "2026-10-20T07:59", True),
    ("daily", "2026-10-21T01:59", True),          # the account zone is unknown offline: as UTC+14 -> 11:59 UTC
    ("daily", "2026-10-21T02:10", False),
    ("daily", "", False),
    ("daily", "not a time", True),
])
def test_start_may_pass(tmp_path, kind, start, due):
    d = _daily(tmp_path, start) if kind == "daily" else _life(tmp_path, start=start or "2026-10-20T08:10")
    assert pc.start_may_pass(d, T0) is due


def test_a_cached_ok_row_is_not_served_once_the_start_may_have_passed(tmp_path, monkeypatch):
    from src.web import publish_api

    draft = _life(tmp_path, start="2026-10-20T08:10", end="2026-10-25T00:00")     # 10 minutes after T0
    clock = [T0]
    monkeypatch.setattr(pc, "_now", lambda: clock[0])
    part = pc.Partition([draft], "Acc", "MX")
    assert [d.name for d in part.todo] == ["MX Leads 1"]
    part.store([_row()])
    assert part.rejected == {} and pc.counters()["puts"] == 1
    monkeypatch.setattr(publish_api, "build_drafts", lambda slots, **kw: [draft])
    assert len(publish_api.cached_plan([{}], account_label="Acc", country="MX")["results"]) == 1
    assert pc.Partition([draft], "Acc", "MX").hits                                    # still before the start
    clock[0] = T0 + timedelta(minutes=20)
    later = pc.Partition([draft], "Acc", "MX")
    assert later.hits == {} and [d.name for d in later.todo] == ["MX Leads 1"]
    assert later.rejected == {"start_due": 1}
    assert publish_api.cached_plan([{}], account_label="Acc", country="MX")["results"] == []
    # A fresh row of a start that is already due is not stored either (its "about" time would go stale).
    later.store([_row()])
    assert later.rejected == {"start_due": 2} and pc.counters()["puts"] == 1


def test_a_draft_without_a_start_still_uses_the_cache(tmp_path, monkeypatch):
    from src.web import publish_api

    monkeypatch.setattr(pc, "_now", lambda: T0 + timedelta(days=30))
    draft = _draft(tmp_path, ads=1)
    part = pc.Partition([draft], "Acc", "MX")
    part.store([_row()])
    assert part.rejected == {}
    assert pc.Partition([draft], "Acc", "MX").hits
    monkeypatch.setattr(publish_api, "build_drafts", lambda slots, **kw: [draft])
    assert len(publish_api.cached_plan([{}], account_label="Acc", country="MX")["results"]) == 1


@pytest.mark.parametrize("kind", ["daily", "lifetime"])
def test_a_stale_check_plan_result_is_recomputed_at_publish(tmp_path, kind):
    def plan():
        d = (_daily(tmp_path, "2026-10-20T09:00") if kind == "daily"
             else _life(tmp_path, start="2026-10-20T09:00", end="2026-10-25T00:00"))
        return _plan(d)
    check = _creator(ZoneMeta(), now=_at(8, 0)).plan_only(plan())
    assert check.error == "" and not _notes(check) and not check.start_moved
    meta = ZoneMeta()
    run = _creator(meta, now=_at(9, 30)).run(plan())
    assert run.error == "", run.error
    assert any("moved to 09:45" in w for w in run.warnings) and run.start_moved
    [row] = meta._of("adset")
    assert row["start_time"] == "2026-10-20T09:45:00-0400"


def test_a_job_that_waited_past_the_start_publishes_with_the_moved_start(tmp_path, monkeypatch):
    import functools

    from src.web import publish_api
    from tests.test_acl1761_api_create import _publisher

    monkeypatch.setattr(publish_api, "CampaignCreator",
                        functools.partial(cr.CampaignCreator, now=lambda: _at(9, 30)))
    meta = ZoneMeta()
    out = _publisher(meta).publish_draft(_life(tmp_path, start="2026-10-20T09:00", end="2026-10-25T00:00"))
    assert out["campaign_id"] and not out.get("error"), out.get("error")
    assert any("had passed; moved to 09:45" in w for w in out["warnings"]), out["warnings"]
    [row] = meta._of("adset")
    assert row["start_time"] == "2026-10-20T09:45:00-0400"


# ───────────────────────── after review (silent-failure-hunter, pr-test-analyzer) ─────────────────────────

def test_an_end_before_the_moved_start_is_named_before_the_budget_minimum(tmp_path):
    # A tiny budget would also be below the minimum: the end error naming both times comes first.
    draft = _life(tmp_path, budget=0.5, start="2026-10-18T09:00", end="2026-10-20T09:40")
    out = _creator(ZoneMeta(min_daily="100"), now=_at(9, 30)).plan_only(_plan(draft))
    assert "2026-10-20T09:40" in out.error and "2026-10-20T09:45" in out.error, out.error
    assert "below the ad account minimum" not in out.error


def test_the_budget_minimum_error_names_the_moved_start(tmp_path):
    draft = _life(tmp_path, budget=0.5, start="2026-10-15T00:00", end="2026-10-22T00:00")
    out = _creator(ZoneMeta(min_daily="100"), now=_at(12, 0)).plan_only(_plan(draft))
    assert "below the ad account minimum" in out.error and "35 hours" in out.error, out.error
    assert "counts from the moved start 2026-10-20T12:15, because 2026-10-15 00:00 had passed" in out.error


def test_a_switch_copy_rescue_keeps_the_move_note(tmp_path, monkeypatch):
    """ACL-2583 `_SwitchCopy`: the found (unmoved) sets are left for a copy plan whose start is moved here."""
    meta = ZoneMeta()
    kw = dict(start="2026-10-18T09:00", end="2026-10-25T09:00")
    assert _creator(meta, now=_at(9, 30)).run(_plan(_life(tmp_path, **kw))).error == ""
    real = cr.CampaignCreator._open_operation
    calls = []

    def switch_once(self, *a, **k):
        calls.append(1)
        if len(calls) == 1:
            raise cr._SwitchCopy(1)
        return real(self, *a, **k)
    monkeypatch.setattr(cr.CampaignCreator, "_open_operation", switch_once)
    again = _creator(meta, now=_at(9, 40)).run(_plan(_life(tmp_path, **kw)))
    assert again.error == "", again.error
    assert again.published_as == "MX Leads 1 copy 1", again.published_as
    assert again.start_moved
    assert any("2026-10-18 09:00" in w and "moved to 09:45" in w for w in again.warnings), again.warnings
    rows = [r for r in meta._of("adset") if r["name"].endswith("copy 1")]
    assert rows and rows[0]["start_time"] == "2026-10-20T09:45:00-0400"


def test_a_real_daily_start_edit_in_meta_is_still_a_difference(tmp_path):
    meta = ZoneMeta()
    assert _creator(meta, now=_at(9, 30)).run(_plan(_daily(tmp_path, "2026-10-19T09:00"))).error == ""
    [row] = meta._of("adset")
    row["start_time"] = "2026-10-19T08:00:00-0400"          # earlier than the start of the plan
    out = _creator(meta, now=_at(9, 40)).run(_plan(_daily(tmp_path, "2026-10-19T09:00")))
    assert out.published_as == "MX Leads 1 copy 1", out.published_as


def test_client_end_that_has_passed_today_is_past_not_before_moved_start():
    inp = _with(budget_type="lifetime", start_time="2026-10-18T00:00", end_time="2026-10-20T11:00",
                now="2026-10-20T12:00")
    want = {"rule": "end_time_valid", "status": "error", "detail": "past", "ads": []}
    assert _rule(inp, "end_time_valid") == want == _js_rule(inp, "end_time_valid")


@pytest.mark.parametrize("now", ["2026-02-30T12:00", "2026-10-12T25:00", "2026-10-12T12:61"])
def test_client_impossible_now_is_no_clock_in_python_and_js(now):
    inp = _with(budget_type="lifetime", start_time="2026-01-01T08:00", end_time="2026-12-01T00:00", now=now)
    for rid in ("start_time_valid", "end_time_valid"):
        assert _rule(inp, rid)["status"] == "ok" == _js_rule(inp, rid)["status"]


def test_a_passed_start_warning_does_not_block_publish_on_the_page():
    lines = _harness("--lines", {"x": {"input": _with(start_time="2026-10-01T08:00", now="2026-10-12T12:00")}})["x"]
    assert next(x["status"] for x in lines["lines"] if x["rule"] == "start_time_valid") == "warning"
    assert lines["blocks"] is False
    bad = _harness("--lines", {"x": {"input": _with(start_time="soon", now="2026-10-12T12:00")}})["x"]
    assert bad["blocks"] is True


def test_the_cache_rechecks_only_the_draft_whose_start_is_due(tmp_path, monkeypatch):
    monkeypatch.setattr(pc, "_now", lambda: T0)
    due = _named(_life(tmp_path, start="2026-10-20T08:10", end="2026-10-25T00:00"), "A")
    plain = _named(_draft(tmp_path, ads=1), "B")
    pc.Partition([due, plain], "Acc", "MX").store([_row("A"), _row("B")])
    monkeypatch.setattr(pc, "_now", lambda: T0 + timedelta(minutes=20))
    part = pc.Partition([due, plain], "Acc", "MX")
    assert list(part.hits) == ["B"] and [d.name for d in part.todo] == ["A"]
    fresh = _row("A", warnings=["fresh"])
    assert [r["campaign_name"] for r in part.merge([fresh])] == ["A", "B"]


def test_a_failing_start_check_means_no_cache(tmp_path, monkeypatch, caplog):
    def boom(*a, **k):
        raise RuntimeError("broken")
    monkeypatch.setattr(pc, "start_may_pass", boom)
    with caplog.at_level("ERROR"):
        assert pc.start_due(_draft(tmp_path, ads=1)) is True
    assert "could not be checked" in caplog.text
    assert pc.counters()["rejected"].get("start_check_failed") == 1


def test_start_may_pass_looks_at_every_ad_set(tmp_path):
    import copy as _copy

    d = _daily(tmp_path, "")
    second = _copy.deepcopy(d.ad_sets[0])
    second.start_time = "2026-10-20T08:00"
    d.ad_sets.append(second)
    assert pc.start_may_pass(d, T0) is True


# ───────────────────────── review R1206O: journal resume and rescue branches ─────────────────────────

def _journal_resume(tmp_path, monkeypatch, start, first_at, again_at):
    """A run writes campaign + ad set and crashes; the name search lags; the rerun resumes by the journal."""
    from tests.test_acl1856_operation_journal import Clock, Crashy
    from src.fb_api import name_receipt as nr
    from src.fb_api import operation_journal as oj
    from tests.test_acl1761_api_create import ACT

    class ZoneCrashy(Crashy, ZoneMeta):
        pass

    clock = Clock()
    journal = oj.OperationJournal(tmp_path / "ops", clock=clock)

    def creator(meta, now):
        from tests.test_acl1856_operation_journal import _creator as _jcreator
        c, _client = _jcreator(meta, journal, now=lambda: now)
        c.sleep = lambda s: setattr(clock, "t", clock.t + s)     # a real pause moves the journal's clock
        return c

    meta = ZoneCrashy(video_states=("ready",))
    meta.crash_at, meta.phase = 3, "before"
    first = creator(meta, first_at).run(_plan(_daily(tmp_path, start)))
    assert first.stop_kind == "unexpected", (first.stop_kind, first.error)
    meta.crash_at = None
    nr.delete(ACT, "MX Leads 1")
    monkeypatch.setattr(cr.CampaignCreator, "_family_rows", lambda self, plan: [])      # Meta lag
    return meta, first, creator(meta, again_at).run(_plan(_daily(tmp_path, start)))


@pytest.mark.parametrize("first_at", [_at(8, 0), _at(9, 20)], ids=["start-future-first", "start-moved-first"])
def test_a_journal_resume_after_the_start_passed_keeps_the_found_set(tmp_path, monkeypatch, first_at):
    meta, first, out = _journal_resume(tmp_path, monkeypatch, "2026-10-20T09:00", first_at, _at(9, 50))
    assert out.error == "" and not out.stop_kind, (out.stop_kind, out.error)
    assert out.campaign_id == first.operation["partial_ids"]["campaign"]
    assert len(meta._of("campaign")) == 1 and len(meta._of("adset")) == 1
    # the set found in Meta is not moved again and gets no move note
    assert not any("had passed; moved to" in w for w in out.warnings), out.warnings
    assert not out.start_moved


def test_a_journal_resume_without_a_start_is_the_control(tmp_path, monkeypatch):
    meta, first, out = _journal_resume(tmp_path, monkeypatch, "", _at(8, 0), _at(9, 50))
    assert out.error == "" and not out.stop_kind, (out.stop_kind, out.error)


def test_an_end_in_the_past_is_named_before_the_end_after_the_moved_start(tmp_path):
    # R7: the end 09:00 has passed (now 09:30) and is also before the moved start 09:45: "not in the future" wins.
    out = _creator(ZoneMeta(), now=_at(9, 30)).plan_only(
        _plan(_life(tmp_path, start="2026-10-18T09:00", end="2026-10-20T09:00")))
    assert "is not in the future" in out.error and "must be after" not in out.error, out.error


def test_start_equal_to_now_is_moved_on_the_server(tmp_path):
    plan = _plan(_daily(tmp_path, "2026-10-20T09:30"))
    out = _creator(ZoneMeta(), now=_at(9, 30)).plan_only(plan)
    assert out.error == "" and plan.ad_sets[0].start_time == "2026-10-20T09:45"


def test_a_campaign_rewrite_rescue_keeps_the_move_note_of_the_copy(tmp_path, monkeypatch):
    """ACL-2583 `_CampaignRewrite` after a renamed choice: the base plan is unmoved, so only the copy is moved."""
    from tests.test_acl1856_operation_journal import Clock
    from tests.test_acl1856_operation_journal import _creator as _jcreator
    from src.fb_api import operation_journal as oj

    journal = oj.OperationJournal(tmp_path / "ops", clock=Clock())

    def _creator(meta, now):                                   # the rescue branch needs the operation journal
        return _jcreator(meta, journal, now=lambda: now)[0]

    meta = ZoneMeta()
    kw = dict(start="2026-10-18T09:00", end="2026-10-25T09:00")
    assert _creator(meta, now=_at(9, 30)).run(_plan(_life(tmp_path, **kw))).error == ""
    [row] = meta._of("adset")
    row["start_time"] = "2026-10-20T18:00:00-0400"            # a real edit: the repeat picks "copy 1"
    real = cr.CampaignCreator._write
    raised = []

    def write(self, out, label, *a, **k):
        if label == "campaign" and not raised:
            raised.append(1)
            raise cr._CampaignRewrite(1)
        return real(self, out, label, *a, **k)
    monkeypatch.setattr(cr.CampaignCreator, "_write", write)
    again = _creator(meta, now=_at(9, 40)).run(_plan(_life(tmp_path, **kw)))
    assert raised and again.error == "", again.error
    assert again.published_as == "MX Leads 1 copy 2", again.published_as
    assert again.start_moved
    assert any(w.startswith("Ad set 'MX Leads 1 copy 2': the start 2026-10-18 09:00") and "moved to 09:45" in w
               for w in again.warnings), again.warnings
    rows = [r for r in meta._of("adset") if r["name"].endswith("copy 2")]
    assert rows and rows[0]["start_time"] == "2026-10-20T09:45:00-0400"


def test_the_late_check_names_an_end_in_the_past_before_the_end_after_the_moved_start(tmp_path):
    # The run's early check already names a past end; the late check (after the move) must keep the same order (R7).
    plan = _plan(_life(tmp_path, start="2026-10-18T09:00", end="2026-10-20T09:00"))
    creator = _creator(ZoneMeta(), now=_at(9, 30))
    with pytest.raises(cr.PlanError) as exc:
        creator._check_planned(plan, [None], [None])
    assert "is not in the future" in str(exc.value) and "must be after" not in str(exc.value)

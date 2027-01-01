"""ACL-3553: company traffic of all buyers (GET /api/company-traffic). Invented data only."""
from __future__ import annotations

import json

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from src.analysis_agent import account_names, bi_stats, cm_map, connection_settings
from src.analysis_agent.analyze_fb_stats import compute_metrics, enrich_structure
from src.analysis_agent.morning_report import build_morning_report
from src.web import cache, company_traffic as ct, goals, my_buyers, user_accounts, web_child

REAL_LOAD_CM_MAP, REAL_FOR_CM = cm_map.load_cm_map, goals.for_cm
CODES = {"1": "Ann", "2": "Bob", "3": "Cid"}  # Cid has no rows
EMAILS = {"1": "ann@example.test", "2": "bob@example.test", "3": "cid@example.test"}


def _raw(day, cm, account, adset, country, spend, leads, ftds, **extra):
    return {"DATE": day, "ACCOUNT_ALIAS": account, "ADSET_NAME": adset, "AD_TITLE": "1_a", "AD_ASSET": "Asset",
            "COUNTRY": country, "VARIANT": "", "LEADS": leads, "FTDS": ftds, "SPEND": spend, "NET": 0,
            "CM_ID": cm, **extra}


def _stats(rows):
    df = bi_stats.to_workbook_frame(pd.DataFrame(rows), CODES)
    return enrich_structure(compute_metrics(df))


ROWS = [
    _raw("2026-03-02", "1", "AccA", "set-1", "Mexico", 100.0, 5, 1),
    _raw("2026-03-03", "1", "AccA", "set-1", "Mexico", 50.0, 2, 0),
    _raw("2026-03-03", "1", "AccA", "Unknown", "Mexico", 7.0, 0, 2),
    _raw("2026-03-03", "2", "AccB", "set-2", "Kuwait", 40.0, 0, 0),
    _raw("2026-03-03", "2", "AccB", "set-3", "France", 10.0, 1, 0),
    _raw("2026-02-01", "2", "AccB", "old", "Mexico", 999.0, 9, 9),
]


@pytest.fixture
def stats():
    return _stats(ROWS)


@pytest.fixture
def env(monkeypatch, tmp_path, stats):
    """Desktop, signed in as Ann; the Hub accepts her."""
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("ACL_WEB_USER", raising=False)
    monkeypatch.setenv("MY_CM_NAME", "Ann")
    state = {"email": "ann@example.test", "role": "buyer", "status": 200, "df": stats, "goals": []}
    monkeypatch.setattr(cm_map, "load_cm_map", lambda path=None: dict(CODES))
    monkeypatch.setattr(user_accounts, "load_key",
                        lambda: f"{state['email']}.9999999999.{'a' * 64}" if state["email"] else "")
    monkeypatch.setattr(connection_settings, "account_email", lambda fetch=None: state["email"])
    monkeypatch.setattr(my_buyers, "_transport", lambda: None)

    def call(_http, method, path, key, body=None):
        assert (method, path) == ("GET", "/v1/operational-scope")
        if state["status"] != 200:
            return state["status"], {"error": "no"}
        return 200, {"actor": {"email": state["email"], "role": state["role"]}, "accounts": [], "users": []}

    monkeypatch.setattr(my_buyers, "_call", call)
    monkeypatch.setattr(cache, "loaded_statistics", lambda: state["df"])
    monkeypatch.setattr(cache, "cache_built_at", lambda: "2026-03-04T09:00:00")
    monkeypatch.setattr(goals, "for_cm", lambda cm, countries=None: state["goals"])
    return state


def read(date_from="2026-03-01", date_to="2026-03-31", span=""):
    return ct.read(date_from, date_to, span)


def row(data, adset):
    return next(r for r in data["rows"] if r["adset"] == adset)


def buyer(data, name):
    return next(b for b in data["buyers"] if b["name"] == name)


# -- answer shape -------------------------------------------------------------

def test_one_row_per_launch_with_sums_period_and_market(env):
    status, data = read()
    assert status == 200 and data["stats_available"] is True
    assert data["period"] == {"from": "2026-03-01", "to": "2026-03-31"}
    assert data["stats_time"] == "2026-03-04T09:00:00"
    assert data["row_named_by"] == "adset" and data["currency"] == "USD"
    first = row(data, "set-1")
    assert (first["country"], first["buyer"], first["account"]) == ("Mexico", "ann", "AccA")
    assert (first["spend"], first["leads"], first["ftds"]) == (150.0, 7, 1)
    assert first["cpl"] == pytest.approx(150 / 7) and first["cpa"] == 150.0
    assert len(data["rows"]) == 4  # "old" is outside the period
    markets = {c["name"]: (c["code"], c["market"]) for c in data["countries"]}
    assert markets == {"Mexico": ("MX", "Latam"), "Kuwait": ("KW", "GCC"), "France": ("FR", "Other")}


def test_net_deposit_is_summed_per_launch_and_may_be_negative(env):
    env["df"] = _stats([_raw("2026-03-02", "1", "AccA", "set-1", "Mexico", 100.0, 5, 1, NET=250.5),
                        _raw("2026-03-03", "1", "AccA", "set-1", "Mexico", 50.0, 2, 0, NET=-50.0),
                        _raw("2026-03-03", "2", "AccB", "set-2", "Kuwait", 40.0, 0, 0, NET=-30.0)])
    data = read()[1]
    assert row(data, "set-1")["net"] == pytest.approx(200.5)
    assert row(data, "set-2")["net"] == -30.0


def test_cpl_and_cpa_are_empty_when_they_cannot_be_calculated(env):
    data = read()[1]
    kuwait = row(data, "set-2")
    assert kuwait["cpl"] is None and kuwait["cpa"] is None
    assert row(data, "Unknown")["cpl"] is None


def test_span_all_takes_every_date(env):
    data = read("", "", "all")[1]
    assert row(data, "old")["spend"] == 999.0


def test_bad_date_is_refused(env):
    assert read("yesterday", "")[0] == 400


@pytest.mark.parametrize("country,market", [
    ("Brazil", "Latam"), ("Bolivia", "Latam"), ("Paraguay", "Latam"), ("Uruguay", "Latam"), ("Honduras", "Latam"),
    ("Dominican Republic", "Latam"), ("United Arab Emirates", "GCC"), ("UAE", "GCC"), ("Saudi Arabia", "GCC"),
    ("Kuwait", "GCC"), ("Qatar", "GCC"), ("Bahrain", "GCC"), ("Oman", "GCC"), ("France", "Other"),
])
def test_market_covers_all_latin_america_and_the_gulf(country, market):
    assert ct.market_of(country)[1] == market


# -- access -------------------------------------------------------------------

@pytest.mark.parametrize("role", ["buyer", "team_lead", "admin"])
def test_every_role_gets_the_same_company_rows_and_only_own_are_mine(env, role):
    env["role"] = role
    status, data = read()
    assert status == 200
    assert {r["adset"]: r["mine"] for r in data["rows"]} == {
        "set-1": True, "Unknown": True, "set-2": False, "set-3": False}
    assert [(b["name"], b["me"]) for b in data["buyers"]] == [("Ann", True), ("Bob", False), ("Cid", False)]


def test_web_viewer_is_the_one_in_the_shared_mapping(env, monkeypatch, tmp_path):
    (tmp_path / "web_bi_mapping.json").write_text(json.dumps({
        "schema_version": 1, "revision": "r1",
        "mappings": [{"cm_id": c, "email": EMAILS[c], "name": n} for c, n in CODES.items()]}), encoding="utf-8")
    monkeypatch.setenv("ACL_SHARED_ENV", str(tmp_path / ".env"))
    monkeypatch.setenv("ACL_WEB_USER", EMAILS["2"])
    monkeypatch.setenv("MY_CM_NAME", "Ann")  # a machine value must not decide who is looking
    monkeypatch.setattr(cm_map, "load_cm_map", REAL_LOAD_CM_MAP)  # the real shared mapping
    monkeypatch.setattr(goals, "for_cm", REAL_FOR_CM)             # the real shared goals
    env["email"] = EMAILS["2"]
    assert web_child.is_web_child()
    status, data = read()
    assert status == 200
    assert {r["adset"] for r in data["rows"] if r["mine"]} == {"set-2", "set-3"}
    assert [b["name"] for b in data["buyers"] if b["me"]] == ["Bob"]
    assert {c["goal_source"] for c in data["countries"]} <= {"benchmark", None}
    assert "@" not in json.dumps(data)


@pytest.mark.parametrize("change,status", [
    ({"email": ""}, 401), ({"status": 401}, 401), ({"status": 403}, 403), ({"status": 0}, 503),
    ({"role": "nobody"}, 403),
])
def test_no_statistics_without_an_active_sign_in(env, change, status):
    env.update(change)
    got, data = read()
    assert got == status
    assert set(data) == {"error"}


# -- buyers and totals --------------------------------------------------------

def test_buyer_without_rows_is_returned_with_zeros(env):
    cid = buyer(read()[1], "Cid")
    assert (cid["spend"], cid["leads"], cid["ftds"]) == (0, 0, 0)


def test_totals_equal_the_rows_and_the_report(env, stats):
    data = read()[1]
    totals = data["totals"]
    for field in ("spend", "leads", "ftds"):
        assert totals[field] == pytest.approx(sum(r[field] for r in data["rows"]))
        assert totals[field] == pytest.approx(sum(b[field] for b in data["buyers"]))
    period = stats[stats["Date"] >= pd.Timestamp("2026-03-01")]
    report = build_morning_report(df=period, account_rows=[])
    by_cm = [r for c in report["countries"] for r in c["cm_comparison"]]
    assert totals["spend"] == pytest.approx(sum(r["spend"] for r in by_cm))
    assert totals["leads"] == sum(r["leads"] for r in by_cm)
    assert totals["ftds"] == sum(r["deposits"] for r in by_cm)
    assert totals["cpa"] == pytest.approx(207.0 / 3)


def test_rows_without_a_country_are_left_out_like_in_the_report(env):
    env["df"] = _stats(ROWS + [_raw("2026-03-03", "1", "AccA", "nowhere", "", 500.0, 1, 1)])
    data = read()[1]
    assert data["totals"]["spend"] == pytest.approx(207.0)


# -- advice -------------------------------------------------------------------

@pytest.mark.parametrize("spend,ftds,expected", [
    (199.99, 5, None), (200, 5, "raise"),
    (199.99, 0, None), (200, 0, "stop"),
    (500, 0, "stop"),
    (390, 3, None),        # CPA exactly 30% above the goal
    (390.01, 3, "stop"),
    (300, 3, "raise"),     # CPA exactly at the goal
    (300.01, 3, None),
    (200, 2, None),        # at the goal but too few FTDs
])
def test_advice_on_both_sides_of_every_limit(spend, ftds, expected):
    assert ct.advice(spend, 1000, ftds, 100.0, None) == expected


@pytest.mark.parametrize("spend,leads,ftds,goal,limit,expected", [
    (250.00, 10, 1, None, 25.0, None),       # CPL equal to the limit
    (250.01, 10, 1, None, 25.0, "check"),    # one cent above
    (100.01, 4, 0, 100.0, 25.0, "check"),    # less than two goals: no raise or stop, still a check
    (100.00, 4, 0, 100.0, 25.0, None),
    (390.00, 3, 3, 100.0, 25.0, "check"),    # neither raise nor stop
    (300.00, 3, 3, 100.0, 25.0, "raise"),    # raise wins
    (500.00, 3, 0, 100.0, 25.0, "stop"),     # stop wins
    (900.00, 0, 0, None, 25.0, None),        # no leads
    (900.00, 1, 0, None, None, None),        # no limit
])
def test_check_is_a_cpl_above_the_limit_that_is_neither_raise_nor_stop(spend, leads, ftds, goal, limit, expected):
    assert ct.advice(spend, leads, ftds, goal, limit) == expected


def test_limits_are_named_in_one_place():
    assert (ct.MIN_SPEND_IN_GOALS, ct.STOP_ABOVE_GOAL_PCT, ct.RAISE_MIN_FTDS) == (2, 30, 3)


def test_float_sums_do_not_move_a_limit():
    assert ct.advice(sum([0.1] * 3000), 12, 3, 100.0, 25.0) == "raise"
    assert ct.advice(sum([0.1] * 3000), 12, 3, None, 25.0) is None


def test_check_needs_a_country_limit_but_no_goal(env):
    env["df"] = _stats([
        _raw("2026-03-02", "1", "AccA", "over", "Mexico", 250.01, 10, 0),
        _raw("2026-03-02", "1", "AccA", "equal", "Mexico", 250.0, 10, 0),
        _raw("2026-03-02", "1", "AccA", "no-leads", "Mexico", 250.0, 0, 0),
        _raw("2026-03-02", "1", "AccA", "no-limit", "Peru", 900.0, 1, 0),
        _raw("2026-03-02", "1", "AccA", "short-name", "UAE", 81.0, 1, 0),
        _raw("2026-03-02", "1", "AccA", "Unknown", "Mexico", 900.0, 1, 0),
    ])
    data = read()[1]
    assert {r["adset"]: r["advice"] for r in data["rows"]} == {
        "over": "check", "equal": None, "no-leads": None, "no-limit": None, "short-name": "check", "Unknown": None}
    limits = {c["name"]: c["max_cpl"] for c in data["countries"]}
    assert (limits["Mexico"], limits["Peru"]) == (25.0, None)
    assert 80.0 in limits.values(), "the full spelling of a short country name is looked up too"


def test_a_country_with_a_limit_and_no_cpa_goal_gets_check(env, monkeypatch):
    monkeypatch.setattr(ct, "get_benchmark", lambda name: {"max_cpl": 25, "max_cpa": None} if name == "Mexico" else {})
    env["df"] = _stats([_raw("2026-03-02", "1", "AccA", "set-1", "Mexico", 9000.0, 1, 0)])
    data = read()[1]
    assert data["countries"][0]["goal"] is None and data["rows"][0]["advice"] == "check"


def test_no_check_for_another_currency(env):
    env["df"] = _stats([_raw("2026-03-02", "1", "AccA", "set-1", "Mexico", 900.0, 1, 0, STATS_CURRENCY="EUR")])
    data = read()[1]
    assert [(r["advice"], r["judged"], r["early"]) for r in data["rows"]] == [(None, False, False)]


def test_unreadable_goals_still_give_check(env, monkeypatch):
    def broken(*_a, **_k):
        raise OSError("locked")

    monkeypatch.setattr(goals, "for_cm", broken)
    env["df"] = _stats([_raw("2026-03-02", "1", "AccA", "set-1", "Mexico", 9000.0, 1, 0)])
    data = read()[1]
    assert [(r["advice"], r["judged"]) for r in data["rows"]] == [("check", False)]


@pytest.mark.parametrize("status,expected", [("PAUSED", None), ("ACTIVE", "stop")])
def test_a_stopped_campaign_has_no_advice(env, monkeypatch, status, expected):
    from src.analysis_agent import campaign_inventory as ci

    env["goals"] = [{"country": "Mexico", "cpa": 10.0}]
    snap = ci.Snapshot(account="AccA", currency="USD", adsets=[
        {"name": "set-1", "status": status, "effective_status": status, "daily_budget": 100, "lifetime_budget": None}])
    monkeypatch.setattr(ci, "saved_accounts", lambda: ["AccA"])
    monkeypatch.setattr(ci, "get_snapshot", lambda account: snap if account == "AccA" else None)
    got = row(read()[1], "set-1")
    assert got["advice"] == expected
    assert got["judged"] is True, "the card colour and My campaigns do not change"


def test_viewer_goal_wins_over_benchmark(env):
    env["goals"] = [{"country": "Mexico", "cpa": 75.0}]
    data = read()[1]
    mexico = next(c for c in data["countries"] if c["name"] == "Mexico")
    assert (mexico["goal"], mexico["goal_source"]) == (75.0, "mine")
    assert row(data, "set-1")["advice"] == "stop"  # CPA 150, goal 75
    assert row(data, "set-1")["vs_goal_pct"] == 100.0


def test_benchmark_is_used_without_a_goal_and_nothing_without_both(env):
    data = read()[1]
    by_name = {c["name"]: c for c in data["countries"]}
    assert (by_name["Mexico"]["goal"], by_name["Mexico"]["goal_source"]) == (1500.0, "benchmark")
    assert (by_name["France"]["goal"], by_name["France"]["goal_source"]) == (None, None)
    assert row(data, "set-3")["advice"] is None and row(data, "set-3")["vs_goal_pct"] is None


def test_unreadable_goals_give_no_advice_instead_of_the_benchmark(env, monkeypatch):
    def broken(*_a, **_k):
        raise OSError("locked")

    monkeypatch.setattr(goals, "for_cm", broken)
    data = read()[1]
    assert {c["goal_source"] for c in data["countries"]} == {"unavailable"}
    assert {r["advice"] for r in data["rows"]} == {None}


def test_unknown_adset_is_in_totals_and_has_no_advice(env):
    env["goals"] = [{"country": "Mexico", "cpa": 1.0}]
    data = read()[1]
    unknown = row(data, "Unknown")
    assert unknown["matched"] is False and unknown["advice"] is None and unknown["vs_goal_pct"] is None
    assert row(data, "set-1")["matched"] is True
    assert data["totals"]["ftds"] == 3


# -- currency -----------------------------------------------------------------

def test_mixed_currencies_are_never_added_up(env):
    env["goals"] = [{"country": "Mexico", "cpa": 10.0}]
    env["df"] = _stats([
        _raw("2026-03-02", "1", "AccA", "set-1", "Mexico", 100.0, 1, 1, STATS_CURRENCY="USD"),
        _raw("2026-03-02", "1", "AccA", "set-1", "Mexico", 900.0, 1, 1, STATS_CURRENCY="EUR"),
    ])
    data = read()[1]
    assert data["currency"] == ""
    assert {r["currency"]: r["advice"] for r in data["rows"]} == {"USD": "stop", "EUR": None}
    assert data["totals"]["spend"] is None and data["totals"]["cpa"] is None
    assert data["totals"]["ftds"] == 2
    assert buyer(data, "Ann")["spend"] is None and buyer(data, "Cid")["spend"] == 0


# -- missing statistics -------------------------------------------------------

@pytest.mark.parametrize("frame,dates", [
    (None, ("2026-03-01", "2026-03-31")),
    ("empty", ("2026-03-01", "2026-03-31")),
    ("full", ("2025-01-01", "2025-01-31")),
])
def test_missing_statistics_are_said_and_never_look_like_zero(env, frame, dates):
    env["df"] = None if frame is None else (env["df"].iloc[0:0] if frame == "empty" else env["df"])
    status, data = read(*dates)
    assert status == 200 and data["stats_available"] is False
    assert data["rows"] == [] and data["countries"] == []
    assert data["totals"] == {"spend": None, "leads": None, "ftds": None, "cpl": None, "cpa": None}
    assert [(b["name"], b["spend"], b["ftds"]) for b in data["buyers"]] == [
        ("Ann", None, None), ("Bob", None, None), ("Cid", None, None)]


# -- route --------------------------------------------------------------------

def test_route_answers_and_carries_no_private_values(env):
    from src.web.app import app

    response = TestClient(app, base_url="http://127.0.0.1").get("/api/company-traffic?date_from=2026-03-01&date_to=2026-03-31")
    assert response.status_code == 200
    assert "no-store" in response.headers["cache-control"]
    text = response.text
    assert "@" not in text and "a" * 64 not in text and "\\\\" not in text


def test_route_failure_is_a_short_message(env, monkeypatch):
    from src.web.app import app

    def broken(*_a):
        raise RuntimeError("C:\\secret\\path")  # linux-ok: fake path as data

    monkeypatch.setattr(ct, "build", broken)
    response = TestClient(app, base_url="http://127.0.0.1").get("/api/company-traffic")
    assert response.status_code == 500
    assert "secret" not in response.text


# -- ACL-3554: teams and the viewer's own budgets ------------------------------

def test_teams_are_joined_by_buyer_and_a_member_without_statistics_still_appears():
    answer = ct.build(_stats(ROWS), [], CODES.values(), "Ann")
    ct.join_teams(answer, {"available": True, "teams": [{"id": "t1", "name": "North"}],
                           "buyers": [{"name": "Ann", "team_ids": ["t1"]}, {"name": "Dee", "team_ids": ["t1"]},
                                      {"name": "Bob", "team_ids": []}]})
    assert answer["teams"] == {"available": True, "items": [{"id": "t1", "name": "North"}],
                               "members": {"ann": ["t1"], "dee": ["t1"], "bob": []}}
    dee = buyer(answer, "Dee")
    assert (dee["spend"], dee["ftds"], dee["me"]) == (0, 0, False)


def test_unavailable_teams_add_nobody():
    answer = ct.build(None, [], CODES.values(), "Ann")
    ct.join_teams(answer, {"available": False, "teams": [], "buyers": []})
    assert answer["teams"] == {"available": False, "items": [], "members": {}} and len(answer["buyers"]) == 3


def test_the_request_carries_teams_without_an_address_or_hash(env, monkeypatch):
    from src.web import company_teams
    monkeypatch.setattr(company_teams, "read", lambda: {
        "available": True, "teams": [{"id": "t1", "name": "North", "match": "secret@example.test"}],
        "buyers": [{"name": "Ann", "team_ids": ["t1"], "match": "a" * 64}]})
    status, data = read()
    assert status == 200 and data["teams"]["members"] == {"ann": ["t1"]}
    text = json.dumps(data)
    assert "@" not in text and "a" * 64 not in text


def test_own_budget_comes_only_from_the_saved_campaign_list(env, monkeypatch):
    from src.analysis_agent import campaign_inventory as ci

    def adset(name, status="ACTIVE", daily=None):
        return {"name": name, "status": status, "effective_status": status, "daily_budget": daily,
                "lifetime_budget": None}

    snap = ci.Snapshot(account="AccA", currency="USD", adsets=[
        adset("set-1", daily=2500), adset("set-1", daily=1500), adset("set-1", "PAUSED", 9900),
        adset("Unknown", daily=100)])
    monkeypatch.setattr(ci, "saved_accounts", lambda: ["AccA"])
    monkeypatch.setattr(ci, "get_snapshot", lambda account: snap if account == "AccA" else None)
    data = read()[1]
    assert row(data, "set-1")["budget_day"] == 40.0          # the running ones, in money
    assert row(data, "Unknown")["budget_day"] is None        # not matched to an ad set
    assert "budget_day" not in row(data, "set-2")            # another buyer's budget is not looked up
    snap.adsets.append(adset("set-1"))                       # one of them lives on a campaign budget
    assert row(read()[1], "set-1")["budget_day"] is None
    snap.adsets.pop()
    snap.currency = "KWD"
    assert row(read()[1], "set-1")["budget_day"] is None


def test_the_page_matches_accounts_by_the_key_the_statistics_use(env):
    from src.web.app import templates

    data = read()[1]
    assert row(data, "set-1")["account_key"] == account_names.account_key("AccA")


# -- ACL-3633: accounts without spend ------------------------------------------

def _without(*items, df=None, viewer="Ann", rows=ROWS):
    answer = ct.build(_stats(rows) if df is None else df, [], CODES.values(), viewer)
    ct.add_accounts_without_spend(answer, {"available": True, "accounts": [
        {"buyer": b, "account": a, "country": c} for b, a, c in items]}, viewer)
    return answer


def _listed(answer):
    return [(i["buyer"], i["account"]) for i in answer["accounts_without_spend"]["items"]]


def test_an_account_without_a_row_is_listed_and_one_with_spend_is_not():
    answer = _without(("Ann", "AccA", "Mexico"), ("Ann", "acca", "Chile"), ("Ann", "AccZ", "Mexico"),
                      ("Bob", "AccA", "Kuwait"))
    assert answer["accounts_without_spend"]["available"] is True
    assert answer["accounts_without_spend"]["items"] == [
        {"country": "Kuwait", "code": "KW", "market": "GCC", "buyer": "bob", "account": "AccA", "mine": False},
        {"country": "Mexico", "code": "MX", "market": "Latam", "buyer": "ann", "account": "AccZ", "mine": True},
    ]


def _with_unknown(*entries, mapped_names=("ann", "bob"), stat_name="Dee Stats"):
    """Elf191 has traffic under ``stat_name``; entries are (buyer, account, mapped)."""
    rows = [_raw("2026-03-02", "3", "Elf191 SA", "s", "Mexico", 5.0, 0, 0)]
    df = _stats(rows)
    df["CM"] = stat_name
    answer = ct.build(df, [], CODES.values(), "Ann")
    ct.add_accounts_without_spend(answer, {"available": True, "mapped_names": list(mapped_names), "accounts": [
        {"buyer": b, "account": a, "country": "Mexico", "mapped": m} for b, a, m in entries]}, "Ann")
    return _listed(answer)


def test_a_shared_account_is_listed_for_the_buyer_without_spend_only():
    rows = [_raw("2026-03-02", "1", "Elf191", "s", "Mexico", 5.0, 0, 0)]
    assert _listed(_without(("Ann", "Elf191", "Mexico"), ("Bob", "Elf191", "Mexico"), rows=rows)) == [("bob", "Elf191")]


def test_an_account_is_not_repeated_when_the_statistics_name_its_buyer_differently():
    # The mapping does not know Dee: the Hub writes "D. Smith", the statistics "Dee Stats".
    assert _with_unknown(("D. Smith", "Elf191", False), ("D. Smith", "Elf192", False)) == [("d. smith", "Elf192")]
    # A known buyer who shares the account has no spend of his own.
    assert _with_unknown(("D. Smith", "Elf191", False), ("Bob", "Elf191", True)) == [("bob", "Elf191")]


def test_traffic_of_a_known_buyer_is_never_given_to_an_unknown_one():
    assert _with_unknown(("D. Smith", "Elf191", False), stat_name="Ann") == [("d. smith", "Elf191")]
    # Two unknown buyers share the account: nothing tells whose traffic it is, so both stay visible.
    assert _with_unknown(("D. Smith", "Elf191", False), ("E. Jones", "Elf191 SA", False)) == [
        ("d. smith", "Elf191"), ("e. jones", "Elf191 SA")]


def test_a_row_with_leads_and_no_spend_also_keeps_the_account_out():
    rows = [_raw("2026-03-02", "1", "AccA", "set-1", "Mexico", 0.0, 3, 1)]
    assert _listed(_without(("Ann", "AccA", "Mexico"), rows=rows)) == []


def test_an_account_with_only_zeros_in_the_statistics_is_listed():
    rows = [_raw("2026-03-02", "1", "AccA", "set-1", "Mexico", 0.0, 0, 0)]
    assert _listed(_without(("Ann", "AccA", "Mexico"), rows=rows)) == [("ann", "AccA")]


def test_names_are_compared_by_the_account_rules_and_never_by_likeness():
    rows = [
        _raw("2026-03-02", "1", "Elf191 SA", "s", "Mexico", 5.0, 0, 0),
        _raw("2026-03-02", "1", "Elf200", "s", "Mexico", 5.0, 0, 0),
        _raw("2026-03-02", "1", "FacebookMKTOBFLB98", "s", "Mexico", 5.0, 0, 0),
    ]
    answer = _without(("Ann", "Elf191 PE", "Peru"), ("Ann", "elf191 sa", "Peru"), ("Ann", "Elf200 PE", "Peru"),
                      ("Ann", "KLD_BFL_B98", "Peru"), ("Ann", "Elf19", "Peru"), rows=rows)
    assert _listed(answer) == [("ann", "Elf19"), ("ann", "Elf191 PE")]


def test_an_account_with_spend_only_outside_the_period_is_listed(env, monkeypatch):
    from src.web import company_teams

    monkeypatch.setattr(company_teams, "read_accounts", lambda: {
        "available": True, "accounts": [{"buyer": "Bob", "account": "AccB", "country": "Mexico"}]})
    assert _listed(read()[1]) == []
    assert _listed(read("2026-01-01", "2026-01-31")[1]) == [("bob", "AccB")]


def test_duplicate_hub_rows_give_one_item_per_country_buyer_and_account():
    answer = _without(("Ann", "AccZ", "Mexico"), ("ann", "accz", "MX"), ("Ann", "AccZ", "Chile"))
    assert [(i["country"], i["account"]) for i in answer["accounts_without_spend"]["items"]] == [
        ("Chile", "AccZ"), ("Mexico", "AccZ")]


@pytest.mark.parametrize("stored,country,code,market", [
    ("mx", "Mexico", "MX", "Latam"),
    ("UAE", "United Arab Emirates", "AE", "GCC"),
    ("fr", "France", "FR", "Other"),            # the statistics spell it "France"
    ("brazil", "Brazil", "BR", "Latam"),        # not in the statistics, not in the goals list
    ("", "", "", "Other"),
    ("Atlantis", "Atlantis", "", "Other"),
])
def test_country_is_spelled_as_elsewhere(stored, country, code, market):
    item = _without(("Ann", "AccZ", stored))["accounts_without_spend"]["items"][0]
    assert (item["country"], item["code"], item["market"]) == (country, code, market)


def test_the_spelling_of_the_statistics_wins():
    rows = [_raw("2026-03-02", "1", "AccA", "set-1", "UAE", 5.0, 0, 0)]
    answer = _without(("Ann", "AccZ", "United Arab Emirates"), rows=rows)
    assert answer["accounts_without_spend"]["items"][0]["country"] == "UAE"


def test_a_new_buyer_gets_a_buyer_entry_and_nothing_else_changes():
    plain = ct.build(_stats(ROWS), [], CODES.values(), "Ann")
    answer = _without(("Dee", "AccZ", "Japan"))
    dee = buyer(answer, "Dee")
    assert (dee["key"], dee["me"], dee["spend"], dee["leads"], dee["ftds"]) == ("dee", False, 0, 0, 0)
    assert {k: answer[k] for k in ("rows", "totals", "countries")} == {k: plain[k] for k in ("rows", "totals", "countries")}
    assert answer["buyers"][:-1] == plain["buyers"]


def test_items_are_returned_without_statistics():
    answer = _without(("Ann", "AccA", "Mexico"), ("Dee", "AccZ", ""), df=pd.DataFrame())
    assert answer["stats_available"] is False
    assert _listed(answer) == [("dee", "AccZ"), ("ann", "AccA")]   # by country, none first
    assert buyer(answer, "Dee")["spend"] is None


def test_hub_failure_keeps_the_traffic_complete(env, monkeypatch):
    from src.web import company_teams

    company_teams.forget()
    calls = []

    def call(_http, _method, path, _key, body=None):
        calls.append(path)
        if path == "/v1/operational-scope":
            return 200, {"actor": {"email": env["email"], "role": env["role"]}}
        return 404, {"error": "not found"}

    monkeypatch.setattr(my_buyers, "_call", call)
    status, data = read()
    company_teams.forget()
    assert status == 200 and "/v1/company-accounts" in calls
    assert data["accounts_without_spend"] == {"available": False, "items": []}
    assert len(data["rows"]) == 4 and data["totals"]["ftds"] == 3


def test_the_request_carries_accounts_without_an_address_or_hash(env, monkeypatch):
    from src.web import company_teams

    company_teams.forget()
    hub = {"accounts": [{"account": "AccZ", "country": "Mexico", "name": "Bob", "match": "b" * 64}]}
    monkeypatch.setattr(my_buyers, "_call", lambda _h, _m, path, _k, body=None: (
        200, {"actor": {"email": env["email"], "role": env["role"]}} if path == "/v1/operational-scope"
        else hub if path == "/v1/company-accounts" else None))
    status, data = read()
    company_teams.forget()
    assert status == 200 and _listed(data) == [("bob", "AccZ")]
    text = json.dumps(data)
    assert "@" not in text and "b" * 64 not in text and "match\"" not in text


# -- ACL-3627: the accounts of the feed ----------------------------------------

def _map(*rows, **amap):
    return {"countries": [{"country": "Costa Rica", "key": "CR", "rows": list(rows)},
                          {"country": "France", "key": "", "virtual": True, "rows": []}], **amap}


def test_own_accounts_carry_the_keys_the_traffic_rows_are_matched_by():
    got = ct.own_accounts(_map({"account": "Demo_A1 CR", "workbook_alias": "Demo_B1",
                                "state": {"key": "issue", "status_line": "blocked", "status_tip": "tip"}},
                               {"account": "Demo_A2"}))
    # ACL-3630: each item also carries what the actions of an own account need, without ids of profiles or proxies
    actions = {"key": "CR", "note": "", "has_profile": False, "act_id": "", "read_at": "|"}
    assert got == {"available": True, "choices": [], "empty": False, "other_buyer": False, "reading": [],
                   "countries": [{"country": "Costa Rica", "code": "CR", "market": "Latam", "key": "CR", "count": 2, "elsewhere": 0}],
                   "items": [
        {"country": "Costa Rica", "code": "CR", "market": "Latam", "account": "Demo_A1 CR", "alias": "Demo_B1",
         "keys": ["demo_a1", "demo_b1"], "state": "issue", "status": "blocked", "why": "blocked", "next": "", "held": False, **actions},
        {"country": "Costa Rica", "code": "CR", "market": "Latam", "account": "Demo_A2", "alias": "",
         "keys": ["demo_a2", "demo_a2"], "state": "unknown", "status": "", "why": "", "next": "", "held": False, **actions}]}


@pytest.mark.parametrize("amap", [None, {"accounts_unavailable": True, "countries": []}])
def test_accounts_that_could_not_be_loaded_are_not_an_empty_list(amap):
    assert ct.own_accounts(amap) == {"available": False, "items": []}


@pytest.mark.parametrize("role", ["buyer", "team_lead", "admin"])
def test_on_web_only_the_persons_accounts_are_own_whoever_else_is_on_the_map(monkeypatch, tmp_path, role):
    from src.web import account_links as links, app as web
    from tests import test_web_home as home

    monkeypatch.setenv("ACL_WEB_USER", home.EMAIL)
    home._hub_scope(monkeypatch, tmp_path)
    for module in (links, web):
        monkeypatch.setattr(module, "get_ad_account_map_path", lambda: str(tmp_path / "synthetic.csv"))
    monkeypatch.setattr(links, "get_local_config_dir", lambda: str(tmp_path))
    real = home.auth.my_buyers._call

    def call(*args, **kw):
        status, data = real(*args, **kw)
        own = data["accounts"][0]
        data["actor"]["role"] = role
        data["accounts"] += [
            {**own, "account_name": "Member account", "user_email": "member@example.test", "canonical_id": "102",
             "ad_account_id": "act_102", "assignment_ref": "2" * 64},
            # an own account shared with a colleague, and placed under a longer name
            {**own, "account_name": "Demo77", "user_email": "member@example.test", "canonical_id": "103",
             "ad_account_id": "act_103", "assignment_ref": "3" * 64},
            {**own, "account_name": "Demo77", "canonical_id": "103", "ad_account_id": "act_103", "assignment_ref": "4" * 64}]
        return status, data

    monkeypatch.setattr(home.auth.my_buyers, "_call", call)
    for name in ("Own account", "Member account", "Demo77 MX"):
        links.link(name, "country", "Mexico")
    view = web._build_account_map_view({"countries": []}, None)
    assert {r["account"] for c in view["countries"] for r in c["rows"]} == {"Own account", "Member account", "Demo77 MX"}
    assert {i["account"] for i in ct.own_accounts(view)["items"]} == {"Own account", "Demo77 MX"}


@pytest.mark.parametrize("chosen", ["Ann", "Bob"])
def test_on_desktop_own_accounts_do_not_follow_the_workspace_buyer(monkeypatch, tmp_path, chosen):
    from src.web import account_buyer, account_links as links, app as web, buyer

    monkeypatch.delenv("ACL_WEB_USER", raising=False)
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("MY_CM_NAME", "Ann")
    path = tmp_path / "synthetic.csv"
    path.write_text("account_name,ad_account_id,profile_id,buyer\nDemo_Ann,act_1,p1,\nDemo_Bob,act_2,p2,Bob\n", encoding="utf-8")
    for module in (links, web, account_buyer):
        monkeypatch.setattr(module, "get_ad_account_map_path", lambda: str(path))
    monkeypatch.setattr(links, "get_local_config_dir", lambda: str(tmp_path))
    links.link("Demo_Ann", "country", "Peru")
    links.link("Demo_Bob", "country", "Chile")
    monkeypatch.setattr(buyer, "_saved_selected_cm", lambda: chosen)
    view = web._build_account_map_view({"countries": []}, None)
    assert [r["account"] for c in view["countries"] for r in c["rows"]] == [f"Demo_{chosen}"], "the map itself is unchanged"
    items = ct.own_accounts(view)["items"]
    assert [(i["country"], i["account"]) for i in items] == [("Peru", "Demo_Ann")]
    assert buyer.get_selected_cm() == chosen


def test_after_another_person_signs_in_own_rows_and_me_are_theirs(env, monkeypatch):
    from src.web import company_teams

    monkeypatch.setattr(company_teams, "read_accounts", lambda: {"available": True, "accounts": [
        {"buyer": "Ann", "account": "IdleA", "country": "Mexico"}, {"buyer": "Bob", "account": "IdleB", "country": "Mexico"}]})
    for name, mine, idle in (("Ann", {"set-1", "Unknown"}, "IdleA"), ("Bob", {"set-2", "set-3"}, "IdleB")):
        monkeypatch.setenv("MY_CM_NAME", name)
        env["email"] = f"{name.lower()}@example.test"
        status, data = read()
        assert status == 200
        assert {r["adset"] for r in data["rows"] if r["mine"]} == mine
        assert [b["name"] for b in data["buyers"] if b["me"]] == [name]
        assert [i["account"] for i in data["accounts_without_spend"]["items"] if i["mine"]] == [idle]

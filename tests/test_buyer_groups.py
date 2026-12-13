"""ACL-3252 (T7 of ACL-3163): a team lead's watched buyers, grouped under each country on Home.

The dashboard proxies T5's /v1/team/overview and /v1/team/campaigns with the user key (the key never reaches the page).
The hub here is a fake that answers in the shapes of deploy/acl-hub/src/team.js (PR #2301). Made-up names and ids only.
"""
from __future__ import annotations

import json
import logging
from urllib.parse import parse_qs, urlparse

import pytest

from src.web import buyer_groups as bg
from src.web import my_buyers as mb

LEAD = "lead@example.com"


def key_for(email: str) -> str:
    return f"{email}.1999999999.s3cr3t-sig"


def hours_ago(h: float) -> str:
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) - timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ")


def acc(name, state="active", spend=0, leads=0, ftd=0, act="act_101", profile="prof-1", at="recent", reason=None):
    if at == "recent":
        at = hours_ago(1)
    return {"account_name": name, "ad_account_id": act, "profile_id": profile, "folder_id": "fold-1",
            "multilogin_instance": "inst-1", "state": state, "state_reason": reason, "spend": spend, "leads": leads,
            "ftd": ftd, "snapshot_at": at}


def counters(rows):
    c = {"accounts": 0, "active": 0, "issue": 0, "dead": 0, "new": 0, "unknown": 0, "spend": 0, "leads": 0, "ftd": 0}
    for r in rows:
        c["accounts"] += 1
        c[r["state"]] += 1
        c["spend"] += r["spend"]
        c["leads"] += r["leads"]
        c["ftd"] += r["ftd"]
    return c


def overview_fixture():
    """X (Xena) has 4 accounts in UA — 2 active, 1 issue (snapshot 30 h old), 1 without a snapshot, spend 510 + 350 —
    and 1 in PL. Y (Yuri) has 2 active in UA, 1 in FR (a country only the hub knows) and 1 with no country ("--").
    W (Walt) is watched and has no accounts anywhere."""
    x_ua = [acc("Facebook_X1", spend=510, leads=10, ftd=2, act="act_201", profile="prof-x1"),
            acc("Facebook_X2", spend=350, leads=0, act="act_202", profile=None),
            acc("Facebook_X3", state="issue", reason="Payment failed", act="act_203", profile="prof-x3", at=hours_ago(30)),
            acc("Facebook_X4", state="unknown", act="act_204", profile="prof-x4", at=None)]
    x_pl = [acc("Facebook_XP1", spend=40, leads=4, act="act_211", profile="prof-xp1")]
    y_ua = [acc("Facebook_Y1", spend=100, leads=5, act="act_301", profile="prof-y1"),
            acc("Facebook_Y2", spend=20, leads=0, act="act_302", profile="prof-y2")]
    y_fr = [acc("Facebook_YF1", spend=15, leads=1, act="act_311", profile="prof-yf1")]
    y_none = [acc("Facebook_YN1", state="dead", act="act_321", profile="prof-yn1")]
    buyers = [{"email": "walt@example.com", "name": "Walt Buyer", "initial": "W", "color_key": "0a1b2c3d"},
              {"email": "xena@example.com", "name": "Xena Buyer", "initial": "X", "color_key": "4e5f6a7b"},
              {"email": "yuri@example.com", "name": "Yuri Buyer", "initial": "Y", "color_key": "8c9d0e1f"}]

    def country(groups):
        tot = counters([r for _, rows in groups for r in rows])
        return {"totals": {k: tot[k] for k in ("accounts", "active", "issue", "dead", "spend", "leads")},
                "buyers": [{"buyer_email": e, "counters": counters(rows), "accounts": rows} for e, rows in groups]}

    return {"range": {"from": "2026-12-01", "to": "2026-12-12"}, "buyers": buyers,
            "countries": {"FR": country([("yuri@example.com", y_fr)]),
                          "PL": country([("xena@example.com", x_pl)]),
                          "UA": country([("xena@example.com", x_ua), ("yuri@example.com", y_ua)]),
                          "--": country([("yuri@example.com", y_none)])}}


class FakeHub:
    """T1 role probe routes (via my_buyers) + T5 team routes."""

    def __init__(self, me=LEAD, role="team_lead"):
        self.me, self.role = me, role
        self.overview = overview_fixture()
        self.campaigns = {"xena@example.com": [
            {"account_name": "Facebook_X1", "campaign": "UA_Promo_1", "campaign_id": "c-1", "outcome": "ok",
             "finished_at": "2026-12-11T10:00:00Z", "country": "UA", "daily_budget": 50, "n_ads": 3, "published_as": "x"}]}
        self.calls: list[tuple] = []
        self.down = False
        self.status: dict[str, int] = {}

    def __call__(self, method, url, headers, body):
        u = urlparse(url)
        self.calls.append((method, u.path, parse_qs(u.query)))
        if self.down:
            raise OSError("connection refused")
        forced = self.status.get(f"{method} {u.path}")
        if forced:
            return forced, {}, {"error": "not_on_your_list" if forced == 403 else "boom"}
        if headers.get("Authorization") != f"Bearer {key_for(self.me)}":
            return 401, {}, {"error": "unauthorized"}
        lead_or_admin = self.role in ("team_lead", "admin")
        if u.path == "/v1/company-buyers":
            return (200, {}, {"buyers": []}) if lead_or_admin else (403, {}, {"error": "forbidden"})
        if u.path == "/v1/my-watch":
            return (200, {}, {"buyers": []}) if self.role == "team_lead" else (403, {}, {"error": "forbidden"})
        if u.path == "/v1/team/overview":
            if not lead_or_admin:
                return 403, {}, {"error": "forbidden"}
            return 200, {}, self.overview
        if u.path == "/v1/team/campaigns":
            email = parse_qs(u.query).get("user_email", [""])[0]
            if email not in self.campaigns and email not in {b["email"] for b in self.overview["buyers"]}:
                return 403, {}, {"error": "not_on_your_list"}
            return 200, {}, {"user_email": email, "days": 14, "truncated": False, "campaigns": self.campaigns.get(email, [])}
        return 404, {}, {"error": "not found"}

    def paths(self):
        return [p for _m, p, _q in self.calls]


@pytest.fixture(autouse=True)
def _hub_url(monkeypatch):
    monkeypatch.setattr(mb.user_accounts, "hub_url", lambda: "https://hub.example.test")
    mb.forget_role()
    yield
    mb.forget_role()


def as_user(monkeypatch, email=LEAD, role="team_lead") -> FakeHub:
    hub = FakeHub(email, role)
    monkeypatch.setattr(mb.user_accounts, "load_key", lambda: key_for(email))
    monkeypatch.setattr(mb, "_transport", lambda: hub)
    return hub


# ── server: overview ─────────────────────────────────────────────────────────────────────────────────────────

def test_lead_gets_the_overview_for_the_home_period(monkeypatch):
    hub = as_user(monkeypatch)
    status, data = bg.read_overview("2026-12-01", "2026-12-12")
    assert status == 200 and data["ok"] is True and data["groups"] is True
    assert [b["email"] for b in data["buyers"]] == ["walt@example.com", "xena@example.com", "yuri@example.com"]
    assert data["countries"]["UA"]["buyers"][0]["counters"]["spend"] == 860
    q = [q for _m, p, q in hub.calls if p == "/v1/team/overview"][0]
    assert q == {"from": ["2026-12-01"], "to": ["2026-12-12"]}


def test_overview_without_a_period_asks_the_hub_for_today(monkeypatch):
    hub = as_user(monkeypatch)
    bg.read_overview("", "")
    assert [q for _m, p, q in hub.calls if p == "/v1/team/overview"][0] == {}


@pytest.mark.parametrize("frm,to", [("2026-12-01", ""), ("12/01/2026", "2026-12-02"), ("2026-12-05", "2026-12-01")])
def test_a_bad_period_is_refused_before_the_hub(monkeypatch, frm, to):
    hub = as_user(monkeypatch)
    status, data = bg.read_overview(frm, to)
    assert status == 400 and data["ok"] is False
    assert "/v1/team/overview" not in hub.paths()


def test_a_buyer_gets_no_groups_and_the_overview_is_never_called(monkeypatch):
    hub = as_user(monkeypatch, "xena@example.com", role="buyer")
    status, data = bg.read_overview("2026-12-01", "2026-12-12")
    assert status == 200 and data == {"ok": True, "groups": False, "role": "buyer"}
    assert "/v1/team/overview" not in hub.paths()
    bg.read_overview("2026-12-01", "2026-12-12")             # cached role: still no overview call
    assert "/v1/team/overview" not in hub.paths()


def test_an_admin_home_has_no_groups(monkeypatch):
    hub = as_user(monkeypatch, "admin@example.com", role="admin")
    status, data = bg.read_overview("", "")
    assert status == 200 and data["groups"] is False and data["role"] == "admin"
    assert "/v1/team/overview" not in hub.paths()


def test_a_lead_with_an_empty_list_gets_no_groups(monkeypatch):
    hub = as_user(monkeypatch)
    hub.overview = {"range": {"from": "2026-12-12", "to": "2026-12-12"}, "buyers": [], "countries": {}}
    status, data = bg.read_overview("", "")
    assert status == 200 and data["ok"] is True and data["groups"] is False


def test_no_key_means_signed_out_and_no_call(monkeypatch):
    hub = as_user(monkeypatch)
    monkeypatch.setattr(mb.user_accounts, "load_key", lambda: "")
    assert bg.read_overview("", "") == (200, {"ok": False, "reason": "signed_out", "lead": False})
    assert hub.calls == []


def test_hub_down_is_200_ok_false_with_one_quiet_line(monkeypatch, caplog):
    hub = as_user(monkeypatch)
    hub.down = True
    with caplog.at_level(logging.WARNING):
        status, data = bg.read_overview("", "")
    assert status == 200 and data["ok"] is False and data["reason"] == "hub_down"
    assert data["message"] == "Buyers' accounts unavailable."
    assert key_for(LEAD) not in caplog.text


@pytest.mark.parametrize("code,reason", [(500, "hub_down"), (503, "hub_down"), (404, "hub_old"), (401, "signed_out")])
def test_overview_failures_are_200_ok_false(monkeypatch, code, reason):
    hub = as_user(monkeypatch)
    mb._remember(key_for(LEAD), "team_lead")
    hub.status["GET /v1/team/overview"] = code
    status, data = bg.read_overview("", "")
    assert status == 200 and data["ok"] is False and data["reason"] == reason


def test_a_403_on_the_overview_drops_the_cached_role_and_shows_no_groups(monkeypatch):
    hub = as_user(monkeypatch)
    mb._remember(key_for(LEAD), "team_lead")
    hub.status["GET /v1/team/overview"] = 403
    status, data = bg.read_overview("", "")
    assert status == 200 and data["ok"] is True and data["groups"] is False
    assert mb._cached(key_for(LEAD)) == ""


def test_only_known_fields_reach_the_page(monkeypatch):
    hub = as_user(monkeypatch)
    row = hub.overview["countries"]["UA"]["buyers"][0]["accounts"][0]
    row["proxy_host"] = "10.0.0.1"
    row["tracking_link"] = "https://t.example.test/x"
    hub.overview["buyers"][0]["phone"] = "+100"
    status, data = bg.read_overview("", "")
    text = json.dumps(data)
    assert "proxy_host" not in text and "tracking_link" not in text and "phone" not in text
    assert data["countries"]["UA"]["buyers"][0]["accounts"][0]["profile_id"] == "prof-x1"


def test_garbage_rows_are_dropped_not_crashing(monkeypatch):
    hub = as_user(monkeypatch)
    hub.overview["countries"]["UA"]["buyers"].append("nonsense")
    hub.overview["countries"]["UA"]["buyers"][0]["accounts"].append({"no_name": 1})
    hub.overview["countries"]["XX"] = "bad"
    hub.overview["buyers"].append({"name": "no email"})
    status, data = bg.read_overview("", "")
    assert status == 200 and data["ok"] is True
    assert len(data["countries"]["UA"]["buyers"]) == 2
    assert len(data["countries"]["UA"]["buyers"][0]["accounts"]) == 4
    assert "XX" not in data["countries"] and len(data["buyers"]) == 3


# ── server: campaigns ────────────────────────────────────────────────────────────────────────────────────────

def test_campaigns_of_a_watched_buyer(monkeypatch):
    hub = as_user(monkeypatch)
    status, data = bg.read_campaigns("xena@example.com")
    assert status == 200 and data["ok"] is True
    assert data["campaigns"][0]["campaign"] == "UA_Promo_1"
    assert [q for _m, p, q in hub.calls if p == "/v1/team/campaigns"][0] == {"user_email": ["xena@example.com"]}


def test_campaigns_403_not_on_your_list_passes_through(monkeypatch):
    hub = as_user(monkeypatch)
    hub.status["GET /v1/team/campaigns"] = 403
    status, data = bg.read_campaigns("xena@example.com")
    assert status == 403 and data == {"ok": False, "error": "not_on_your_list", "message": bg.NOT_ON_LIST}


def test_campaigns_need_an_email(monkeypatch):
    hub = as_user(monkeypatch)
    assert bg.read_campaigns("nope")[0] == 400
    assert hub.calls == []


def test_campaigns_hub_down(monkeypatch):
    hub = as_user(monkeypatch)
    hub.down = True
    status, data = bg.read_campaigns("xena@example.com")
    assert status == 502 and data["ok"] is False


# ── app routes ───────────────────────────────────────────────────────────────────────────────────────────────

def _run(coro):
    """The routes are coroutines; a browser fixture alive in this module owns a loop, so run them in a thread."""
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(1) as ex:
        return ex.submit(asyncio.run, coro).result()


class Req:
    def __init__(self, **query):
        self.query_params = query


def test_routes_proxy_overview_and_campaigns(monkeypatch):
    from src.web import app as web

    as_user(monkeypatch)
    r = _run(web.api_buyer_groups_overview(Req(**{"from": "2026-12-01", "to": "2026-12-12"})))
    assert r.status_code == 200 and json.loads(r.body)["groups"] is True
    r = _run(web.api_buyer_groups_campaigns(Req(user_email="xena@example.com")))
    assert r.status_code == 200 and json.loads(r.body)["campaigns"]


def test_route_hub_down_is_200_ok_false(monkeypatch):
    from src.web import app as web

    hub = as_user(monkeypatch)
    hub.down = True
    r = _run(web.api_buyer_groups_overview(Req()))
    assert r.status_code == 200 and json.loads(r.body)["ok"] is False


def test_route_bad_period_is_400_and_campaigns_403_passes(monkeypatch):
    from src.web import app as web

    hub = as_user(monkeypatch)
    assert _run(web.api_buyer_groups_overview(Req(**{"from": "2026-12-09"}))).status_code == 400
    hub.status["GET /v1/team/campaigns"] = 403
    assert _run(web.api_buyer_groups_campaigns(Req(user_email="xena@example.com"))).status_code == 403


# ── review R1212B round 2: the quiet line is for a known team lead only ─────────────────────────────────────

def test_hub_down_with_an_unknown_role_is_not_a_lead(monkeypatch):
    hub = as_user(monkeypatch, "xena@example.com", role="buyer")
    hub.down = True
    status, data = bg.read_overview("", "")
    assert status == 200 and data["ok"] is False and data["lead"] is False


def test_hub_down_for_a_known_lead_says_so(monkeypatch):
    hub = as_user(monkeypatch)
    mb._remember(key_for(LEAD), "team_lead")
    hub.down = True
    status, data = bg.read_overview("", "")
    assert data["ok"] is False and data["lead"] is True and data["message"] == bg.UNAVAILABLE


def test_a_401_is_signed_out_and_never_a_lead(monkeypatch):
    hub = as_user(monkeypatch)
    mb._remember(key_for(LEAD), "team_lead")
    hub.status["GET /v1/team/overview"] = 401
    assert bg.read_overview("", "")[1]["lead"] is False

import asyncio
import os
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from src.web import buyer_feed

ALICE = "alice@example.com"
BOB = "bob@example.com"
UNKNOWN = "unmapped@example.com"
LEAD = "lead@example.com"
OTHER_LEAD = "other-lead@example.com"
ADMIN = "admin@example.com"
INACTIVE = "inactive@example.com"
KEY = ".100.signature"
ROSTER = [{"email": email, "name": email.split("@")[0], "role": role, "disabled": email == INACTIVE}
          for email, role in [(ADMIN, "admin"), (LEAD, "team_lead"), (OTHER_LEAD, "team_lead"),
                              (ALICE, "buyer"), (BOB, "buyer"), (UNKNOWN, "buyer"), (INACTIVE, "buyer")]]
DAYS = ("2026-12-01", "2026-12-07")


@pytest.fixture
def feed(monkeypatch):
    active = {"email": LEAD, "role": "team_lead", "calls": [], "bi": []}
    monkeypatch.setattr(buyer_feed.user_accounts, "load_key", lambda: active["email"] + KEY)
    monkeypatch.setattr(buyer_feed.web_child, "web_user", lambda: active["email"])
    monkeypatch.setattr(buyer_feed.web_child, "is_web_child", lambda: False)
    monkeypatch.setattr(buyer_feed, "_codes", lambda: {ALICE: "101", BOB: "102", INACTIVE: "105"})

    def http(method, url, headers, body):
        path = urlsplit(url).path
        active["calls"].append(path)
        assert method == "GET" and body is None
        assert headers["Authorization"] == "Bearer " + active["email"] + KEY
        if path == "/v1/my-watch" and active["role"] == "team_lead":
            watched = [BOB] if active["email"] == OTHER_LEAD else [ALICE, UNKNOWN, INACTIVE, ADMIN, LEAD]
            rows = [{"email": person, "disabled": person == INACTIVE, "manageable": person != ADMIN}
                    for person in watched]
            return 200, {}, {"buyers": rows}
        if path == "/api/users" and active["role"] == "admin":
            return 200, {}, {"users": ROSTER}
        assert path in {"/v1/my-watch", "/api/users"}
        return 403, {}, {}

    def bi(codes, first, last):
        active["bi"].append((codes, first, last))
        return {code: [{"account": f"BI only {code}", "country": "GB", "currency": "USD",
                        "spend": 12.5, "leads": 2, "ftd": 1}] for code in codes}

    monkeypatch.setattr(buyer_feed.my_buyers, "_transport", lambda: http)
    monkeypatch.setattr(buyer_feed.bi_stats, "read_feed", bi)
    return active


def test_admin_can_filter_all_enabled_buyers_under_own_identity(feed):
    feed.update(email=ADMIN, role="admin")
    status, data = buyer_feed.read(BOB, *DAYS)
    assert status == 200
    assert data["identity"] == {"email": ADMIN, "role": "admin"}
    assert {person["email"] for person in data["buyers"]} == {ALICE, BOB, UNKNOWN, LEAD, OTHER_LEAD}
    assert data["groups"][0]["accounts"][0]["account"] == "BI only 102"
    assert feed["bi"] == [(["102"], date(2026, 12, 1), date(2026, 12, 7))]
    assert feed["calls"] == ["/v1/my-watch", "/api/users"]


def test_team_leads_have_separate_feeds_even_when_bi_has_other_buyers(feed):
    status, data = buyer_feed.read("", *DAYS)
    assert status == 200
    groups = {group["email"]: group for group in data["groups"]}
    assert set(groups) == {ALICE, UNKNOWN}
    assert groups[ALICE]["mapped"] and groups[ALICE]["accounts"][0]["account"] == "BI only 101"
    assert not groups[UNKNOWN]["mapped"] and groups[UNKNOWN]["accounts"] == []
    assert buyer_feed.read(BOB, *DAYS) == (403, {"error": "out_of_scope"})
    assert len(feed["bi"]) == 1
    feed["email"] = OTHER_LEAD
    status, data = buyer_feed.read("", *DAYS)
    assert status == 200 and [group["email"] for group in data["groups"]] == [BOB]
    assert feed["bi"][-1][0] == ["102"]


def test_buyer_identity_does_not_grant_access_to_any_team_feed(feed):
    feed.update(email=ALICE, role="buyer")
    status, data = buyer_feed.read("", *DAYS)
    assert status == 200 and data["identity"] == {"email": ALICE, "role": "buyer"}
    assert "buyers" not in data
    assert buyer_feed.read(BOB, *DAYS) == (403, {"error": "out_of_scope"})
    assert not feed["bi"]


def test_signed_out_or_mismatched_google_user_cannot_reuse_retained_hub_key(feed, monkeypatch):
    monkeypatch.setattr(buyer_feed.web_child, "web_user", lambda: "")
    for identity in ("", BOB):
        monkeypatch.setattr(buyer_feed.connection_settings, "_fetch_email", lambda: identity)
        status, data = buyer_feed.read("", *DAYS)
        assert status == 401 and data["error"] == "signed_out"
    assert not feed["calls"] and not feed["bi"]


def test_identity_only_and_invalid_period_never_query_bi(feed):
    status, data = buyer_feed.read("", "", "", identity_only=True)
    assert status == 200 and "groups" not in data and data["identity"]["email"] == LEAD
    assert buyer_feed.read("", "2026-01-01", "2026-12-01")[0] == 400
    assert not feed["bi"]


def test_verified_map_ignores_ambiguous_codes_and_normalizes_emails(tmp_path, monkeypatch):
    monkeypatch.setattr(buyer_feed, "get_local_config_dir", lambda: str(tmp_path))
    monkeypatch.setattr(buyer_feed.web_child, "is_web_child", lambda: False)
    (tmp_path / buyer_feed.MAP_FILE).write_text(
        '{"ALICE@example.com": "101", "bob@example.com": "102", "other@example.com": "102"}', encoding="utf-8")
    assert buyer_feed._codes() == {ALICE: "101"}


def test_feed_endpoint_is_get_only_and_uncacheable(monkeypatch):
    import httpx
    from src.web.app import app

    def read(buyer, start, end, *, identity_only):
        assert (buyer, start, end, identity_only) == (ALICE, *DAYS, False)
        return 200, {"identity": {"email": LEAD, "role": "team_lead"}}

    monkeypatch.setattr(buyer_feed, "read", read)

    async def get():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:9090") as client:
            return await client.get("/api/buyer-feed", params={"buyer": ALICE, "from": DAYS[0], "to": DAYS[1]})

    response = asyncio.run(get())
    assert response.status_code == 200
    assert "no-store" in response.headers["Cache-Control"]
    assert response.json()["identity"]["email"] == LEAD
    assert [route.methods for route in app.routes if getattr(route, "path", None) == "/api/buyer-feed"] == [{"GET"}]


def test_bi_query_scopes_codes_before_aggregation(monkeypatch):
    class Cursor:
        def __init__(self):
            self.calls = []

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def execute(self, query, params):
            self.calls.append((query, params))

        def fetchone(self):
            return (1,)

        def fetchall(self):
            return (("101", "sample", "UK", "GBP", 10, 2, 1), ("102", "outside", "UK", "GBP", 99, 9, 9))

    class Connection:
        def __init__(self):
            self.closed = False
            self.reader = Cursor()

        def cursor(self):
            return self.reader

        def close(self):
            self.closed = True

    connection = Connection()
    monkeypatch.setattr(buyer_feed.bi_stats, "bi_enabled", lambda: True)
    monkeypatch.setattr(buyer_feed.bi_stats, "_settings", lambda: {"database": "fixture", "table": "export"})
    monkeypatch.setattr(buyer_feed.bi_stats, "_connect", lambda _cfg: connection)
    monkeypatch.setenv("BI_CURRENCY", "USD")
    first, last = map(date.fromisoformat, DAYS)
    assert buyer_feed.bi_stats.read_feed(["101"], first, last) == {
        "101": [{"account": "sample", "country": "UK", "currency": "GBP", "spend": 10.0, "leads": 2, "ftd": 1}]}
    query, params = connection.reader.calls[1]
    assert "WHERE `CM_ID` IN (%s)" in query and "GROUP BY `CM_ID`, account, country, currency" in query
    assert params == ("USD", "101", first, last) and connection.closed


def test_browser_filter_uses_feed_only_and_keeps_verified_header():
    playwright = pytest.importorskip("playwright.sync_api")
    web = Path(__file__).resolve().parents[1] / "src/web"
    html = (web / "templates/_buyer_feed.html").read_text(encoding="utf-8")
    js = (web / "static/buyer_feed.js").read_text(encoding="utf-8")
    with playwright.sync_playwright() as worker:
        try:
            browser = worker.chromium.launch(executable_path=os.environ.get("ACL_BROWSER_EXECUTABLE") or None)
        except playwright.Error as exc:
            pytest.skip(f"Chromium unavailable: {exc}")
        with browser:
            page = browser.new_page(viewport={"width": 390, "height": 800})
            calls = []

            def serve(route):
                url = urlsplit(route.request.url)
                if url.path == "/":
                    route.fulfill(content_type="text/html; charset=utf-8", body=(
                        '<span id="work-identity"></span><button id="work-google" hidden></button>' + html +
                        '<script src="/feed.js"></script>'))
                elif url.path == "/feed.js":
                    route.fulfill(content_type="text/javascript; charset=utf-8", body=js)
                else:
                    calls.append((route.request.method, url.path, url.query))
                    route.fulfill(json={"identity": {"email": ADMIN, "role": "admin"}, "from": DAYS[0], "to": DAYS[1],
                                        "buyers": [{"name": "Alice", "email": ALICE}],
                                        "groups": [{"name": "Alice", "mapped": False, "accounts": []}]})

            page.route("https://acm.example/**", serve)
            page.goto("https://acm.example/")
            playwright.expect(page.locator("#work-identity")).to_have_text(ADMIN + " \u00b7 Admin")
            page.locator("#buyer-feed > summary").click()
            playwright.expect(page.locator("#buyer-feed-results")).to_contain_text("BI manager mapping unavailable.")
            page.locator("[name=buyer]").select_option(ALICE)
            page.get_by_role("button", name="Apply").click()
            playwright.expect(page.locator("#buyer-feed-results")).to_contain_text("BI manager mapping unavailable.")
            playwright.expect(page.locator("#work-identity")).to_have_text(ADMIN + " \u00b7 Admin")
            assert all(method == "GET" and path == "/api/buyer-feed" for method, path, _ in calls)
            assert "buyer=alice%40example.com" in calls[-1][2]

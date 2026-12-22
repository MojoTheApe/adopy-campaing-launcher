"""ACL-3173 Task 5: routes, admin list and the page (web mode only)."""
from __future__ import annotations

from uuid import NAMESPACE_URL, uuid5

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.fb_ads_rpa import profile_lease
from src.web import buyer_holds as bh
from src.web import publish_jobs as pj
from src.web import web_child
from src.web.app import app, templates
from src.web.web_child import USER_ENV

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "src" / "web" / "templates" / "report.html"
PARTIAL = ROOT / "src" / "web" / "templates" / "_buyer_hold.html"
PID = str(uuid5(NAMESPACE_URL, "acl3173-test-primary"))
BUYER = "buyer@example.com"
ORIGIN = "https://acl.test"


def client():
    return TestClient(app, base_url="http://127.0.0.1")       # in-process only, no socket


def post(path, body, role="buyer"):
    return client().post(path, json=body, headers={"Origin": "http://127.0.0.1", "x-acl-web-role": role})


@pytest.fixture
def web(monkeypatch):
    monkeypatch.setenv(USER_ENV, BUYER)
    monkeypatch.setattr(pj, "account_profile_key", lambda account: PID if account == "Acc" else "")
    calls = []

    def take(account, *, email, role="", job_id=""):
        calls.append({"account": account, "email": email, "role": role, "job_id": job_id})
        return 200, {"ok": True, "held": True, "hold": {"by": "buyer"},
                     "profile": {"account": account, "profile_id": PID, "folder_id": "folder-1", "workspace": "A"}}

    monkeypatch.setattr(pj, "take_over", take)
    return calls


def put_hold(email=BUYER):
    h = bh.new_hold(profile_key=PID, account="Acc", email=email, role="buyer",
                    profile={"account": "Acc", "profile_id": PID, "folder_id": "folder-1", "workspace": "A"})
    with bh.bypass(), profile_lease.profile_lock(PID):
        bh.put(h)
    return h


@pytest.mark.parametrize("method,path", [("get", "/api/buyer-holds?accounts=Acc"), ("post", "/api/buyer-holds/take"),
                                         ("post", "/api/buyer-holds/return"), ("get", "/api/buyer-holds/all"),
                                         ("post", "/api/buyer-holds/return-any")])
def test_routes_404_on_desktop(monkeypatch, method, path):
    monkeypatch.delenv(USER_ENV, raising=False)
    kw = {"json": {"account": "Acc"}, "headers": {"Origin": "http://127.0.0.1"}} if method == "post" else {}
    assert getattr(client(), method)(path, **kw).status_code == 404


def test_email_and_role_from_the_child_not_from_the_body(web):
    res = post("/api/buyer-holds/take", {"account": "Acc", "job_id": "j1", "email": "evil@example.com",
                                         "role": "admin"})
    assert res.status_code == 200
    assert web == [{"account": "Acc", "email": BUYER, "role": "buyer", "job_id": "j1"}]


def test_take_response_has_copyable_profile_fields(web):
    body = post("/api/buyer-holds/take", {"account": "Acc"}).json()
    assert body["profile"] == {"account": "Acc", "profile_id": PID, "folder_id": "folder-1", "workspace": "A"}


def test_state_of_accounts_held_and_on_server(web):
    res = client().get("/api/buyer-holds?accounts=Acc,Unknown")
    assert res.json()["accounts"] == {"Acc": {"account": "Acc", "known": True, "held": False},
                                      "Unknown": {"account": "Unknown", "known": False, "held": False}}
    put_hold()
    st = client().get("/api/buyer-holds?account=Acc").json()["accounts"]["Acc"]
    assert st["held"] and st["mine"] and st["by"] == "buyer" and st["profile"]["folder_id"] == "folder-1"
    assert BUYER not in json.dumps(st) and st["skips"]["count"] == 0


def test_return_through_the_route(web):
    put_hold()
    assert post("/api/buyer-holds/return", {"account": "Unknown"}).status_code == 404
    res = post("/api/buyer-holds/return", {"account": "Acc"})
    assert res.status_code == 200 and res.json()["held"] is False and bh.get(PID) is None


def test_return_by_another_buyer_refused_through_the_route(web):
    put_hold(email="other@example.com")
    assert post("/api/buyer-holds/return", {"account": "Acc"}).status_code == 403 and bh.get(PID) is not None


def test_admin_routes_refuse_non_admin_and_are_in_the_admin_list(web):
    put_hold(email="other@example.com")
    assert client().get("/api/buyer-holds/all", headers={"x-acl-web-role": "buyer"}).status_code == 403
    assert post("/api/buyer-holds/return-any", {"profile_key": PID}).status_code == 403 and bh.get(PID)
    assert web_child.web_refusal("/api/buyer-holds/all", "GET", "buyer") == (403, web_child.UNSCOPED_WEB_MESSAGE)
    assert web_child.web_refusal("/api/buyer-holds/return-any", "POST", "buyer") == (403, web_child.ADMIN_ONLY_MESSAGE)
    assert web_child.web_refusal("/api/buyer-holds/return-any", "POST", "admin") == (403, web_child.UNSCOPED_WEB_MESSAGE)
    # The inner legacy handler retains its role contract; a real child gateway
    # separately refuses this unbound Web operation for every role below.
    listed = client().get("/api/buyer-holds/all", headers={"x-acl-web-role": "admin"}).json()["holds"]
    assert [h["profile_key"] for h in listed] == [PID] and listed[0]["by"] == "other"
    assert post("/api/buyer-holds/return-any", {"profile_key": "bad"}, role="admin").status_code == 400
    assert post("/api/buyer-holds/return-any", {"profile_key": PID.upper()}, role="admin").status_code == 200
    assert bh.get(PID) is None


def test_legacy_buyer_holds_are_refused_before_the_child_handler(web):
    put_hold()
    secret = "synthetic-gateway-" + "g" * 32
    child = TestClient(web_child.WebChildGuard(app, secret=secret, user=BUYER), base_url="http://127.0.0.1")
    for role in ("buyer", "admin"):
        headers = {"Origin": "http://127.0.0.1", "x-acl-gateway": secret,
                   "x-acl-web-user": BUYER, "x-acl-web-role": role}
        for method, path in (("get", "/api/buyer-holds"), ("get", "/api/buyer-holds/all"),
                             ("post", "/api/buyer-holds/take"), ("post", "/api/buyer-holds/return"),
                             ("post", "/api/buyer-holds/return-any")):
            assert web_child.web_refusal(path, method.upper(), role)[0] == 403
            payload = {"json": {"account": "Acc", "profile_key": PID}} if method == "post" else {}
            denied = getattr(child, method)(path, headers=headers, **payload)
            assert denied.status_code == 403
    assert web == [] and bh.get(PID) is not None


# ── the page ──

def render(monkeypatch, user):
    if user is None:
        monkeypatch.delenv(USER_ENV, raising=False)
    else:
        monkeypatch.setenv(USER_ENV, user)
    return templates.env.from_string(
        '{% if web_storage_ns is defined and web_storage_ns() %}{% include "_buyer_hold.html" %}{% endif %}').render()


def test_partial_only_in_web_mode(monkeypatch):
    assert render(monkeypatch, None) == ""
    html = render(monkeypatch, BUYER)
    assert "data-acl-buyer-hold" in html and "root.aclBuyerHold = {" in html


def test_report_includes_the_partial_only_behind_the_web_check():
    head = REPORT.read_text(encoding="utf-8").split("\n", 4)[2]
    assert '{% if web_storage_ns is defined and web_storage_ns() %}{% include "_buyer_hold.html" %}{% endif %}' in head


@pytest.mark.parametrize("needle", [
    "if (d.profile && window.aclBuyerHold) wrap.appendChild(window.aclBuyerHold.slot(d.name));",       # Home card
    "if (window.aclBuyerHold && a) act.appendChild(window.aclBuyerHold.slot(a));",                     # Home row
    "(bhAcc ? window.aclBuyerHold.slotHtml(bhAcc) : '')",                                             # Pre-flight
    "window.aclBuyerHold.slotHtml(job.account_label, job.job_id || '')",                              # kept window
])
def test_every_place_has_its_slot(needle):
    assert needle in REPORT.read_text(encoding="utf-8")


def test_preflight_slot_sits_next_to_check_with_meta():
    text = REPORT.read_text(encoding="utf-8")
    i = text.index("(bhAcc ? window.aclBuyerHold.slotHtml(bhAcc) : '')")
    assert text.index('class="cbd-pf-check"', i) - i < 200


def test_partial_texts():
    text = PARTIAL.read_text(encoding="utf-8")
    for needle in ("Open on my PC", "Return to server", "'with buyer ' + st.by + ' until ' + st.until", "'on the server'",
                   "data-bh-copy", "Close the profile in your Multilogin first"):
        assert needle in text


# ── the client logic in a real Chromium (no network: every request is answered here) ──

STATE = {"server": {"account": "Acc", "known": True, "held": False}}
TAKEN = {"ok": True, "held": True,
         "hold": {"held": True, "account": "Acc", "by": "buyer", "until": "17:00", "problem": {
             "problem_reason": "Meta asked to confirm", "created": 1, "total": 3, "attempted": 1, "pending": 2}},
         "profile": {"account": "Acc", "profile_id": PID, "folder_id": "folder-1", "workspace": "A"}}


@pytest.fixture
def page(monkeypatch):
    import os

    sync_api = pytest.importorskip("playwright.sync_api")
    script = render(monkeypatch, BUYER)
    answers = {"take": (200, TAKEN), "return": (200, {"ok": True, "held": False})}
    seen = []

    def handle(route):
        url = route.request.url
        if "/api/buyer-holds" not in url:
            return route.fulfill(status=200, content_type="text/html", body=(
                "<!doctype html><html><head><meta charset=\"utf-8\">" + script + "</head><body><div id=home></div></body></html>"))
        seen.append((route.request.method, url.split("/api/buyer-holds", 1)[1], route.request.post_data))
        if route.request.method == "GET":
            return route.fulfill(status=200, content_type="application/json",
                                 body=json.dumps({"accounts": {"Acc": STATE["server"]}}))
        kind = "take" if url.endswith("/take") else "return"
        status, body = answers[kind]
        return route.fulfill(status=status, content_type="application/json", body=json.dumps(body))

    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch(executable_path=os.environ.get("ACL_BROWSER_EXECUTABLE") or None)
        except Exception as exc:  # pragma: no cover
            pytest.skip(f"Chromium is not available: {exc}")
        context = browser.new_context()
        context.route("**/*", handle)
        pg = context.new_page()
        pg.goto(ORIGIN + "/")
        pg.evaluate("document.getElementById('home').appendChild(window.aclBuyerHold.slot('Acc', 'job-1'))")
        pg.wait_for_selector(".acl-bh-slot[data-bh-state]")
        yield pg, answers, seen
        browser.close()


def test_slot_shows_on_server_then_take_shows_the_panel(page):
    pg, _, seen = page
    assert pg.inner_text(".acl-bh-chip") == "on the server"
    pg.click("[data-bh-act=take]")
    pg.wait_for_selector(".acl-bh-panel")
    assert pg.inner_text(".acl-bh-chip") == "with buyer buyer until 17:00"
    panel = pg.inner_text(".acl-bh-panel")
    for needle in (PID, "folder-1", "Meta asked to confirm", "Created 1 of 3"):
        assert needle in panel
    assert pg.locator("[data-bh-copy]").count() == 4
    assert ("POST", "/take", json.dumps({"account": "Acc", "job_id": "job-1"}).replace(" ", "")) in [
        (m, u, (d or "").replace(" ", "")) for m, u, d in seen]
    assert pg.inner_text("[data-bh-act=return]") == "Return to server"


def test_mixed_verified_campaign_outcomes_are_separate_in_handoff(page):
    pg, answers, _ = page
    mixed = json.loads(json.dumps(TAKEN))
    mixed["hold"]["problem"] = {"created": 1, "reused": 1, "failed": 1, "partial": 1, "pending": 1,
                                  "attempted": 4, "total": 5}
    answers["take"] = (200, mixed)
    pg.click("[data-bh-act=take]")
    pg.wait_for_selector(".acl-bh-panel")
    panel = pg.inner_text(".acl-bh-panel")
    assert "Created 1 of 5, reused 1, failed 1, partial 1, pending 1" in panel


def test_legacy_hold_does_not_label_an_unverified_processed_count_as_created(page):
    pg, answers, _ = page
    older = json.loads(json.dumps(TAKEN))
    older["hold"]["problem"] = {"done": 1, "total": 3}
    answers["take"] = (200, older)
    pg.click("[data-bh-act=take]")
    pg.wait_for_selector(".acl-bh-panel")
    panel = pg.inner_text(".acl-bh-panel")
    assert "Verified created count unavailable. Total 3, processed 1" in panel
    assert "Created 1 of 3" not in panel


def test_take_refusal_shows_the_plain_text_and_allows_retry(page):
    pg, answers, _ = page
    answers["take"] = (409, {"ok": False, "code": "busy", "error": "A run is using this account."})
    pg.click("[data-bh-act=take]")
    pg.wait_for_selector(".acl-bh-msg.acl-bh-bad")
    assert pg.inner_text(".acl-bh-msg") == "A run is using this account."
    assert pg.is_enabled("[data-bh-act=take]") and pg.locator(".acl-bh-panel").count() == 0


def test_return_asks_first_and_goes_back_to_on_server(page):
    pg, _, seen = page
    pg.click("[data-bh-act=take]")
    pg.wait_for_selector(".acl-bh-panel")
    pg.evaluate("window.aclConfirm = function () { return Promise.resolve(false); }")
    pg.click("[data-bh-act=return]")
    assert not any(u == "/return" for _, u, _ in seen)
    pg.evaluate("window.aclConfirm = function () { return Promise.resolve(true); }")
    pg.click("[data-bh-act=return]")
    pg.wait_for_function("document.querySelector('.acl-bh-chip').textContent === 'on the server'")
    assert pg.locator(".acl-bh-panel").count() == 0


def test_admin_removes_a_damaged_hold_by_its_id(web):
    bh.root().mkdir(parents=True, exist_ok=True)
    bh._path(PID).write_text("{broken", encoding="utf-8")
    listed = client().get("/api/buyer-holds/all", headers={"x-acl-web-role": "admin"}).json()
    [row] = listed["holds"]
    assert row["damaged"] and row["hold_id"] and listed["problem"] == ""
    assert post("/api/buyer-holds/return-any", {"hold_id": row["hold_id"]}).status_code == 403
    assert post("/api/buyer-holds/return-any", {"hold_id": "x" * 64}, role="admin").status_code == 400
    assert post("/api/buyer-holds/return-any", {"hold_id": row["hold_id"]}, role="admin").status_code == 200
    assert not bh._path(PID).exists()

"""ACL-3246 (T8 of ACL-3163): «Мои байеры» — the picker of a team lead and the admin people table.

The dashboard proxies every call to the hub with the user key; the key never reaches the page. The hub is a fake
that keeps users, roles and watch lists the way the real hub (deploy/acl-hub/src/watch.js, users.js) answers.
"""
from __future__ import annotations

import json
import re
import logging
from urllib.parse import parse_qs, urlparse

import pytest

from src.web import my_buyers as mb

KEY_SECRET = "s3cr3t-sig"


def key_for(email: str) -> str:
    return f"{email}.1999999999.{KEY_SECRET}"


class FakeHub:
    """Hub routes T8 uses: /v1/company-buyers, /v1/my-watch, /api/users, /api/watch, /api/users/role."""

    def __init__(self, me: str):
        self.me = me
        self.users = {
            "admin@example.com": {"name": "Ada Admin", "role": "admin", "disabled": 0, "accounts": 0},
            "lead1@example.com": {"name": "Lena Lead", "role": "team_lead", "disabled": 0, "accounts": 3},
            "lead2@example.com": {"name": "Oleg Lead", "role": "team_lead", "disabled": 0, "accounts": 5},
            "anna@example.com": {"name": "Anna Buyer", "role": "buyer", "disabled": 0, "accounts": 4},
            "vika@example.com": {"name": "Vika Buyer", "role": "buyer", "disabled": 0, "accounts": 2},
            "gena@example.com": {"name": None, "role": "buyer", "disabled": 0, "accounts": 6},
            "gone@example.com": {"name": "Gone Buyer", "role": "buyer", "disabled": 1, "accounts": 1},
        }
        self.watch = {"lead1@example.com": {"anna@example.com", "vika@example.com", "gone@example.com"},
                      "lead2@example.com": {"vika@example.com"}}
        self.calls: list[tuple] = []
        self.down = False
        self.status: dict[str, int] = {}     # "GET /path" -> forced status

    def _actor(self, headers):
        auth = headers.get("Authorization", "")
        if auth != f"Bearer {key_for(self.me)}":
            return None
        return self.me, self.users[self.me]["role"]

    def _list(self, lead):
        return [{"email": e, "name": self.users.get(e, {}).get("name"),
                 "disabled": bool(self.users.get(e, {}).get("disabled", 0)),
                 "manageable": bool(e in self.users and not self.users[e]["disabled"]
                                    and self.users[e]["role"] in ("buyer", "team_lead"))}
                for e in sorted(self.watch.get(lead, set()))]

    def _write(self, lead, body):
        errors, added, removed = [], 0, 0
        for e in body.get("add", []):
            u = self.users.get(e)
            if e == lead:
                errors.append({"email": e, "error": "self"})
            elif not u:
                errors.append({"email": e, "error": "unknown_user"})
            elif u["disabled"]:
                errors.append({"email": e, "error": "disabled"})
            elif e not in self.watch.setdefault(lead, set()):
                self.watch[lead].add(e)
                added += 1
        for e in body.get("remove", []):
            if e in self.watch.get(lead, set()):
                self.watch[lead].discard(e)
                removed += 1
        return 200, {}, {"ok": True, "added": added, "removed": removed, "errors": errors}

    def __call__(self, method, url, headers, body):
        u = urlparse(url)
        data = json.loads(body.decode("utf-8")) if body else None
        self.calls.append((method, u.path, parse_qs(u.query), data))
        if self.down:
            raise OSError("hub unreachable")
        forced = self.status.get(f"{method} {u.path}")
        if forced:
            return forced, {}, {"error": "boom"}
        actor = self._actor(headers)
        if not actor:
            return 401, {}, {"error": "unauthorized"}
        me, role = actor
        path = u.path
        if path == "/v1/company-buyers":
            if role not in ("admin", "team_lead"):
                return 403, {}, {"error": "forbidden"}
            rows = [{"email": e, "name": v["name"]} for e, v in sorted(self.users.items())
                    if not v["disabled"] and v["role"] in ("buyer", "team_lead")]
            return 200, {}, {"buyers": rows}
        if path == "/v1/my-watch":
            if role != "team_lead":
                return 403, {}, {"error": "forbidden"}
            if method == "GET":
                return 200, {"etag": '"w"'}, {"buyers": self._list(me)}
            return self._write(me, data)
        if path == "/api/assignments" and method == "GET":
            email = parse_qs(u.query)["user_email"][0]
            if role != "admin" and (email not in self.watch.get(me, set()) or self.users[email]["disabled"]):
                return 403, {}, {"error": "not_on_your_list"}
            return 200, {}, {"user_email": email, "accounts": [
                {"account_name": "ACC" + str(i), "country": "Germany", "removed_at": None}
                for i in range(self.users[email]["accounts"])]}
        if role != "admin":
            return 403, {}, {"error": "forbidden"}
        if path == "/api/users" and method == "GET":
            return 200, {}, {"users": [{"email": e, "name": v["name"], "role": v["role"], "disabled": v["disabled"],
                                        "active_accounts": v["accounts"]} for e, v in sorted(self.users.items())]}
        if path == "/api/watch":
            lead = parse_qs(u.query).get("lead_email", [""])[0]
            if lead not in self.users:
                return 404, {}, {"error": "unknown user"}
            if method == "GET":
                return 200, {}, {"lead_email": lead, "role": self.users[lead]["role"], "buyers": self._list(lead)}
            if data.get("add") and self.users[lead]["role"] != "team_lead":
                return 400, {}, {"error": "not a team lead"}
            return self._write(lead, data)
        if path == "/api/users/role" and method == "POST":
            if data["email"] not in self.users:
                return 404, {}, {"error": "unknown user"}
            self.users[data["email"]]["role"] = data["role"]
            return 200, {}, {"ok": True}
        return 404, {}, {"error": "not found"}

    def posts(self):
        return [(c[0], c[1], c[2], c[3]) for c in self.calls if c[0] == "POST"]


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    mb.forget_role()
    monkeypatch.setattr(mb.user_accounts, "hub_url", lambda: "https://hub.example.test")
    yield
    mb.forget_role()


def as_user(monkeypatch, email: str) -> FakeHub:
    hub = FakeHub(email)
    monkeypatch.setattr(mb.user_accounts, "load_key", lambda: key_for(email))
    return hub


# -- role and the buyer -------------------------------------------------------

def test_buyer_gets_403_everywhere_and_nothing_is_written(monkeypatch):
    hub = as_user(monkeypatch, "anna@example.com")
    status, data = mb.read_state(http=hub)
    assert status == 403 and data["ok"] is False and data["role"] == "buyer"
    assert mb.write_watch({"add": ["vika@example.com"]}, http=hub)[0] == 403
    assert mb.write_watch({"lead_email": "lead1@example.com", "add": ["vika@example.com"]}, http=hub)[0] == 403
    assert mb.set_role({"email": "vika@example.com", "role": "team_lead"}, http=hub)[0] == 403
    assert hub.posts() == []


def test_not_signed_in_is_quiet_and_calls_nothing(monkeypatch):
    hub = FakeHub("lead1@example.com")
    monkeypatch.setattr(mb.user_accounts, "load_key", lambda: "")
    assert mb.read_state(http=hub) == (200, {"ok": False, "reason": "signed_out"})
    assert mb.write_watch({"add": ["anna@example.com"]}, http=hub)[0] == 403
    assert hub.calls == []


def test_expired_key_reads_as_signed_out(monkeypatch):
    hub = FakeHub("lead1@example.com")
    monkeypatch.setattr(mb.user_accounts, "load_key", lambda: key_for("someone@example.com"))
    status, data = mb.read_state(http=hub)
    assert (status, data["ok"], data["reason"]) == (200, False, "signed_out")


@pytest.mark.parametrize("down", ["raise", "500"])
def test_hub_down_is_said_not_silent(monkeypatch, down):
    hub = as_user(monkeypatch, "lead1@example.com")
    if down == "raise":
        hub.down = True
    else:
        hub.status["GET /v1/company-buyers"] = 500
    status, data = mb.read_state(http=hub)
    assert status == 200 and data["ok"] is False and data["reason"] == "hub_down"
    assert data["message"]


# -- team lead ---------------------------------------------------------------

def test_lead_state_lists_company_and_own_list(monkeypatch):
    hub = as_user(monkeypatch, "lead1@example.com")
    status, data = mb.read_state(http=hub)
    assert status == 200 and data["ok"] and data["role"] == "team_lead"
    emails = [b["email"] for b in data["company"]]
    assert "lead1@example.com" not in emails                       # себя в список не добавить
    assert "gone@example.com" not in emails and "anna@example.com" in emails
    watch = {b["email"]: b for b in data["watch"]}
    assert set(watch) == {"anna@example.com", "vika@example.com", "gone@example.com"}
    assert watch["gone@example.com"]["disabled"] is True
    assert ("GET", "/api/users") not in [(c[0], c[1]) for c in hub.calls]   # лиду список людей не нужен


def test_lead_save_sends_the_body_as_given_and_reports_row_errors(monkeypatch):
    hub = as_user(monkeypatch, "lead1@example.com")
    mb.read_state(http=hub)
    status, data = mb.write_watch({"add": ["gena@example.com", "nobody@example.com"],
                                   "remove": ["vika@example.com"]}, http=hub)
    assert status == 200 and data["ok"]
    assert hub.posts() == [("POST", "/v1/my-watch", {}, {"add": ["gena@example.com", "nobody@example.com"],
                                                          "remove": ["vika@example.com"]})]
    assert data["errors"] == [{"email": "nobody@example.com", "error": "unknown_user",
                               "message": "No such person in the hub."}]
    assert hub.watch["lead1@example.com"] == {"anna@example.com", "gena@example.com", "gone@example.com"}


def test_lead_cannot_edit_another_lead_list_through_the_proxy(monkeypatch):
    hub = as_user(monkeypatch, "lead1@example.com")
    mb.read_state(http=hub)
    status, _data = mb.write_watch({"lead_email": "lead2@example.com", "add": ["anna@example.com"]}, http=hub)
    assert status == 403
    assert hub.posts() == []


@pytest.mark.parametrize("body", [{}, {"add": []}, {"add": "a@example.com"}, {"add": [1]},
                                  {"remove": ["a@example.com"], "extra": 1}, [], None])
def test_bad_watch_body_is_400_and_calls_nothing(monkeypatch, body):
    hub = as_user(monkeypatch, "lead1@example.com")
    mb.read_state(http=hub)
    status, data = mb.write_watch(body, http=hub)
    assert status == 400 and data["ok"] is False and data["error"]
    assert hub.posts() == []


def test_write_without_a_cached_role_asks_the_hub_first(monkeypatch):
    hub = as_user(monkeypatch, "lead1@example.com")
    status, _ = mb.write_watch({"add": ["gena@example.com"]}, http=hub)
    assert status == 200
    assert "gena@example.com" in hub.watch["lead1@example.com"]


def test_role_change_on_the_hub_is_picked_up_after_a_403(monkeypatch):
    hub = as_user(monkeypatch, "lead1@example.com")
    mb.read_state(http=hub)
    hub.users["lead1@example.com"]["role"] = "buyer"       # админ разжаловал, пока страница открыта
    status, data = mb.write_watch({"add": ["gena@example.com"]}, http=hub)
    assert status == 403 and data["ok"] is False
    assert mb.read_state(http=hub)[0] == 403              # роль перечитана, блок пропадает


@pytest.mark.parametrize("down", ["raise", "503"])
def test_lead_save_hub_down_says_so(monkeypatch, down):
    hub = as_user(monkeypatch, "lead1@example.com")
    mb.read_state(http=hub)
    if down == "raise":
        hub.down = True
    else:
        hub.status["POST /v1/my-watch"] = 503
    status, data = mb.write_watch({"add": ["gena@example.com"]}, http=hub)
    assert status == 502 and data["ok"] is False and "hub" in data["error"].lower()


# -- admin -------------------------------------------------------------------

def test_admin_people_table(monkeypatch):
    hub = as_user(monkeypatch, "admin@example.com")
    status, data = mb.read_state(http=hub)
    assert status == 200 and data["ok"] and data["role"] == "admin"
    people = {p["email"]: p for p in data["people"]}
    assert "gone@example.com" not in people                        # отключённых строк нет
    assert set(people) == {"admin@example.com", "lead1@example.com", "lead2@example.com", "anna@example.com",
                           "vika@example.com", "gena@example.com"}
    lead = people["lead1@example.com"]
    assert lead["role"] == "team_lead" and lead["accounts"] == 3
    assert [w["email"] for w in lead["watch"]] == ["anna@example.com", "gone@example.com", "vika@example.com"]
    assert {w["email"]: w["disabled"] for w in lead["watch"]}["gone@example.com"] is True
    assert people["vika@example.com"]["watched_by"] == ["Lena Lead", "Oleg Lead"]
    assert people["anna@example.com"]["watched_by"] == ["Lena Lead"]
    assert people["gena@example.com"]["watched_by"] == [] and people["gena@example.com"]["accounts"] == 6
    assert people["anna@example.com"]["watch"] is None
    cands = [c["email"] for c in data["candidates"]]
    assert "gone@example.com" not in cands and "admin@example.com" not in cands and "anna@example.com" in cands
    # одна выборка людей и по одной на каждого тимлида
    gets = [(c[1], c[2].get("lead_email", [""])[0]) for c in hub.calls if c[0] == "GET"]
    assert gets.count(("/api/users", "")) == 1
    assert sorted(g[1] for g in gets if g[0] == "/api/watch") == ["lead1@example.com", "lead2@example.com"]


def test_admin_one_unreadable_list_stays_on_its_row(monkeypatch):
    hub = as_user(monkeypatch, "admin@example.com")
    real = hub.__call__

    def flaky(method, url, headers, body):
        if "lead_email=lead2" in url:
            return 500, {}, None
        return real(method, url, headers, body)

    status, data = mb.read_state(http=flaky)
    people = {p["email"]: p for p in data["people"]}
    assert status == 200 and data["ok"]
    assert people["lead2@example.com"]["watch"] is None and people["lead2@example.com"]["watch_error"]
    assert people["lead1@example.com"]["watch_error"] == ""
    assert people["vika@example.com"]["watched_by"] == ["Lena Lead"]


def test_admin_edits_a_chosen_lead_list(monkeypatch):
    hub = as_user(monkeypatch, "admin@example.com")
    mb.read_state(http=hub)
    status, data = mb.write_watch({"lead_email": "lead2@example.com", "add": ["anna@example.com", "gone@example.com"],
                                   "remove": ["vika@example.com"]}, http=hub)
    assert status == 200 and data["ok"]
    (method, path, query, body), = hub.posts()
    assert (method, path, query["lead_email"], body) == ("POST", "/api/watch", ["lead2@example.com"],
                                                          {"add": ["anna@example.com", "gone@example.com"],
                                                           "remove": ["vika@example.com"]})
    assert data["errors"] == [{"email": "gone@example.com", "error": "disabled",
                               "message": "Removed from the company."}]
    assert hub.watch["lead2@example.com"] == {"anna@example.com"}


def test_admin_write_needs_lead_email(monkeypatch):
    hub = as_user(monkeypatch, "admin@example.com")
    mb.read_state(http=hub)
    status, data = mb.write_watch({"add": ["anna@example.com"]}, http=hub)
    assert status == 400 and data["ok"] is False
    assert hub.posts() == []


def test_admin_hub_refusal_keeps_its_text(monkeypatch):
    hub = as_user(monkeypatch, "admin@example.com")
    mb.read_state(http=hub)
    status, data = mb.write_watch({"lead_email": "anna@example.com", "add": ["vika@example.com"]}, http=hub)
    assert status == 400 and data["ok"] is False and data["error"] == "not a team lead"


def test_admin_role_change(monkeypatch):
    hub = as_user(monkeypatch, "admin@example.com")
    mb.read_state(http=hub)
    status, data = mb.set_role({"email": "anna@example.com", "role": "team_lead"}, http=hub)
    assert (status, data) == (200, {"ok": True})
    assert hub.posts() == [("POST", "/api/users/role", {}, {"email": "anna@example.com", "role": "team_lead"})]
    people = {p["email"]: p for p in mb.read_state(http=hub)[1]["people"]}
    # теперь тимлид: свой (пустой) список; в чужом списке она остаётся (хаб позволяет следить за тимлидом)
    assert people["anna@example.com"]["watch"] == [] and people["anna@example.com"]["watched_by"] == ["Lena Lead"]


@pytest.mark.parametrize("body", [{"email": "anna@example.com", "role": "admin"},
                                  {"email": "anna@example.com", "role": ""},
                                  {"email": "nope", "role": "buyer"}, {"role": "buyer"}, None])
def test_role_route_accepts_only_lead_or_buyer(monkeypatch, body):
    hub = as_user(monkeypatch, "admin@example.com")
    mb.read_state(http=hub)
    status, data = mb.set_role(body, http=hub)
    assert status == 400 and data["ok"] is False
    assert hub.posts() == []


def test_lead_cannot_change_roles(monkeypatch):
    hub = as_user(monkeypatch, "lead1@example.com")
    mb.read_state(http=hub)
    assert mb.set_role({"email": "anna@example.com", "role": "team_lead"}, http=hub)[0] == 403
    assert hub.posts() == []


# -- the key stays on this machine ------------------------------------------

def test_key_never_in_answers_or_logs(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    for me in ("lead1@example.com", "admin@example.com"):
        mb.forget_role()
        hub = as_user(monkeypatch, me)
        answers = [mb.read_state(http=hub)]
        answers.append(mb.write_watch({"lead_email": "lead1@example.com", "add": ["gena@example.com"]}
                                      if me.startswith("admin") else {"add": ["gena@example.com"]}, http=hub))
        hub.down = True
        answers.append(mb.read_state(http=hub))
        text = json.dumps(answers)
        assert KEY_SECRET not in text and "Bearer" not in text
    assert KEY_SECRET not in caplog.text


# -- routes in the app -------------------------------------------------------

def test_app_routes_proxy_to_the_module(monkeypatch):
    import asyncio

    from src.web import app as web

    hub = as_user(monkeypatch, "lead1@example.com")
    monkeypatch.setattr(mb, "_transport", lambda: hub)

    class Body:
        def __init__(self, data):
            self._d = data

        async def json(self):
            return self._d

    r = asyncio.run(web.api_my_buyers_state())
    assert r.status_code == 200 and json.loads(r.body)["role"] == "team_lead"
    r = asyncio.run(web.api_my_buyers_watch(Body({"add": ["gena@example.com"]})))
    assert r.status_code == 200 and json.loads(r.body)["ok"] is True
    r = asyncio.run(web.api_my_buyers_role(Body({"email": "anna@example.com", "role": "team_lead"})))
    assert r.status_code == 403

    class BadBody:
        async def json(self):
            raise ValueError("not json")

    r = asyncio.run(web.api_my_buyers_watch(BadBody()))
    assert r.status_code == 400


# -- page: node test of the script ------------------------------------------

def _node():
    import os
    import shutil
    from pathlib import Path

    node = shutil.which("node")
    if not node:
        try:
            import playwright

            drv = Path(playwright.__file__).parent / "driver"
            node = next((str(p) for p in (drv / "node.exe", drv / "node") if p.is_file()), None)
        except ImportError:
            node = None
    if not node and os.environ.get("CI"):
        pytest.fail("node is required in CI for the page tests")
    return node


def test_page_script_search_save_diff_row_errors_and_one_reread():
    import subprocess
    from pathlib import Path

    node = _node()
    if not node:
        pytest.skip("node is not installed")
    root = Path(__file__).parent
    js = root.parent / "src" / "web" / "static" / "my_buyers.js"
    out = subprocess.run([node, str(root / "my_buyers_harness.cjs"), str(js)],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and "ok" in out.stdout, out.stdout + out.stderr


# -- page: the real block in a browser, served with the real module and a fake hub ------------------

ROOT_DIR = __import__("pathlib").Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def browser():
    import os

    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as pw:
        b = pw.chromium.launch(executable_path=os.environ.get("ACL_BROWSER_EXECUTABLE") or None)
        yield b
        b.close()


def _block_html() -> str:
    from jinja2 import Environment, FileSystemLoader

    env = Environment(loader=FileSystemLoader(str(ROOT_DIR / "src" / "web" / "templates")), autoescape=True)
    return env.get_template("_my_buyers.html").render()


def _open(browser, hub, width=1280, theme="light", assignments=False, held_state=None):
    """Page with the block, its script and /api/my-buyers/* answered by the real module over `hub`."""
    page_html = ("<!doctype html><html><head><meta charset='utf-8'></head><body>"
                 "<div id='amap-slot'>" + _block_html() + "</div>"
                 "<script>window.__ev=[];['acl:assign-open','acl:watch-changed'].forEach(function(n){"
                 "document.addEventListener(n,function(e){window.__ev.push([n,e.detail]);});});</script>"
                 "</body></html>")
    if assignments:
        from tests.test_lead_assign import _block_html as assignment_block
        page_html = page_html.replace("</body>", assignment_block() + "</body>")
    ctx = browser.new_context(viewport={"width": width, "height": 900}, color_scheme=theme)
    ctx.set_default_timeout(8000)
    p = ctx.new_page()
    errors, seen = [], []
    p.on("pageerror", lambda e: errors.append(str(e)))

    def route(r):
        u = urlparse(r.request.url)
        seen.append((r.request.method, u.path))
        if u.path == "/":
            return r.fulfill(body=page_html, content_type="text/html")
        if assignments and u.path == "/static/lead_assign.js":
            return r.fulfill(path=str(ROOT_DIR / "src/web/static/lead_assign.js"), content_type="application/javascript")
        if u.path.startswith("/api/lead-assign/"):
            from src.web import lead_assign as la
            if u.path.endswith("/state"):
                status, data = la.read_state(http=hub)
            elif u.path.endswith("/accounts"):
                status, data = la.read_accounts(parse_qs(u.query)["user_email"][0], http=hub)
            elif u.path.endswith("/transfer"):
                status, data = la.transfer(json.loads(r.request.post_data), http=hub)
            else:
                return r.fulfill(status=404, body="")
            return r.fulfill(status=status, json=data)
        if u.path == "/static/my_buyers.js":
            return r.fulfill(path=str(ROOT_DIR / "src" / "web" / "static" / "my_buyers.js"),
                             content_type="application/javascript")
        body = json.loads(r.request.post_data) if r.request.post_data else None
        if u.path == "/api/my-buyers/state" and held_state is not None:
            return held_state.append(r)
        if u.path == "/api/my-buyers/state":
            status, data = mb.read_state(http=hub)
        elif u.path == "/api/my-buyers/watch":
            status, data = mb.write_watch(body, http=hub)
        elif u.path == "/api/my-buyers/role":
            status, data = mb.set_role(body, http=hub)
        else:
            return r.fulfill(status=404, body="")
        return r.fulfill(status=status, json=data)

    p.route("**/*", route)
    p.goto("http://acl.test/")
    return ctx, p, errors, seen


def _row(p, email):
    return p.locator(f'[data-mb-person="{email}"]')


@pytest.mark.parametrize("width", [1280, 390])
def test_browser_admin_people_table(browser, monkeypatch, width):
    from playwright.sync_api import expect

    hub = as_user(monkeypatch, "admin@example.com")
    ctx, p, errors, _seen = _open(browser, hub, width=width)
    try:
        expect(p.locator("#mb-root")).to_be_visible()
        p.locator("#mb-root > summary").click()
        expect(p.locator("[data-mb-person]")).to_have_count(6)          # one row per active person
        lead = _row(p, "lead1@example.com")
        expect(lead.locator(".mb-av")).to_have_text("L")
        expect(lead.locator("select")).to_have_value("team_lead")
        expect(lead.locator("[data-mb-chip]")).to_have_count(3)
        expect(lead.locator('[data-mb-chip="gone@example.com"]')).to_have_class(re.compile(r"(^|\s)mb-gone(\s|$)"))
        expect(lead.locator('[data-mb-chip="gone@example.com"]')).to_contain_text("removed from the company")
        expect(lead.locator("[data-mb-add]")).to_have_text("+ buyer")
        expect(lead.locator("[data-mb-accounts]")).to_have_text("3")
        expect(lead.locator("[data-mb-open]")).to_have_text("Open")
        expect(_row(p, "vika@example.com")).to_contain_text("watched by: Lena Lead, Oleg Lead")
        expect(_row(p, "vika@example.com").locator("select")).to_have_value("buyer")
        expect(_row(p, "admin@example.com").locator("select")).to_have_count(0)
        # the same person keeps the same colour after a re-read
        colour = lead.locator(".mb-av").evaluate("e => e.style.background")
        p.evaluate("window.__aclMyBuyers.reread()")
        expect(_row(p, "lead1@example.com").locator(".mb-av")).to_have_attribute("style", re.compile(r"background"))
        assert _row(p, "lead1@example.com").locator(".mb-av").evaluate("e => e.style.background") == colour
        # «Открыть» hands the person to the assign block (T4) by event
        _row(p, "anna@example.com").locator("[data-mb-open]").click()
        assert p.evaluate("window.__ev") == [["acl:assign-open", {"buyer_email": "anna@example.com"}]]
        assert p.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
        assert not errors, errors
    finally:
        ctx.close()


def test_browser_admin_chips_add_remove_and_row_error(browser, monkeypatch):
    from playwright.sync_api import expect

    hub = as_user(monkeypatch, "admin@example.com")
    ctx, p, errors, _seen = _open(browser, hub)
    try:
        p.locator("#mb-root > summary").click()
        # ✕ on a chip removes that buyer from that lead's list
        _row(p, "lead1@example.com").locator('[data-mb-unwatch="vika@example.com"]').click()
        expect(_row(p, "lead1@example.com").locator("[data-mb-chip]")).to_have_count(2)
        assert "vika@example.com" not in hub.watch["lead1@example.com"]
        expect(_row(p, "vika@example.com")).to_contain_text("watched by: Oleg Lead")
        # «+ байер» adds one
        _row(p, "lead2@example.com").locator("[data-mb-add]").click()
        p.locator("#mb-add-pick").select_option("gena@example.com")
        _row(p, "lead2@example.com").locator("[data-mb-add-go]").click()
        expect(_row(p, "lead2@example.com").locator('[data-mb-chip="gena@example.com"]')).to_be_visible()
        assert hub.watch["lead2@example.com"] == {"vika@example.com", "gena@example.com"}
        # the hub refuses a row: the error sits on that lead's row only
        hub.users["anna@example.com"]["disabled"] = 1                  # removed while the page is open
        _row(p, "lead2@example.com").locator("[data-mb-add]").click()
        p.locator("#mb-add-pick").select_option("anna@example.com")
        _row(p, "lead2@example.com").locator("[data-mb-add-go]").click()
        expect(_row(p, "lead2@example.com").locator(".mb-err")).to_contain_text("Removed from the company.")
        expect(p.locator(".mb-err")).to_have_count(1)
        assert "anna@example.com" not in hub.watch["lead2@example.com"]
        changed = [e for e in p.evaluate("window.__ev") if e[0] == "acl:watch-changed"]
        assert [e[1]["lead_email"] for e in changed] == ["lead1@example.com", "lead2@example.com"]
        assert not errors, errors
    finally:
        ctx.close()


def test_browser_admin_role_switches_chips_and_watched_by(browser, monkeypatch):
    from playwright.sync_api import expect

    hub = as_user(monkeypatch, "admin@example.com")
    ctx, p, errors, _seen = _open(browser, hub)
    try:
        p.locator("#mb-root > summary").click()
        _row(p, "gena@example.com").locator("select").select_option("team_lead")
        expect(_row(p, "gena@example.com").locator("[data-mb-add]")).to_be_visible()
        assert hub.users["gena@example.com"]["role"] == "team_lead"
        expect(_row(p, "gena@example.com")).not_to_contain_text("watched by")
        _row(p, "gena@example.com").locator("select").select_option("buyer")
        expect(_row(p, "gena@example.com")).to_contain_text("watched by: nobody")
        assert hub.users["gena@example.com"]["role"] == "buyer"
        # a refused change stays on the row and the select shows the role the hub still has
        hub.status["POST /api/users/role"] = 503
        _row(p, "anna@example.com").locator("select").select_option("team_lead")
        expect(_row(p, "anna@example.com").locator(".mb-err")).to_contain_text("did not save")
        expect(_row(p, "anna@example.com").locator("select")).to_have_value("buyer")
        assert not errors, errors
    finally:
        ctx.close()


def test_browser_lead_picker_and_disabled_buyer(browser, monkeypatch):
    from playwright.sync_api import expect

    hub = as_user(monkeypatch, "lead1@example.com")
    ctx, p, errors, _seen = _open(browser, hub, width=390, theme="dark")
    try:
        p.locator("#mb-root > summary").click()
        expect(p.locator("#mb-title")).to_have_text("My buyers")
        expect(p.locator("#mb-save")).to_be_disabled()
        gone = p.locator('[data-mb-email="gone@example.com"]')
        expect(gone).to_have_class(re.compile(r"(^|\s)mb-gone(\s|$)"))
        expect(gone).to_contain_text("removed from the company")
        gone.locator("[data-mb-remove]").click()
        p.locator("#mb-search").fill("gen")
        expect(p.locator("[data-mb-pick]")).to_have_count(1)
        p.locator('[data-mb-pick="gena@example.com"]').check()
        expect(p.locator("#mb-save")).to_have_text("Save (2)")
        account_button = p.locator('[data-mb-open="gena@example.com"]')
        expect(account_button).to_have_count(0)
        p.locator("#mb-save").click()
        expect(p.locator("#mb-msg")).to_have_text("Saved.")
        assert hub.watch["lead1@example.com"] == {"anna@example.com", "vika@example.com", "gena@example.com"}
        assert hub.posts() == [("POST", "/v1/my-watch", {}, {"add": ["gena@example.com"],
                                                             "remove": ["gone@example.com"]})]
        expect(account_button).to_have_text("Open accounts")
        account_button.click()
        assert p.evaluate("window.__ev").count(["acl:assign-open", {"buyer_email": "gena@example.com"}]) == 1
        p.locator('[data-mb-pick="gena@example.com"]').uncheck()
        p.locator("#mb-save").click()
        expect(account_button).to_have_count(0)
        expect(p.locator("#mb-save")).to_be_disabled()
        assert p.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
        assert not errors, errors
    finally:
        ctx.close()


def test_browser_buyer_has_no_block(browser, monkeypatch):
    from playwright.sync_api import expect

    hub = as_user(monkeypatch, "anna@example.com")
    ctx, p, errors, seen = _open(browser, hub)
    try:
        expect(p.locator("#mb-root")).to_have_count(0)
        assert [s for s in seen if s[1].startswith("/api/")] == [("GET", "/api/my-buyers/state")]
        assert not errors, errors
    finally:
        ctx.close()


def test_home_map_includes_the_block_except_in_a_period_comparison():
    from src.web import app as web
    from tests.test_acl110_missing_rows import fixtures

    _report, amap, compare = fixtures()
    tpl = web.templates.env.get_template("_account_map.html")
    plain = tpl.render(amap=amap, compare=None, mlx={})
    assert plain.count('id="mb-root"') == 1 and 'src="/static/my_buyers.js"' in plain
    assert '<details class="amap-assign mb-root" id="mb-root" hidden>' in plain     # shown only by the script
    # «Campaign managers» stays the last section of Home
    assert plain.index('id="ual-root"') < plain.index('id="mb-root"') < plain.index('id="amap-cm"')
    in_compare = tpl.render(amap=amap, compare=compare, mlx={})
    assert "mb-root" not in in_compare and "my_buyers.js" not in in_compare


# -- review fixes: failures said for what they are --------------------------

def _run(coro):
    """The routes are coroutines; a browser fixture alive in this module owns a loop, so run them in a thread."""
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(1) as ex:
        return ex.submit(asyncio.run, coro).result()


def test_app_routes_answer_403_to_a_buyer(monkeypatch):
    from src.web import app as web

    hub = as_user(monkeypatch, "anna@example.com")
    monkeypatch.setattr(mb, "_transport", lambda: hub)

    class Body:
        def __init__(self, data):
            self._d = data

        async def json(self):
            return self._d

    assert _run(web.api_my_buyers_state()).status_code == 403
    assert _run(web.api_my_buyers_watch(Body({"add": ["vika@example.com"]}))).status_code == 403
    assert _run(web.api_my_buyers_role(Body({"email": "vika@example.com", "role": "team_lead"}))).status_code == 403
    assert hub.posts() == []


@pytest.mark.parametrize("write", ["watch", "role"])
def test_write_with_no_cached_role_and_hub_down_is_not_forbidden(monkeypatch, write):
    hub = as_user(monkeypatch, "admin@example.com")
    hub.down = True                                      # dashboard restarted, hub unreachable
    if write == "watch":
        status, data = mb.write_watch({"lead_email": "lead1@example.com", "add": ["gena@example.com"]}, http=hub)
    else:
        status, data = mb.set_role({"email": "anna@example.com", "role": "team_lead"}, http=hub)
    assert status == 502 and data["ok"] is False and "not answering" in data["error"]
    assert "forbidden" not in data["error"]


def test_signed_out_key_on_writes_and_admin_read(monkeypatch):
    hub = as_user(monkeypatch, "admin@example.com")
    mb.read_state(http=hub)
    hub.me = "other@example.com"                         # the hub no longer accepts this key
    status, data = mb.write_watch({"lead_email": "lead1@example.com", "add": ["gena@example.com"]}, http=hub)
    assert status == 401 and "signed out" in data["error"]
    mb.forget_role()
    status, data = mb.set_role({"email": "anna@example.com", "role": "team_lead"}, http=hub)
    assert status == 401 and "signed out" in data["error"]
    # admin read: /api/users answers 401 after the probe passed
    hub2 = as_user(monkeypatch, "admin@example.com")
    real = hub2.__call__
    monkeypatch.setattr(mb, "_transport", lambda: (lambda m, u, h, b: (401, {}, None) if "/api/users" in u
                                                   else real(m, u, h, b)))
    mb.forget_role()
    status, data = mb.read_state()
    assert (status, data["reason"]) == (200, "signed_out") and "Sign in again" in data["message"]


@pytest.mark.parametrize("hub_status,expect", [(500, (200, "hub_down")), (403, (403, None))])
def test_admin_users_read_failures(monkeypatch, hub_status, expect):
    hub = as_user(monkeypatch, "admin@example.com")
    hub.status["GET /api/users"] = hub_status
    status, data = mb.read_state(http=hub)
    assert status == expect[0]
    if expect[1]:
        assert data["reason"] == expect[1] and data["message"]
    else:
        assert data["ok"] is False and mb._cached(key_for("admin@example.com")) == ""     # role dropped


def test_hub_without_the_watch_route_is_named(monkeypatch):
    hub = as_user(monkeypatch, "lead1@example.com")
    hub.status["GET /v1/my-watch"] = 404
    status, data = mb.read_state(http=hub)
    assert (status, data["reason"]) == (200, "hub_old") and "update" in data["message"]


def test_odd_account_count_does_not_break_the_table(monkeypatch):
    hub = as_user(monkeypatch, "admin@example.com")
    hub.users["anna@example.com"]["accounts"] = "many"
    status, data = mb.read_state(http=hub)
    assert status == 200 and {p["email"]: p["accounts"] for p in data["people"]}["anna@example.com"] == 0


def test_lead_email_is_url_encoded(monkeypatch):
    hub = as_user(monkeypatch, "admin@example.com")
    hub.users["a&b#c@example.com"] = {"name": "Odd Lead", "role": "team_lead", "disabled": 0, "accounts": 0}
    mb.read_state(http=hub)
    assert any(c[1] == "/api/watch" and c[2].get("lead_email") == ["a&b#c@example.com"] for c in hub.calls)
    status, _ = mb.write_watch({"lead_email": "a&b#c@example.com", "add": ["anna@example.com"]}, http=hub)
    assert status == 200 and "anna@example.com" in hub.watch["a&b#c@example.com"]


def test_a_broken_hub_address_is_not_called_hub_down(monkeypatch):
    hub = as_user(monkeypatch, "lead1@example.com")

    def broken():
        raise RuntimeError("hub address setting is broken")

    monkeypatch.setattr(mb.user_accounts, "hub_url", broken)
    with pytest.raises(RuntimeError):
        mb.read_state(http=hub)


def test_browser_first_load_hub_down_shows_why_for_a_known_lead(browser, monkeypatch):
    from playwright.sync_api import expect

    hub = as_user(monkeypatch, "lead1@example.com")
    ctx, p, errors, _seen = _open(browser, hub)
    try:
        expect(p.locator("#mb-root")).to_be_visible()             # a good read: this computer saw a lead
        hub.down = True
        p.reload()
        expect(p.locator("#mb-root")).to_be_visible()
        expect(p.locator("#mb-msg")).to_contain_text("The hub is not answering")
        # a computer that never saw a lead or admin keeps the block hidden
        p.evaluate("localStorage.clear()")
        p.reload()
        expect(p.locator("#mb-root")).to_be_hidden()
        assert not errors, errors
    finally:
        ctx.close()


def test_a_write_403_drops_the_cached_role_and_the_next_call_asks_the_hub_again(monkeypatch):
    hub = as_user(monkeypatch, "lead1@example.com")
    mb.read_state(http=hub)                                   # cached: team_lead
    assert mb._cached(key_for("lead1@example.com")) == "team_lead"
    hub.users["lead1@example.com"]["role"] = "admin"          # promoted while the page is open
    status, _ = mb.write_watch({"add": ["gena@example.com"]}, http=hub)
    assert status == 403                                      # the stale route (/v1/my-watch) is refused
    assert mb._cached(key_for("lead1@example.com")) == ""     # …and the stale role is gone
    hub.calls.clear()
    status, data = mb.write_watch({"lead_email": "lead2@example.com", "add": ["anna@example.com"]}, http=hub)
    assert status == 200 and data["ok"]                       # the next write probes and takes the admin route
    assert [(c[0], c[1]) for c in hub.calls] == [("GET", "/v1/company-buyers"), ("GET", "/v1/my-watch"),
                                                 ("POST", "/api/watch")]
    assert "anna@example.com" in hub.watch["lead2@example.com"]


def test_browser_opening_and_acting_at_once_keeps_the_block_open(browser, monkeypatch):
    """Review R1212B F4: the toggle event that records «open» comes after the click; a redraw in between used to
    close the block again. Open and change a role in the same script turn, with no wait."""
    from playwright.sync_api import expect

    hub = as_user(monkeypatch, "admin@example.com")
    ctx, p, errors, _seen = _open(browser, hub)
    try:
        expect(p.locator("#mb-root")).to_be_visible()
        expect(p.locator('[data-mb-role="gena@example.com"]')).to_have_count(1)
        still_open = p.evaluate("""() => {
            const root = document.getElementById('mb-root');
            root.querySelector('summary').click();                       // opens now; «toggle» fires later
            const sel = document.querySelector('[data-mb-role="gena@example.com"]');
            sel.value = 'team_lead';
            sel.dispatchEvent(new Event('change', { bubbles: true }));    // adminRole → draw() in this same turn
            return root.open;
        }""")
        assert still_open is True
        expect(_row(p, "gena@example.com").locator("[data-mb-add]")).to_be_visible()
        expect(p.locator("#mb-root")).to_have_attribute("open", "")
        # closing and acting at once keeps it closed
        closed = p.evaluate("""() => {
            const root = document.getElementById('mb-root');
            root.querySelector('summary').click();
            window.__aclMyBuyers.reread();
            return root.open;
        }""")
        assert closed is False
        p.wait_for_timeout(300)
        assert p.evaluate("document.getElementById('mb-root').open") is False
        assert not errors, errors
    finally:
        ctx.close()


def _until(p, done):
    """Wait for `done()`; the page's requests reach this process only while Playwright is waiting."""
    for _ in range(800):
        if done():
            return
        p.wait_for_timeout(10)
    raise AssertionError("the expected requests did not arrive")


def test_browser_page_change_during_the_first_read_does_not_read_twice(browser, monkeypatch):
    from playwright.sync_api import expect

    hub = as_user(monkeypatch, "admin@example.com")
    held = []
    ctx, p, errors, _seen = _open(browser, hub, held_state=held)
    try:
        _until(p, lambda: held)
        p.evaluate("document.body.appendChild(document.createElement('div'))")   # another block draws itself
        p.wait_for_timeout(50)
        status, data = mb.read_state(http=hub)
        held[0].fulfill(status=status, json=data)
        expect(p.locator("#mb-root")).to_be_visible()
        p.wait_for_timeout(200)
        assert len(held) == 1
        assert not errors, errors
    finally:
        ctx.close()


@pytest.mark.parametrize("actor", ["admin@example.com", "lead1@example.com"])
def test_assignment_transfer_refreshes_only_affected_buyer_counts(browser, monkeypatch, actor):
    from playwright.sync_api import expect

    class AssignmentHub(FakeHub):
        def __call__(self, method, url, headers, body):
            u = urlparse(url)
            if u.path == "/api/assignments/transfer":
                data = json.loads(body)
                self.users[data["from_email"]]["accounts"] -= 1
                self.users[data["to_email"]]["accounts"] += 1
                self.calls.append((method, u.path, {}, data))
                return 200, {}, {"ok": True}
            return super().__call__(method, url, headers, body)

    hub = AssignmentHub(actor)
    monkeypatch.setattr(mb.user_accounts, "load_key", lambda: key_for(actor))
    monkeypatch.delenv("ACL_HUB_OWNER_KEY", raising=False)
    ctx, p, errors, seen = _open(browser, hub, assignments=True)
    try:
        p.locator("#mb-root > summary").click()
        row_attr = "data-mb-person" if actor.startswith("admin") else "data-mb-email"
        row = lambda email: p.locator(f'[{row_attr}="{email}"]')
        expect(row("anna@example.com").locator("[data-mb-accounts]")).to_have_text("4")
        expect(row("vika@example.com").locator("[data-mb-accounts]")).to_have_text("2")
        if actor.startswith("lead"):
            p.locator('[data-mb-pick="gena@example.com"]').check()
        p.evaluate("window.untouched=document.querySelector('[" + row_attr + "=\"gena@example.com\"]')")
        p.evaluate("document.dispatchEvent(new CustomEvent('acl:assign-open',{detail:{buyer_email:'anna@example.com'}}))")
        account = p.locator('[data-la-account="ACC0"]')
        account.locator('[data-la-transfer]').click()
        before = len(hub.calls)
        account.locator('[data-la-move-to]').select_option("vika@example.com")
        expect(row("anna@example.com").locator("[data-mb-accounts]")).to_have_text("3")
        expect(row("vika@example.com").locator("[data-mb-accounts]")).to_have_text("3")

        def read_emails():
            return [c[2]["user_email"][0] for c in hub.calls[before:] if c[0] == "GET" and c[1] == "/api/assignments"]

        _until(p, lambda: read_emails().count("anna@example.com") >= 2 and "vika@example.com" in read_emails())
        p.wait_for_timeout(100)
        assert p.evaluate("window.untouched === document.querySelector('[" + row_attr + "=\"gena@example.com\"]')")
        reads = read_emails()
        # T4 also refreshes its selected source after the transfer; T8 reads A and B once each.
        assert reads.count("anna@example.com") == 2 and reads.count("vika@example.com") == 1
        assert set(reads) == {"anna@example.com", "vika@example.com"}
        assert not [c for c in seen if c == ("GET", "/api/my-buyers/state")][1:]
        assert p.evaluate("window.__ev.filter(e=>e[0]==='acl:watch-changed').length") == 0
        if actor.startswith("lead"):
            expect(p.locator('[data-mb-pick="gena@example.com"]')).to_be_checked()
        # Duplicate buyer names and events arriving during reads coalesce to one follow-up per buyer.
        held = []
        p.route("**/api/lead-assign/accounts?*", lambda r: held.append(r))
        detail = {"buyer_emails": ["anna@example.com", "anna@example.com", "vika@example.com", "unknown@example.com"]}
        if actor.startswith("lead"):
            detail["buyer_emails"].append("gena@example.com")  # ticked but not saved: never read its accounts
        fire = "d=>document.dispatchEvent(new CustomEvent('acl:assignments-changed',{detail:d}))"
        p.evaluate(fire, detail)
        _until(p, lambda: len(held) >= 2)
        p.wait_for_timeout(100)
        assert len(held) == 2
        p.evaluate(fire, detail)
        p.evaluate(fire, detail)
        for r in list(held):
            r.fulfill(json={"ok": True, "accounts": [{}, {}, {}]})
        _until(p, lambda: len(held) >= 4)
        p.wait_for_timeout(100)
        assert len(held) == 4
        for r in held[2:]:
            r.fulfill(json={"ok": True, "accounts": [{}, {}, {}, {}, {}]})
        expect(row("anna@example.com").locator("[data-mb-accounts]")).to_have_text("5")
        expect(row("vika@example.com").locator("[data-mb-accounts]")).to_have_text("5")
        p.wait_for_function("Object.keys(window.__aclMyBuyers.state.pendingCounts).length === 0")
        assert sorted(parse_qs(urlparse(r.request.url).query)["user_email"][0] for r in held) == [
            "anna@example.com", "anna@example.com", "vika@example.com", "vika@example.com"]
        # A refused scoped read retains the old count and never starts a list/event loop.
        held.clear()
        p.evaluate(fire, {"buyer_emails": ["anna@example.com"]})
        _until(p, lambda: held)
        p.wait_for_timeout(100)
        assert len(held) == 1
        held[0].fulfill(status=403, json={"ok": False, "reason": "not_on_your_list"})
        p.wait_for_function("Object.keys(window.__aclMyBuyers.state.pendingCounts).length === 0")
        expect(row("anna@example.com").locator("[data-mb-accounts]")).to_have_text("5")
        assert len(held) == 1
        assert len([c for c in seen if c == ("GET", "/api/my-buyers/state")]) == 1
        assert p.evaluate("window.__ev.filter(e=>e[0]==='acl:watch-changed').length") == 0
        assert not errors
    finally:
        ctx.close()

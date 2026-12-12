"""ACL-3251 (T4 of ACL-3163): a team lead adds, removes and transfers accounts for watched buyers.

The module talks to a fake hub that behaves like ACL-3242/3247 (canManage, 409 taken / moved). The page tests run
the real block and script in a browser; /api/lead-assign/* are answered by the real module over the same fake hub.
No network: the hub is a Python object, hosts are *.example / *.test, people are example.com.
"""
from __future__ import annotations

import json
import logging
import re
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from src.web import lead_assign as la
from src.web import user_assign as ua

LEAD = "lead@example.com"
X = "buyer.x@example.com"
Y = "buyer.y@example.com"
Z = "buyer.z@example.com"        # on nobody's list of LEAD
GONE = "gone@example.com"
ADMIN = "boss@example.com"
NAMES = {LEAD: "Lead A", X: "Buyer X", Y: "Buyer Y", Z: "Buyer Z", GONE: "Gone", ADMIN: "Boss"}
OWNER_KEY = "owner_" + "k" * 24


def key_for(email: str) -> str:
    return f"{email}.4102444800.{'a' * 64}"


class FakeHub:
    """Enough of the hub: roles, LEAD's list (X, Y, GONE disabled), assignments, canManage, taken/moved."""

    def __init__(self):
        self.roles = {LEAD: "team_lead", X: "buyer", Y: "buyer", Z: "buyer", GONE: "buyer", ADMIN: "admin"}
        self.disabled = {GONE}
        self.watch = {LEAD: [X, Y, GONE]}
        self.active = {"ACC1": X, "ACCZ": Z}       # account → holder
        self.removed = {"OLD1": X}                 # soft-removed rows the hub still lists (removed_at set)
        self.calls: list[tuple] = []
        self.down = False

    def _actor(self, headers):
        auth = headers.get("Authorization", "")
        if auth == f"Bearer {OWNER_KEY}":
            return "owner", "admin"
        m = re.match(r"Bearer (\S+)\.\d+\.a+$", auth)
        if not m or m.group(1) not in self.roles or m.group(1) in self.disabled:
            return "", ""
        return m.group(1), self.roles[m.group(1)]

    def can(self, actor, role, target):
        if role == "admin":
            return True
        if target == actor:
            return True
        return role == "team_lead" and target in self.watch.get(actor, []) and target not in self.disabled

    def __call__(self, method, url, headers, body):
        u = urlparse(url)
        data = json.loads(body) if body else None
        self.calls.append((method, u.path, data))
        if self.down:
            raise OSError("connection refused")
        actor, role = self._actor(headers)
        if not actor:
            return 401, {}, {"error": "unauthorized"}
        if u.path == "/v1/my-watch":
            if role != "team_lead":
                return 403, {}, {"error": "forbidden"}
            return 200, {}, {"buyers": [{"email": e, "name": NAMES[e], "disabled": e in self.disabled,
                                         "manageable": e not in self.disabled} for e in self.watch[actor]]}
        if u.path == "/api/users":
            if role != "admin":
                return 403, {}, {"error": "forbidden"}
            return 200, {}, {"users": [{"email": e, "name": NAMES[e], "role": r, "disabled": e in self.disabled}
                                       for e, r in self.roles.items()]}
        if role not in ("admin", "team_lead"):
            return 403, {}, {"error": "forbidden"}
        if u.path == "/api/assignments" and method == "GET":
            who = parse_qs(u.query)["user_email"][0]
            if not self.can(actor, role, who):
                return 403, {}, {"error": "not_on_your_list"}
            return 200, {}, {"user_email": who, "name": NAMES.get(who), "accounts": [
                {"account_name": a, "country": "Germany", "removed_at": None}
                for a, h in sorted(self.active.items()) if h == who] + [
                {"account_name": a, "country": "Germany", "removed_at": "2026-12-01T00:00:00Z"}
                for a, h in sorted(self.removed.items()) if h == who]}
        if u.path == "/api/assignments" and method == "POST":
            who = data["user_email"]
            if not self.can(actor, role, who):
                return 403, {}, {"error": "not_on_your_list"}
            taken = []
            for r in data["rows"]:
                h = self.active.get(r["account_name"])
                if h and h != who:
                    item = {"account_name": r["account_name"]}
                    if self.can(actor, role, h):
                        item["now_at"] = NAMES[h]
                    taken.append(item)
            if taken:
                return 409, {}, {"error": "taken", **taken[0], "taken": taken}
            for r in data["rows"]:
                self.active[r["account_name"]] = who
            return 200, {}, {"ok": True, "assigned": len(data["rows"])}
        if u.path == "/api/assignments/remove":
            who = data["user_email"]
            if not self.can(actor, role, who):
                return 403, {}, {"error": "not_on_your_list"}
            for n in data["account_names"]:
                if self.active.get(n) == who:
                    del self.active[n]
            return 200, {}, {"ok": True}
        if u.path == "/api/assignments/transfer":
            src, dst = data["from_email"], data["to_email"]
            if not (self.can(actor, role, src) and self.can(actor, role, dst)):
                return 403, {}, {"error": "not_on_your_list"}
            if self.active.get(data["account_name"]) != src:
                h = self.active.get(data["account_name"])
                return 409, {}, {"error": "moved", "now_at": NAMES[h] if h and self.can(actor, role, h) else None}
            self.active[data["account_name"]] = dst
            return 200, {}, {"ok": True, "account_name": data["account_name"], "from_email": src, "to_email": dst}
        return 404, {}, {"error": "not found"}

    def writes(self):
        return [c for c in self.calls if c[0] == "POST"]


MAP = {
    "ACC1": SimpleNamespace(ad_account_id="111", country="Peru", page_id="", page_name="", multilogin_instance="",
                            folder_id="", profile_id="p1"),
    "ACC2": SimpleNamespace(ad_account_id="222", country="Peru", page_id="", page_name="", multilogin_instance="",
                            folder_id="", profile_id="p2"),
    "ACCZ": SimpleNamespace(ad_account_id="333", country="Chile", page_id="", page_name="", multilogin_instance="",
                            folder_id="", profile_id="p3"),
}


def resolver(text: str) -> list[dict]:
    return ua.resolve_lines(ua.parse_lines(text), MAP, (), normalise=lambda s: re.sub(r"\D", "", s))


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(la.user_accounts, "hub_url", lambda: "https://hub.example.test")
    monkeypatch.delenv("ACL_HUB_OWNER_KEY", raising=False)
    monkeypatch.setattr(la.user_accounts, "load_key", lambda: "")


def as_user(monkeypatch, email):
    monkeypatch.setattr(la.user_accounts, "load_key", lambda: key_for(email))
    return FakeHub()


# -- who may do what -----------------------------------------------------------------------------------------------

def test_lead_targets_are_himself_and_active_watched_buyers(monkeypatch):
    hub = as_user(monkeypatch, LEAD)
    status, d = la.read_state(http=hub)
    assert status == 200 and d["role"] == "team_lead" and d["me"] == LEAD and not d["owner"]
    assert [t["email"] for t in d["targets"]] == [LEAD, X, Y]          # GONE (disabled) is not a target
    assert d["targets"][0].get("self") is True
    assert not hub.writes()


def test_buyer_gets_403_on_every_route_and_nothing_is_written(monkeypatch):
    hub = as_user(monkeypatch, X)
    assert la.read_state(http=hub)[0] == 403
    assert la.send({"target": Y, "text": "ACC2"}, resolver, http=hub)[0] == 403
    assert la.remove({"user_email": X, "account_names": ["ACC1"]}, http=hub)[0] == 403
    assert la.transfer({"account_name": "ACC1", "from_email": X, "to_email": Y}, http=hub)[0] == 403
    assert hub.active == {"ACC1": X, "ACCZ": Z}


def test_not_signed_in_is_quiet_and_calls_nothing(monkeypatch):
    hub = FakeHub()
    status, d = la.read_state(http=hub)
    assert (status, d["reason"]) == (200, "signed_out")
    assert hub.calls == []


def test_admin_user_key_and_owner_key_see_everyone(monkeypatch):
    hub = as_user(monkeypatch, ADMIN)
    status, d = la.read_state(http=hub)
    assert d["role"] == "admin" and d["targets"][0]["email"] == ADMIN
    assert {t["email"] for t in d["targets"]} == {LEAD, X, Y, Z, ADMIN}
    monkeypatch.setenv("ACL_HUB_OWNER_KEY", OWNER_KEY)
    hub = FakeHub()
    status, d = la.read_state(http=hub)
    assert d["role"] == "admin" and d["owner"] is True
    assert hub.calls[0][1] == "/api/users"                       # owner key: no my-watch probe
    assert {t["email"] for t in d["targets"]} == {LEAD, X, Y, Z, ADMIN}


def test_owner_key_machine_keeps_the_aclr2900_block_and_routes(monkeypatch):
    """The owner block is still drawn by user_assign_enabled() and its routes are not touched by this change."""
    monkeypatch.setenv("ACL_HUB_OWNER_KEY", OWNER_KEY)
    assert ua.enabled() is True
    monkeypatch.delenv("ACL_HUB_OWNER_KEY")
    assert ua.enabled() is False                                 # a lead machine keeps the local block too
    from src.web import app as web

    paths = {r.path for r in web.app.routes}
    tpl = (ROOT_DIR / "src" / "web" / "templates" / "_account_map.html").read_text(encoding="utf-8")
    assert '{% if user_assign_enabled is defined and user_assign_enabled() %}{% include "_user_assign.html" %}{% endif %}' in tpl
    assert '{% if user_assign_enabled is defined and not user_assign_enabled() %}{% include "_user_assign_local.html" %}' in tpl
    for p in ("/api/user-assign/send", "/api/user-assign/remove", "/api/user-assign/accounts",
              "/api/lead-assign/state", "/api/lead-assign/accounts", "/api/lead-assign/{action}"):
        assert p in paths


# -- add -----------------------------------------------------------------------------------------------------------

def test_lead_assigns_to_a_watched_buyer(monkeypatch):
    hub = as_user(monkeypatch, LEAD)
    status, d = la.send({"target": Y, "text": "ACC2"}, resolver, http=hub)
    assert status == 200 and d["ok"] and d["assigned"] == ["ACC2"] and d["changed"] == [Y]
    assert hub.active["ACC2"] == Y


def test_send_to_a_buyer_off_the_list_is_the_hubs_403_and_writes_nothing(monkeypatch):
    hub = as_user(monkeypatch, LEAD)
    status, d = la.send({"target": Z, "text": "ACC2"}, resolver, http=hub)
    assert d["reason"] == "not_on_your_list" and d["message"] == f"{Z} is no longer on your list."
    assert d["changed"] == [] and "ACC2" not in hub.active
    assert len(hub.writes()) == 1                                 # one try, no retry


def test_taken_on_the_list_offers_a_move_off_the_list_says_another_buyer(monkeypatch):
    hub = as_user(monkeypatch, LEAD)
    status, d = la.send({"target": Y, "text": "ACC1\nACCZ\nACC2"}, resolver, http=hub)
    rows = {r["account_name"]: r for r in d["results"]}
    assert rows["ACC1"]["state"] == "taken" and rows["ACC1"]["now_at"] == "Buyer X"
    assert rows["ACC1"]["from_email"] == X
    assert rows["ACCZ"]["state"] == "taken" and rows["ACCZ"]["now_at"] == "" and rows["ACCZ"]["from_email"] == ""
    assert rows["ACC2"].get("sent") is True and d["assigned"] == ["ACC2"] and d["changed"] == [Y]
    assert hub.active == {"ACC1": X, "ACCZ": Z, "ACC2": Y}       # taken rows untouched
    posts = [c for c in hub.writes() if c[1] == "/api/assignments"]
    assert [[r["account_name"] for r in c[2]["rows"]] for c in posts] == [["ACC1", "ACCZ", "ACC2"], ["ACC2"]]


def test_all_rows_taken_sends_once_and_changes_nothing(monkeypatch):
    hub = as_user(monkeypatch, LEAD)
    status, d = la.send({"target": Y, "text": "ACC1"}, resolver, http=hub)
    assert d["ok"] and d["assigned"] == [] and d["changed"] == []
    assert len([c for c in hub.writes() if c[1] == "/api/assignments"]) == 1


def test_country_prefill_applies_only_to_lines_without_their_own_country(monkeypatch):
    hub = as_user(monkeypatch, LEAD)
    text = "ACC2\nNew One\nNew Two, PE\nACC1, CL"            # ACC1 is Peru in the map, the line says Chile
    status, d = la.send({"target": X, "text": text, "country": "DE"}, resolver, http=hub)
    rows = {r["account_name"]: r["country"] for r in hub.writes()[0][2]["rows"]}
    assert rows == {"ACC2": "Germany", "New One": "Germany", "New Two": "Peru", "ACC1": "Chile"}
    assert [r["input"] for r in d["results"]] == ["ACC2", "New One", "New Two, PE", "ACC1, CL"]


def test_without_prefill_the_map_country_is_kept(monkeypatch):
    hub = as_user(monkeypatch, LEAD)
    la.send({"target": X, "text": "ACC2"}, resolver, http=hub)
    assert hub.writes()[0][2]["rows"][0]["country"] == "Peru"


# -- remove and transfer ---------------------------------------------------------------------------------------------

def test_accounts_and_remove(monkeypatch):
    hub = as_user(monkeypatch, LEAD)
    status, d = la.read_accounts(X, http=hub)
    assert [a["account_name"] for a in d["accounts"]] == ["ACC1"]
    status, d = la.remove({"user_email": X, "account_names": ["ACC1"]}, http=hub)
    assert d["ok"] and d["changed"] == [X] and "ACC1" not in hub.active
    status, d = la.read_accounts(Z, http=hub)
    assert d["reason"] == "not_on_your_list"


def test_transfer_is_one_hub_call(monkeypatch):
    hub = as_user(monkeypatch, LEAD)
    status, d = la.transfer({"account_name": "ACC1", "from_email": X, "to_email": Y}, http=hub)
    assert d["ok"] and d["changed"] == [X, Y] and hub.active["ACC1"] == Y
    assert [c[1] for c in hub.writes()] == ["/api/assignments/transfer"]


def test_transfer_409_moved_is_shown_and_nothing_else_changes(monkeypatch):
    hub = as_user(monkeypatch, LEAD)
    hub.active["ACC1"] = Y
    status, d = la.transfer({"account_name": "ACC1", "from_email": X, "to_email": Y}, http=hub)
    assert d["reason"] == "moved" and d["message"] == "ACC1: already moved to Buyer Y."
    hub.active["ACC1"] = Z
    status, d = la.transfer({"account_name": "ACC1", "from_email": X, "to_email": Y}, http=hub)
    assert d["message"] == "ACC1: already moved to another buyer."
    assert hub.active["ACC1"] == Z and len(hub.writes()) == 2


def test_transfer_off_the_list_is_403_not_on_your_list(monkeypatch):
    hub = as_user(monkeypatch, LEAD)
    status, d = la.transfer({"account_name": "ACC1", "from_email": X, "to_email": Z}, http=hub)
    assert d["reason"] == "not_on_your_list" and hub.active["ACC1"] == X


@pytest.mark.parametrize("body", [{}, {"account_name": "A", "from_email": X, "to_email": X},
                                  {"account_name": "", "from_email": X, "to_email": Y},
                                  {"account_name": "A", "from_email": "nope", "to_email": Y}])
def test_bad_transfer_bodies_are_400_and_call_nothing(monkeypatch, body):
    hub = as_user(monkeypatch, LEAD)
    assert la.transfer(body, http=hub)[0] == 400
    assert hub.calls == []


def test_hub_down_is_said_not_silent(monkeypatch):
    hub = as_user(monkeypatch, LEAD)
    hub.down = True
    for status, d in (la.read_state(http=hub), la.read_accounts(X, http=hub),
                      la.send({"target": X, "text": "ACC2"}, resolver, http=hub),
                      la.transfer({"account_name": "ACC1", "from_email": X, "to_email": Y}, http=hub)):
        assert d["ok"] is False and d["reason"] == "hub_down" and d["message"] == la.HUB_DOWN


def test_key_never_in_answers_or_logs(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    hub = as_user(monkeypatch, LEAD)
    key = key_for(LEAD)
    answers = [la.read_state(http=hub), la.read_accounts(X, http=hub),
               la.send({"target": Y, "text": "ACC1\nACC2"}, resolver, http=hub),
               la.transfer({"account_name": "ACC1", "from_email": X, "to_email": Y}, http=hub),
               la.remove({"user_email": Y, "account_names": ["ACC2"]}, http=hub)]
    hub.down = True
    answers += [la.read_state(http=hub), la.send({"target": Y, "text": "ACC2"}, resolver, http=hub)]
    blob = json.dumps(answers) + caplog.text
    assert key not in blob and "a" * 64 not in blob


# -- dashboard routes ------------------------------------------------------------------------------------------------

def test_app_routes_proxy_to_the_module(monkeypatch):
    import asyncio

    from src.web import app as web

    hub = as_user(monkeypatch, LEAD)
    monkeypatch.setattr(la, "_transport", lambda: hub)
    monkeypatch.setattr(web, "_user_assign_resolve", resolver)

    class Body:
        def __init__(self, data):
            self._d = data

        async def json(self):
            if isinstance(self._d, Exception):
                raise self._d
            return self._d

    def run(coro):
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(1) as pool:                        # a browser test may own this thread's loop
            res = pool.submit(asyncio.run, coro).result()
        return res.status_code, json.loads(res.body)

    assert run(web.api_lead_assign_state())[1]["role"] == "team_lead"
    assert run(web.api_lead_assign_accounts(X))[1]["accounts"][0]["account_name"] == "ACC1"
    assert run(web.api_lead_assign_write("send", Body({"target": Y, "text": "ACC2"})))[1]["assigned"] == ["ACC2"]
    assert run(web.api_lead_assign_write("transfer", Body({"account_name": "ACC1", "from_email": X,
                                                             "to_email": Y})))[1]["ok"]
    assert run(web.api_lead_assign_write("remove", Body({"user_email": Y, "account_names": ["ACC2"]})))[1]["ok"]
    assert run(web.api_lead_assign_write("nope", Body({})))[0] == 404
    assert run(web.api_lead_assign_write("send", Body(ValueError("x"))))[0] == 400


# -- page: the real block in a browser ---------------------------------------------------------------------------------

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
    return env.get_template("_lead_assign.html").render()


def _open(browser, hub, width=1280, abort=()):
    page_html = ("<!doctype html><html><head><meta charset='utf-8'>"
                 "<meta name='viewport' content='width=device-width, initial-scale=1'></head><body>"
                 + _block_html() +
                 "<script>window.__ev=[];['acl:assignments-changed','acl:not-on-your-list'].forEach(function(n){"
                 "document.addEventListener(n,function(e){window.__ev.push([n,e.detail]);});});</script>"
                 "</body></html>")
    ctx = browser.new_context(viewport={"width": width, "height": 900})
    ctx.set_default_timeout(8000)
    p = ctx.new_page()
    errors, seen = [], []
    p.on("pageerror", lambda e: errors.append(str(e)))

    def route(r):
        u = urlparse(r.request.url)
        seen.append((r.request.method, u.path, r.request.post_data))
        if u.path == "/":
            return r.fulfill(body=page_html, content_type="text/html")
        if u.path in abort:
            return r.abort()
        if u.path == "/static/lead_assign.js":
            return r.fulfill(path=str(ROOT_DIR / "src" / "web" / "static" / "lead_assign.js"),
                             content_type="application/javascript")
        body = json.loads(r.request.post_data) if r.request.post_data else None
        if u.path == "/api/lead-assign/state":
            status, data = la.read_state(http=hub)
        elif u.path == "/api/lead-assign/accounts":
            status, data = la.read_accounts(parse_qs(u.query).get("user_email", [""])[0], http=hub)
        elif u.path == "/api/lead-assign/send":
            status, data = la.send(body, resolver, http=hub)
        elif u.path == "/api/lead-assign/remove":
            status, data = la.remove(body, http=hub)
        elif u.path == "/api/lead-assign/transfer":
            status, data = la.transfer(body, http=hub)
        else:
            return r.fulfill(status=404, body="")
        return r.fulfill(status=status, json=data)

    p.route("**/*", route)
    p.goto("http://acl.test/")
    return ctx, p, errors, seen


def _events(p, name):
    return [e[1] for e in p.evaluate("window.__ev") if e[0] == name]


def _assign_open(p, detail):
    p.evaluate("d => document.dispatchEvent(new CustomEvent('acl:assign-open', {detail: d}))", detail)


def test_page_buyer_never_sees_the_block(browser, monkeypatch):
    hub = as_user(monkeypatch, X)
    ctx, p, errors, _seen = _open(browser, hub)
    try:
        p.wait_for_function("window.__aclLeadAssign && window.__aclLeadAssign.state.loaded")
        assert p.locator("#la-root").count() == 0
        _assign_open(p, {"buyer_email": Y})
        assert p.locator("#la-root").count() == 0 and errors == []
    finally:
        ctx.close()


def test_page_assign_open_with_country_locks_target_and_prefills(browser, monkeypatch):
    hub = as_user(monkeypatch, LEAD)
    ctx, p, errors, seen = _open(browser, hub)
    try:
        p.locator("#la-root").wait_for()
        _assign_open(p, {"buyer_email": X, "country": "DE"})
        p.wait_for_function("document.getElementById('la-root').open")
        assert p.locator("#la-target").is_disabled() and p.locator("#la-target").input_value() == X
        assert "DE" in p.locator("#la-country").text_content()
        p.fill("#la-text", "ACC2\nNew Two, PE")
        p.click("#la-send")
        p.wait_for_function("document.getElementById('la-msg').textContent.indexOf('Assigned 2') === 0")
        sent = [json.loads(b) for m, path, b in seen if path == "/api/lead-assign/send"]
        assert sent == [{"target": X, "text": "ACC2\nNew Two, PE", "country": "DE"}]
        rows = {r["account_name"]: r["country"] for r in hub.writes()[0][2]["rows"]}
        assert rows == {"ACC2": "Germany", "New Two": "Peru"}
        assert _events(p, "acl:assignments-changed") == [{"buyer_emails": [X]}]
        assert errors == []
    finally:
        ctx.close()


def test_page_not_on_your_list_shows_the_message_rereads_once_and_does_not_fire_changed(browser, monkeypatch):
    hub = as_user(monkeypatch, LEAD)
    ctx, p, errors, seen = _open(browser, hub)
    try:
        p.locator("#la-root").wait_for()
        _assign_open(p, {"buyer_email": Z, "country": "DE"})     # Z is not on the lead's list
        p.wait_for_function("document.getElementById('la-msg').textContent.indexOf('no longer on your list') > 0")
        states_before = len([s for s in seen if s[1] == "/api/lead-assign/state"])
        p.fill("#la-text", "ACC2")
        p.click("#la-send")
        p.wait_for_function("window.__ev.filter(function(e){return e[0]==='acl:not-on-your-list';}).length >= 2")
        p.wait_for_timeout(200)
        assert p.locator("#la-msg").text_content() == f"{Z} is no longer on your list."
        assert _events(p, "acl:assignments-changed") == []
        assert "ACC2" not in hub.active
        states_after = len([s for s in seen if s[1] == "/api/lead-assign/state"])
        assert states_after - states_before == 1                    # one re-read per refusal, no retry
        assert len([s for s in seen if s[1] == "/api/lead-assign/send"]) == 1
        assert errors == []
    finally:
        ctx.close()


def test_page_open_without_country_lists_accounts_with_remove_and_transfer(browser, monkeypatch):
    hub = as_user(monkeypatch, LEAD)
    ctx, p, errors, seen = _open(browser, hub)
    try:
        p.locator("#la-root").wait_for()
        _assign_open(p, {"buyer_email": X})
        row = p.locator("[data-la-account='ACC1']")
        row.wait_for()
        assert row.locator("[data-la-remove]").count() == 1
        # ACL-1462: screens are in English; the template guard does not read this script, so check the rendered row.
        assert row.locator("[data-la-transfer]").text_content() == "Transfer…"
        assert row.locator("[data-la-remove]").text_content() == "Remove"
        assert not re.search("[\u0400-\u04FF]", p.locator("#la-root").inner_text())
        row.locator("[data-la-transfer]").click()
        row.locator("[data-la-move-to]").select_option(Y)
        p.wait_for_function("document.getElementById('la-msg').textContent.indexOf('Moved ACC1') === 0")
        assert [c[1] for c in hub.writes()] == ["/api/assignments/transfer"]
        assert hub.active["ACC1"] == Y
        assert _events(p, "acl:assignments-changed") == [{"buyer_emails": [X, Y]}]
        p.wait_for_function("!document.querySelector(\"[data-la-account='ACC1']\")")
        assert errors == []
    finally:
        ctx.close()


def test_page_taken_row_moves_here_and_409_moved_stays_on_the_row(browser, monkeypatch):
    hub = as_user(monkeypatch, LEAD)
    hub.active["ACC2"] = X
    ctx, p, errors, _seen = _open(browser, hub)
    try:
        p.locator("#la-root").wait_for()
        p.locator("#la-root summary").click()
        p.select_option("#la-target", Y)
        p.fill("#la-text", "ACC1\nACC2\nACCZ")
        p.click("#la-send")
        p.wait_for_function("document.querySelectorAll('[data-la-take]').length === 2")
        assert "at another buyer" in p.locator("#la-results").text_content()          # ACCZ: Z is not his
        hub.active["ACC2"] = Z                                     # someone else moved ACC2 meanwhile
        p.locator("[data-la-take]").nth(1).click()
        p.wait_for_function("document.getElementById('la-results').textContent.indexOf('already moved') >= 0")
        p.locator("[data-la-take]").nth(0).click()
        p.wait_for_function("document.getElementById('la-results').textContent.indexOf('moved here') >= 0")
        assert hub.active == {"ACC1": Y, "ACC2": Z, "ACCZ": Z}
        assert [c[1] for c in hub.writes()].count("/api/assignments/transfer") == 2
        assert errors == []
    finally:
        ctx.close()


@pytest.mark.parametrize("width", [1280, 390])
def test_page_fits_desktop_and_phone(browser, monkeypatch, width, tmp_path):
    hub = as_user(monkeypatch, LEAD)
    ctx, p, errors, _seen = _open(browser, hub, width=width)
    try:
        p.locator("#la-root").wait_for()
        _assign_open(p, {"buyer_email": X})
        p.locator("[data-la-account='ACC1'] [data-la-transfer]").click()
        p.fill("#la-text", "ACC1\nACCZ")
        p.click("#la-send")
        p.wait_for_function("document.getElementById('la-results').children.length === 2")
        over = p.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
        assert over <= 0, f"horizontal overflow {over}px at {width}"
        p.locator("#la-root").screenshot(path=str(tmp_path / f"lead-assign-{width}.png"))
        assert errors == []
    finally:
        ctx.close()


def test_page_owner_key_open_without_country_lists_anyone_and_transfers_once(browser, monkeypatch):
    """The admin table's «Open» on an owner-key machine: any person, «To…» lists everyone else, one T9 call."""
    monkeypatch.setenv("ACL_HUB_OWNER_KEY", OWNER_KEY)
    hub = FakeHub()
    ctx, p, errors, _seen = _open(browser, hub)
    try:
        p.locator("#la-root").wait_for()
        assert p.locator("#la-title").text_content() == "Accounts of a person"
        _assign_open(p, {"buyer_email": Z})
        row = p.locator("[data-la-account='ACCZ']")
        row.wait_for()
        row.locator("[data-la-transfer]").click()
        opts = row.locator("[data-la-move-to] option").evaluate_all("os => os.map(o => o.value)")
        assert set(opts) == {"", LEAD, X, Y, ADMIN}
        row.locator("[data-la-move-to]").select_option(X)
        p.wait_for_function("document.getElementById('la-msg').textContent.indexOf('Moved ACCZ') === 0")
        assert [c[1] for c in hub.writes()] == ["/api/assignments/transfer"] and hub.active["ACCZ"] == X
        assert _events(p, "acl:assignments-changed") == [{"buyer_emails": [Z, X]}]
        assert errors == []
    finally:
        ctx.close()


def test_page_transfer_409_moved_stays_on_the_account_row(browser, monkeypatch):
    hub = as_user(monkeypatch, LEAD)
    ctx, p, errors, _seen = _open(browser, hub)
    try:
        p.locator("#la-root").wait_for()
        _assign_open(p, {"buyer_email": X})
        row = p.locator("[data-la-account='ACC1']")
        row.wait_for()
        hub.active["ACC1"] = Z                                   # another lead moved it meanwhile
        row.locator("[data-la-transfer]").click()
        row.locator("[data-la-move-to]").select_option(Y)
        p.wait_for_function("document.querySelector(\"[data-la-account='ACC1'] .la-err\")")
        assert row.locator(".la-err").text_content() == "ACC1: already moved to another buyer."
        assert row.locator("button, select").count() == 0          # the row stays, without actions
        assert _events(p, "acl:assignments-changed") == []
        assert [c[1] for c in hub.writes()] == ["/api/assignments/transfer"] and hub.active["ACC1"] == Z
        assert errors == []
    finally:
        ctx.close()


def test_accounts_list_only_active_rows(monkeypatch):
    hub = as_user(monkeypatch, LEAD)
    status, d = la.read_accounts(X, http=hub)
    assert [a["account_name"] for a in d["accounts"]] == ["ACC1"]        # OLD1 has removed_at


class RefusingHub(FakeHub):
    """Answers every assign with 409 taken naming nothing the request sent (a reply the module cannot place)."""

    def __call__(self, method, url, headers, body):
        if method == "POST" and urlparse(url).path == "/api/assignments":
            self.calls.append((method, "/api/assignments", json.loads(body)))
            return 409, {}, {"error": "taken", "taken": []}
        return super().__call__(method, url, headers, body)


def test_unplaceable_409_is_not_a_quiet_success(monkeypatch):
    monkeypatch.setattr(la.user_accounts, "load_key", lambda: key_for(LEAD))
    hub = RefusingHub()
    status, d = la.send({"target": Y, "text": "ACC2"}, resolver, http=hub)
    assert d["ok"] is False and d["reason"] == "taken_race" and d["changed"] == []
    assert len(hub.writes()) == 1                                  # nothing to learn from it: no second call


def test_old_taken_reply_without_a_list_still_marks_the_row(monkeypatch):
    class OldHub(FakeHub):
        def __call__(self, method, url, headers, body):
            status, h, data = super().__call__(method, url, headers, body)
            if status == 409 and data.get("error") == "taken":
                data = {k: v for k, v in data.items() if k != "taken"}
            return status, h, data

    monkeypatch.setattr(la.user_accounts, "load_key", lambda: key_for(LEAD))
    hub = OldHub()
    status, d = la.send({"target": Y, "text": "ACC1\nACC2"}, resolver, http=hub)
    rows = {r["account_name"]: r for r in d["results"]}
    assert rows["ACC1"]["state"] == "taken" and rows["ACC1"]["from_email"] == X and d["assigned"] == ["ACC2"]


def test_admin_user_key_works_on_a_hub_without_lead_lists(monkeypatch):
    class NoWatchHub(FakeHub):
        def __call__(self, method, url, headers, body):
            if urlparse(url).path == "/v1/my-watch":
                self.calls.append((method, "/v1/my-watch", None))
                return 404, {}, {"error": "not found"}
            return super().__call__(method, url, headers, body)

    monkeypatch.setattr(la.user_accounts, "load_key", lambda: key_for(ADMIN))
    status, d = la.read_state(http=NoWatchHub())
    assert d["ok"] and d["role"] == "admin"


def test_owner_key_refused_says_so(monkeypatch):
    monkeypatch.setenv("ACL_HUB_OWNER_KEY", "wrong_" + "k" * 20)
    status, d = la.read_state(http=FakeHub())
    assert d["reason"] == "signed_out" and d["message"] == la.OWNER_REFUSED


def test_app_route_bug_is_logged_500_not_bare(monkeypatch, caplog):
    import asyncio

    from src.web import app as web

    monkeypatch.setattr(la.user_accounts, "load_key", lambda: key_for(LEAD))

    def boom(*a, **k):
        raise KeyError("row")

    monkeypatch.setattr(la, "send", boom)

    class Body:
        async def json(self):
            return {"target": Y, "text": "ACC2"}

    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(1) as pool:                            # a browser test may own this thread's loop
        res = pool.submit(asyncio.run, web.api_lead_assign_write("send", Body())).result()
    assert res.status_code == 500 and json.loads(res.body)["reason"] == "internal"
    assert "ACL-3251: lead assign send failed" in caplog.text


def test_page_assign_open_when_the_hub_is_down_says_why(browser, monkeypatch):
    hub = as_user(monkeypatch, LEAD)
    hub.down = True
    ctx, p, errors, _seen = _open(browser, hub)
    try:
        p.wait_for_function("window.__aclLeadAssign && window.__aclLeadAssign.state.loaded")
        assert p.locator("#la-root").is_hidden()
        _assign_open(p, {"buyer_email": X, "country": "DE"})
        p.wait_for_function("!document.getElementById('la-root').hidden")
        assert p.locator("#la-msg").text_content() == la.HUB_DOWN
        assert errors == []
    finally:
        ctx.close()


def test_page_dashboard_not_answering_shows_a_message_and_frees_the_button(browser, monkeypatch):
    hub = as_user(monkeypatch, LEAD)
    ctx, p, errors, _seen = _open(browser, hub, abort=("/api/lead-assign/remove",))
    try:
        p.locator("#la-root").wait_for()
        _assign_open(p, {"buyer_email": X})
        row = p.locator("[data-la-account='ACC1']")
        row.wait_for()
        row.locator("[data-la-remove]").click()
        p.wait_for_function("document.querySelector(\"[data-la-account='ACC1'] .la-err\")")
        assert row.locator(".la-err").text_content() == "Could not reach this dashboard."
        assert row.locator("[data-la-remove]").is_enabled()
        assert hub.active["ACC1"] == X and _events(p, "acl:assignments-changed") == [] and errors == []
    finally:
        ctx.close()

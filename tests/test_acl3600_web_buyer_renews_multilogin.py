"""ACL-3600: on the Web any active person renews the team's Multilogin sign-in, only into the same workspace.

Every Web person is a separate process with their own settings folder and one shared settings file. Multilogin is
faked at the HTTP level inside each process, so the real sign-in code runs; every login and token here is invented.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os

import httpx
import pytest

from tests.test_acl3591_web_shared_multilogin import (ADMIN, BUYER, LIVE_A, LIVE_B, NEW_A, OLD_A, WS_A, WS_B,
                                                      Person, _env_file, _sha, _slot, _token)

LEAD = "lead.c@example.com"
BUYER2 = "buyer.d@example.com"
ROLES = {ADMIN: "admin", BUYER: "buyer", LEAD: "team_lead", BUYER2: "buyer"}
LOGIN = "invented.login@example.com"
PASSWORD = "invented-Passw0rd-3600"
PASSWORD_HASH = hashlib.md5(PASSWORD.encode()).hexdigest()
OTHER = _token("otherws", "ws-other-test")
NEWER_A = _token("newera", WS_A)
TOKENS = (OLD_A, LIVE_A, NEW_A, NEWER_A, LIVE_B, OTHER)
CHANGE = ("automation_token", "refresh_token", "signin")

CHILD = r"""
import asyncio, hashlib, json, logging, os, sys
sys.path.insert(0, os.getcwd())
from config import paths
paths.load_env()                      # as serve.py does
from src.web.app import app
from src.meta_campaign_agent.multilogin_config import get_multilogin_instance
import httpx, requests

sent, calls, world = [], [], {"workspaces": [], "refused": [], "signin_status": 200}

def sha(value):
    return hashlib.sha256(value.encode()).hexdigest() if value else ""

class Answer:
    def __init__(self, data=None, status=200, message=""):
        self.status_code, self._data, self.text = status, data or {}, message
        self.headers = {"content-type": "application/json"}
    def json(self):
        return {"data": self._data, "status": {"message": self.text}}

def fake_post(url, headers=None, json=None, **kw):
    path = url.split("multilogin.com", 1)[1].split("?")[0]
    calls.append(path)
    if path == "/user/signin":
        if world.get("boom"):
            raise RuntimeError("broken " + json["email"] + " " + json["password"])
        if world["signin_status"] != 200:       # a server that repeats what it was sent
            return Answer(status=world["signin_status"], message="bad " + json["email"] + " " + json["password"])
        return Answer({"token": "session-default", "refresh_token": "refresh"})
    if path == "/user/refresh_token":
        return Answer({"token": "session-" + json["workspace_id"], "refresh_token": "refresh"})
    if path == "/profile/search":
        sent.append(headers["Authorization"].split(" ", 1)[1])
        return Answer({"profiles": [], "total_count": 0})
    raise AssertionError("unexpected call " + path)

def fake_get(url, headers=None, **kw):
    path = url.split("multilogin.com", 1)[1].split("?")[0]
    calls.append(path)
    bearer = headers["Authorization"].split(" ", 1)[1]
    if path == "/user/workspaces":
        return Answer({"workspaces": [{"workspace_id": w["id"], "name": w["name"], "role": "user"}
                                      for w in world["workspaces"]]})
    if path == "/workspace/automation_token":
        if "meanwhile" in world:              # somebody else writes the shared file during the sign-in
            with open(os.environ["ACL_SHARED_ENV"], "w", encoding="utf-8") as stream:
                stream.write(world.pop("meanwhile"))
        wanted = bearer[len("session-"):]
        found = [w for w in world["workspaces"] if w["id"] == wanted] or world["workspaces"][:1]
        if not found[0]["token"]:
            return Answer(status=403, message="Request is not allowed")
        return Answer({"token": found[0]["token"]})
    if path == "/workspace/restrictions":
        return Answer({"automation_available": True})
    if path == "/workspace/folders":
        return Answer(status=401) if sha(bearer) in world["refused"] else Answer({"folders": []})
    raise AssertionError("unexpected call " + path)

requests.get, requests.post = fake_get, fake_post

async def call(method, path, role, body):
    headers = {"x-acl-gateway": os.environ["T_SECRET"], "x-acl-web-user": os.environ["ACL_WEB_USER"],
               "x-acl-web-role": role}
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        kw = {} if body is None else {"json": body}
        r = await client.request(method, path, headers=headers, **kw)
        return {"status": r.status_code, "text": r.text}

for line in sys.stdin:
    cmd = json.loads(line)
    op, out = cmd["op"], {}
    if op == "call":
        out = asyncio.run(call(cmd["method"], cmd["path"], cmd["role"], cmd.get("body")))
    elif op == "world":
        world.update(cmd["world"])
    elif op == "token":                # what a job reads, with no page request in between
        try:
            out = {"sha": sha(get_multilogin_instance(cmd["slot"]).automation_token)}
        except ValueError:
            out = {"sha": ""}
    elif op == "used":
        out = {"sha": [sha(t) for t in sent]}
        sent.clear()
    elif op == "calls":
        out = {"calls": list(calls)}
        calls.clear()
    print("RESULT " + json.dumps(out), flush=True)
"""


class Buyer(Person):
    script = CHILD

    def __init__(self, root, email):
        super().__init__(root, email)
        self.role = ROLES[email]

    def multilogin(self, *workspaces, **world):
        """What this person's login leads to: (workspace id, name, token it issues or "")."""
        self.ask("world", world={"workspaces": [{"id": i, "name": n, "token": t} for i, n, t in workspaces],
                                 "signin_status": 200, **world})

    def renew(self, slot="A", **extra):
        return self.call("POST", "/multilogin-signin",
                         {"email": LOGIN, "password": PASSWORD, "instance": slot, "save_token": True, **extra})

    def calls(self):
        return self.ask("calls")["calls"]

    def states(self):
        status, body = self.call("GET", "/multilogin-token-expiry")
        assert status == 200
        return {s["instance"]: s["state"] for s in body["slots"]}


@pytest.fixture
def web(tmp_path):
    root = tmp_path / "web"
    people = []

    class Web:
        shared = root / "shared" / ".env"

        def person(self, email):
            people.append(Buyer(root, email))
            return people[-1].start()

    yield Web()
    for person in people:
        person.stop()


HOME = (WS_A, "Team", NEW_A)


def _refused(answer):
    status, body = answer
    assert status == 200 and body["ok"] is False and body["error"], (status, body)
    return body["error"]


@pytest.mark.parametrize("who", [BUYER, LEAD])
def test_a_buyer_and_a_team_lead_renew_and_another_running_process_works_with_it(web, who):
    _env_file(web.shared, KEEP_ME="1", **_slot("A", OLD_A, WS_A), **_slot("B", LIVE_B, WS_B))
    other, person = web.person(BUYER2), web.person(who)
    assert other.states() == {"A": "expired", "B": "ok"}
    person.multilogin(HOME)
    status, body = person.renew()
    assert status == 200 and body["ok"] is True and body["token_saved"] is True and body["workspace"] == "Team"
    assert not body["workspaces"] and not body["profiles"] and not body["folders"]
    assert other.token("A") == _sha(NEW_A) and other.token("B") == _sha(LIVE_B)   # no restart, no page load
    other.ask("used")
    other.call("POST", "/multilogin-search", {"search_text": "Doc1", "instance": "A"})
    assert other.ask("used")["sha"] == [_sha(NEW_A)]
    saved = web.shared.read_text(encoding="utf-8")
    assert "KEEP_ME" in saved and 'MULTILOGIN_WORKSPACE_A="Team"' in saved and WS_A in saved
    own = person.config / ".env"
    assert not own.exists() or "MULTILOGIN_" not in own.read_text(encoding="utf-8")
    log = person.log.read_text(encoding="utf-8", errors="replace")
    assert "renewed" in log and who in log and "Team" in log and "T" in log.split(who, 1)[1]


def test_several_workspaces_take_the_saved_one_without_asking(web):
    _env_file(web.shared, **_slot("A", OLD_A, WS_A))
    buyer = web.person(BUYER)
    buyer.multilogin(("ws-other-test", "Mine", OTHER), HOME)
    status, body = buyer.renew()
    assert body["ok"] is True and body["token_saved"] is True and "choose_workspace" not in body, body
    assert buyer.token() == _sha(NEW_A)
    assert "/workspace/restrictions" not in buyer.calls()


@pytest.mark.parametrize("workspaces", [
    [("ws-other-test", "Mine", OTHER)],
    [("ws-other-test", "Mine", OTHER), ("ws-more-test", "More", OTHER)],
    [],                                                   # no list: the default workspace cannot be confirmed
])
def test_another_workspace_is_refused_with_a_reason_and_changes_nothing(web, workspaces):
    _env_file(web.shared, **_slot("A", OLD_A, WS_A))
    buyer, admin = web.person(BUYER), web.person(ADMIN)
    before = web.shared.read_bytes()
    buyer.multilogin(*workspaces)
    error = _refused(buyer.renew())
    assert "workspace" in error.lower() and "Nothing was changed" in error
    assert web.shared.read_bytes() == before
    assert buyer.token() == _sha(OLD_A) and admin.token() == _sha(OLD_A)
    assert "/workspace/automation_token" not in buyer.calls()      # nothing is issued elsewhere


def test_a_token_of_another_workspace_is_refused_whatever_the_list_says(web):
    """The workspace id of the obtained token decides."""
    _env_file(web.shared, **_slot("A", OLD_A, WS_A))
    buyer = web.person(BUYER)
    before = web.shared.read_bytes()
    buyer.multilogin((WS_A, "Team", OTHER))
    assert "different Multilogin workspace" in _refused(buyer.renew())
    assert web.shared.read_bytes() == before


def test_a_changed_workspace_id_or_slot_in_the_request_does_not_get_around(web):
    _env_file(web.shared, **_slot("A", OLD_A, WS_A), **_slot("B", _token("oldb", WS_B, expired=True), WS_B))
    buyer = web.person(BUYER)
    before = web.shared.read_bytes()
    buyer.multilogin(("ws-other-test", "Mine", OTHER))
    for extra in ({"workspace_id": "ws-other-test"}, {"workspace": "ws-other-test"}, {"slot": "B"}):
        _refused(buyer.renew(**extra))
    buyer.multilogin(HOME)
    _refused(buyer.renew(slot="B"))                        # A's login does not renew B
    assert web.shared.read_bytes() == before
    status, body = buyer.renew(workspace_id="ws-other-test")     # ignored: the saved one is used
    assert body["ok"] is True and buyer.token("A") == _sha(NEW_A)


def test_an_admin_change_during_the_sign_in_is_not_overwritten(web):
    _env_file(web.shared, **_slot("A", OLD_A, WS_A))
    buyer = web.person(BUYER)
    for values, said in ((_slot("A", _token("switched", "ws-new-test", expired=True), "ws-new-test"), "workspace"),
                         (_slot("A", NEWER_A, WS_A), "working"),
                         ({}, "admin")):
        _env_file(web.shared, **_slot("A", OLD_A, WS_A))
        then = "".join(f"{k}={json.dumps(v)}\n" for k, v in values.items())
        buyer.multilogin(HOME, meanwhile=then)
        assert said in _refused(buyer.renew())
        assert web.shared.read_text(encoding="utf-8") == then


@pytest.mark.parametrize("saved", [
    {"MULTILOGIN_AUTOMATION_TOKEN_A": OLD_A},
    {"MULTILOGIN_AUTOMATION_TOKEN_A": OLD_A, "MULTILOGIN_WORKSPACE_A": "Team"},
    {},
])
def test_a_connection_without_a_saved_workspace_id_is_for_an_admin(web, saved):
    _env_file(web.shared, KEEP_ME="1", **saved)
    buyer, admin = web.person(BUYER), web.person(ADMIN)
    before = web.shared.read_bytes()
    buyer.multilogin(HOME)
    assert "admin" in _refused(buyer.renew())
    assert web.shared.read_bytes() == before and buyer.calls() == []
    admin.multilogin(HOME)
    assert admin.renew()[1]["token_saved"] is True


@pytest.mark.parametrize("who", [BUYER, LEAD])
def test_a_working_connection_is_not_replaced_by_a_non_admin(web, who):
    _env_file(web.shared, **_slot("A", LIVE_A, WS_A))
    person, admin = web.person(who), web.person(ADMIN)
    before = web.shared.read_bytes()
    person.multilogin(HOME)
    person.call("GET", "/multilogin-token-status?instance=A")
    person.calls()
    assert "working" in _refused(person.renew())
    assert web.shared.read_bytes() == before and person.calls() == []
    admin.multilogin(HOME)
    assert admin.renew()[1]["token_saved"] is True


def test_a_warning_or_a_refused_sign_in_can_be_renewed(web):
    import base64
    import time

    claims = {"workspaceID": WS_A, "exp": int(time.time()) + 1800}
    soon = f"h.{base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip('=')}.s"
    _env_file(web.shared, **_slot("A", soon, WS_A))
    buyer, other = web.person(BUYER), web.person(BUYER2)
    assert buyer.states() == {"A": "warning"}
    buyer.multilogin(HOME)
    assert buyer.renew()[1]["token_saved"] is True

    for person in (buyer, other):                      # Multilogin stops accepting it before its expiry
        person.ask("world", world={"refused": [_sha(NEW_A)]})
        assert person.states() == {"A": "ok"}
        assert person.call("GET", "/multilogin-token-status?instance=A")[1]["alive"] is False
        assert person.states() == {"A": "refused"}
    other.multilogin((WS_A, "Team", NEWER_A))
    assert other.renew()[1]["token_saved"] is True
    assert other.states() == {"A": "ok"} and buyer.states() == {"A": "ok"}


@pytest.mark.parametrize("who", [BUYER, LEAD])
def test_other_multilogin_changes_stay_admin_only(web, who):
    _env_file(web.shared, **_slot("A", OLD_A, WS_A), **_slot("B", NEW_A, WS_A))
    person = web.person(who)
    before = web.shared.read_bytes()
    for path, body in (("/multilogin-save-token", {"token": NEWER_A, "instance": "A"}),
                       ("/multilogin-logout", {"instance": "A"}),
                       ("/multilogin-slots-repair", None)):
        assert person.call("POST", path, body)[0] == 403, path
    person.role = "viewer"
    person.multilogin(HOME)
    assert person.renew()[0] == 403
    assert web.shared.read_bytes() == before


def test_no_login_password_or_token_in_answers_logs_or_errors(web):
    _env_file(web.shared, **_slot("A", OLD_A, WS_A))
    buyer, admin = web.person(BUYER), web.person(ADMIN)
    answers = []
    for world in ({"signin_status": 401}, {"boom": True}):
        buyer.multilogin(HOME, **world)
        answers.append(json.dumps(buyer.renew()[1]))
        buyer.ask("world", world={"boom": False})
    buyer.multilogin((WS_A, "Team", ""))                       # this role cannot issue a token
    answers.append(json.dumps(buyer.renew()[1]))
    buyer.multilogin(("ws-other-test", "Mine", OTHER))
    answers.append(json.dumps(buyer.renew()[1]))
    buyer.multilogin((WS_A, "Team", OTHER))
    answers.append(json.dumps(buyer.renew()[1]))
    buyer.multilogin(HOME)
    answers.append(json.dumps(buyer.renew()[1]))
    email = _token("mail", WS_A)
    claims = json.dumps({"workspaceID": WS_A, "email": LOGIN, "exp": 4000000000})
    import base64
    with_login = f"h.{base64.urlsafe_b64encode(claims.encode()).decode().rstrip('=')}.s"
    _env_file(web.shared, **_slot("A", with_login, WS_A))
    for person in (buyer, admin):
        answers.append(json.dumps(person.call("GET", "/multilogin-token-status?instance=A")[1]))
    shown = "".join(answers)
    for person in (buyer, admin):
        person.stop()
        shown += person.everything_shown()
    for secret in (LOGIN, PASSWORD, PASSWORD_HASH, *[part for t in (*TOKENS, email) for part in t.split(".")]):
        assert secret not in shown
    assert all(json.loads(a)["ok"] in (True, False) for a in answers)


@pytest.mark.parametrize("renews,sees", [(BUYER, BUYER2), (BUYER, ADMIN), (ADMIN, BUYER)])
def test_after_a_renewal_everybody_else_sees_it_working_after_a_refresh(web, renews, sees):
    _env_file(web.shared, **_slot("A", OLD_A, WS_A))
    one, two = web.person(renews), web.person(sees)
    assert two.states() == {"A": "expired"}
    one.multilogin(HOME)
    assert one.renew()[1]["token_saved"] is True
    assert two.states() == {"A": "ok"}
    status, body = two.call("GET", "/multilogin-token-status?instance=A")
    assert body["alive"] is True and body["workspace"] == "Team"


def test_the_desktop_sign_in_has_no_renewal_checks(monkeypatch):
    """Desktop: whoever signs in replaces a working connection, with any workspace, as before."""
    from src.web.app import app
    from src.web.multilogin_auth import SignIn

    monkeypatch.delenv("ACL_WEB_USER", raising=False)
    monkeypatch.setenv("MULTILOGIN_AUTOMATION_TOKEN_A", LIVE_A)
    monkeypatch.setenv("MULTILOGIN_WORKSPACE_ID_A", WS_A)
    monkeypatch.delenv("MULTILOGIN_AUTOMATION_TOKEN_B", raising=False)
    saved = []
    monkeypatch.setattr("src.web.app.update_machine_env", lambda values: saved.append(values))
    monkeypatch.setattr("src.web.app._mlx_search_all", lambda *a: ([{"name": "Doc1"}], ""))
    monkeypatch.setattr("requests.get", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline")))
    asked = {}

    def fake(email, password, **kw):
        asked.update(kw)
        return SignIn(ok=True, bearer="b", automation_token=OTHER, workspace_id="ws-other-test",
                      workspace_name="Mine")
    monkeypatch.setattr("src.web.multilogin_auth.sign_in", fake)

    async def run():
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            return await client.post("/multilogin-signin", json={"email": LOGIN, "password": PASSWORD,
                                                                 "workspace_id": "ws-other-test"})
    body = asyncio.run(run()).json()
    assert body["ok"] is True and body["token_saved"] is True and body["profiles"] == [{"name": "Doc1"}]
    assert asked["workspace_id"] == "ws-other-test" and not asked.get("only_workspace")
    assert saved[0]["MULTILOGIN_AUTOMATION_TOKEN_A"] == OTHER
    assert os.environ["MULTILOGIN_AUTOMATION_TOKEN_A"] == LIVE_A

"""ACL-3591: on the Web an admin's Multilogin connection is the team's connection.

Two Web people are two separate processes with their own settings folders and one shared settings file, as the
gateway starts them. Multilogin itself is faked inside each process; every token here is invented.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SECRET = "gw-secret-" + "m" * 32
ADMIN = "admin.a@example.com"
BUYER = "buyer.b@example.com"


def _token(label: str, workspace: str, *, expired: bool = False) -> str:
    claims = {"workspaceID": workspace, "exp": int(time.time()) + (-600 if expired else 30 * 86400), "jti": label}
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"inventedhead{label}.{body}.inventedsign{label}"


def _sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest() if token else ""


WS_A, WS_B = "ws-inhouse-test", "ws-kld-test"
OLD_A = _token("olda", WS_A, expired=True)
LIVE_A = _token("livea", WS_A)
NEW_A = _token("newa", WS_A)
LIVE_B = _token("liveb", WS_B)
STALE_A = _token("stalea", "ws-stale-test")
ALL_TOKENS = (OLD_A, LIVE_A, NEW_A, LIVE_B, STALE_A)

PERSON = r"""
import asyncio, hashlib, json, os, sys
sys.path.insert(0, os.getcwd())
from config import paths
paths.load_env()                      # as serve.py does
from src.web.app import app
from src.web import app as appmod, multilogin_auth
from src.meta_campaign_agent.multilogin_config import get_multilogin_instance
import httpx, requests

sent, held, signed = [], {}, {}

def sha(value):
    return hashlib.sha256(value.encode()).hexdigest() if value else ""

class Folders:
    status_code = 200
    def json(self):
        return {"data": {"folders": []}}

def fake_get(url, headers=None, **kw):
    sent.append(headers["Authorization"].split(" ", 1)[1])
    return Folders()

def fake_search(transport, headers, text):
    sent.append(headers["Authorization"].split(" ", 1)[1])
    return [], ""

requests.get = fake_get
appmod._mlx_search_all = fake_search
multilogin_auth.sign_in = lambda *a, **k: multilogin_auth.SignIn(
    ok=True, automation_token=signed["token"], bearer=signed["token"],
    workspace_id=signed["workspace"], workspace_name="Team")

def config(slot):
    try:
        return get_multilogin_instance(slot)
    except ValueError:
        return None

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
        signed.update(cmd.get("signin") or {})
        out = asyncio.run(call(cmd["method"], cmd["path"], cmd["role"], cmd.get("body")))
    elif op == "token":                # what a job reads, with no page request in between
        cfg = config(cmd["slot"])
        out = {"sha": sha(cfg.automation_token) if cfg else ""}
    elif op == "hold":                 # an operation that already has its connection
        held[cmd["slot"]] = config(cmd["slot"])
    elif op == "held":
        out = {"sha": sha(held[cmd["slot"]].automation_token)}
    elif op == "used":                 # tokens this process sent to (fake) Multilogin
        out = {"sha": [sha(t) for t in sent]}
        sent.clear()
    elif op == "reload":
        paths.load_env()
    elif op == "break_shared":
        real = paths._atomic_write
        def refuse(target, data):
            if str(target) == os.environ["ACL_SHARED_ENV"]:
                raise PermissionError("write refused")
            return real(target, data)
        paths._atomic_write = refuse
    print("RESULT " + json.dumps(out), flush=True)
"""


class Person:
    script = PERSON

    def __init__(self, root: Path, email: str) -> None:
        self.config = root / "users" / hashlib.sha256(email.encode()).hexdigest()[:16]
        self.config.mkdir(parents=True, exist_ok=True)
        self.shared = root / "shared" / ".env"
        self.email = email
        self.log = root / f"{self.config.name}.log"
        self.output: list[str] = []
        self.proc: subprocess.Popen | None = None
        self.role = "admin" if email == ADMIN else "buyer"

    def start(self) -> "Person":
        env = {k: v for k, v in os.environ.items() if not k.startswith(("ACL_WEB_", "ACL_SLOT_", "MULTILOGIN_"))}
        lad = self.config.parent.parent / "LocalAppData"  # linux-ok: temp LOCALAPPDATA, same on Linux
        lad.mkdir(exist_ok=True)
        env.update({"ACL_CONFIG_DIR": str(self.config), "LOCALAPPDATA": str(lad),  # linux-ok: temp LOCALAPPDATA
                    "ACL_WEB_CHILD_SECRET": SECRET, "T_SECRET": SECRET, "ACL_WEB_USER": self.email,
                    "ACL_SHARED_ENV": str(self.shared), "ACL_AUTO_REFRESH": "0", "PYTHONIOENCODING": "utf-8"})
        with open(self.log, "wb") as err:
            self.proc = subprocess.Popen([sys.executable, "-c", self.script], cwd=str(ROOT), env=env,  # noqa: S603
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err,
                                         text=True, encoding="utf-8")
        return self

    def ask(self, op: str, **cmd) -> dict:
        self.proc.stdin.write(json.dumps({"op": op, **cmd}) + "\n")
        self.proc.stdin.flush()
        while True:
            line = self.proc.stdout.readline()
            assert line, self.log.read_text(encoding="utf-8", errors="replace")[-4000:]
            self.output.append(line)
            if line.startswith("RESULT "):
                return json.loads(line[len("RESULT "):])

    def call(self, method: str, path: str, body: dict | None = None, **extra) -> tuple[int, dict]:
        out = self.ask("call", method=method, path=path, role=self.role, body=body, **extra)
        return out["status"], json.loads(out["text"])

    def sign_in(self, token: str, workspace: str, slot: str = "A") -> tuple[int, dict]:
        return self.call("POST", "/multilogin-signin",
                         {"email": "mlx@example.com", "password": "invented", "instance": slot},
                         signin={"token": token, "workspace": workspace})

    def token(self, slot: str = "A") -> str:
        return self.ask("token", slot=slot)["sha"]

    def searched_with(self, slot: str = "A") -> list[str]:
        self.ask("used")
        self.call("POST", "/multilogin-search", {"search_text": "Doc1", "instance": slot})
        return sorted(set(self.ask("used")["sha"]))

    def banner(self) -> dict[str, str]:
        status, body = self.call("GET", "/multilogin-token-expiry")
        assert status == 200
        return {s["instance"]: s["state"] for s in body["slots"]}

    def everything_shown(self) -> str:
        return "".join(self.output) + self.log.read_text(encoding="utf-8", errors="replace")

    def stop(self) -> None:
        if self.proc is None:
            return
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=60)
        except Exception:
            self.proc.kill()   # only the process started above
            self.proc.wait(timeout=30)


def _env_file(path: Path, **values: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"{k}={json.dumps(v)}\n" for k, v in values.items()), encoding="utf-8")


def _slot(slot: str, token: str, workspace: str) -> dict[str, str]:
    return {f"MULTILOGIN_AUTOMATION_TOKEN_{slot}": token, f"MULTILOGIN_WORKSPACE_{slot}": "Team",
            f"MULTILOGIN_WORKSPACE_ID_{slot}": workspace}


@pytest.fixture
def web(tmp_path):
    root = tmp_path / "web"
    people: list[Person] = []

    class Web:
        shared = root / "shared" / ".env"

        def person(self, email: str) -> Person:
            people.append(Person(root, email))
            return people[-1]

    yield Web()
    for person in people:
        person.stop()


def test_admin_sign_in_reaches_a_running_process_and_clears_its_banner(web):
    _env_file(web.shared, KEEP_ME="1", **_slot("A", OLD_A, WS_A))
    admin, buyer = web.person(ADMIN).start(), web.person(BUYER).start()
    assert buyer.banner() == {"A": "expired"}
    buyer.ask("hold", slot="A")

    status, body = admin.sign_in(NEW_A, WS_A)
    assert status == 200 and body["ok"] is True and body["token_saved"] is True

    assert buyer.token() == _sha(NEW_A)                      # a job, before any page request
    assert buyer.banner() == {"A": "ok"}
    assert buyer.searched_with() == [_sha(NEW_A)]
    assert buyer.ask("held", slot="A")["sha"] == _sha(OLD_A)  # no swap inside a started operation
    saved = web.shared.read_text(encoding="utf-8")
    assert "KEEP_ME" in saved
    if os.name == "nt":  # linux-ok: only protected storage differs; the rest runs everywhere
        assert NEW_A not in saved and "dpapi:v1:" in saved
    own = admin.config / ".env"
    assert not own.exists() or "MULTILOGIN_AUTOMATION_TOKEN_A=\"inv" not in own.read_text(encoding="utf-8")


def test_stale_personal_copy_never_wins(web):
    _env_file(web.shared, **_slot("A", LIVE_A, WS_A))
    buyer = web.person(BUYER)
    _env_file(buyer.config / ".env", OWN_SETTING="1", **_slot("A", STALE_A, "ws-stale-test"),
              **_slot("B", STALE_A, "ws-stale-test"))
    admin = web.person(ADMIN).start()
    buyer.start()
    assert buyer.token("A") == _sha(LIVE_A) and buyer.token("B") == ""
    assert buyer.searched_with() == [_sha(LIVE_A)]
    assert admin.call("POST", "/multilogin-logout", {"instance": "A"})[1]["ok"] is True
    assert buyer.token("A") == ""
    buyer.ask("reload")                                       # a later load_env must not bring it back
    assert buyer.token("A") == "" and buyer.banner() == {}


def test_disconnect_and_repair_reach_the_second_person(web):
    _env_file(web.shared, **_slot("A", LIVE_A, WS_A), **_slot("B", LIVE_B, WS_B))
    admin, buyer = web.person(ADMIN).start(), web.person(BUYER).start()
    assert buyer.banner() == {"A": "ok", "B": "ok"}
    assert admin.call("POST", "/multilogin-logout", {"instance": "B"})[1]["ok"] is True
    assert buyer.token("B") == "" and buyer.token("A") == _sha(LIVE_A)
    assert buyer.banner() == {"A": "ok"}

    _env_file(web.shared, **_slot("A", LIVE_A, WS_A), **_slot("B", NEW_A, WS_A))
    assert buyer.banner() == {"A": "ok", "B": "ok"}
    status, body = admin.call("POST", "/multilogin-slots-repair")
    assert status == 200 and body["repaired"] is True and body["cleared"]
    for slot in body["cleared"]:
        assert buyer.token(slot) == ""
    assert set(buyer.banner()) == {"A", "B"} - set(body["cleared"])


def test_non_admin_cannot_change_the_shared_connection(web):
    _env_file(web.shared, **_slot("A", LIVE_A, WS_A))
    buyer = web.person(BUYER).start()
    before = web.shared.read_bytes()
    answers = [
        buyer.call("POST", "/multilogin-save-token", {"token": NEW_A, "instance": "A"}),
        buyer.call("POST", "/multilogin-logout", {"instance": "A"}),
        buyer.call("POST", "/multilogin-slots-repair"),
    ]
    assert [status for status, _ in answers] == [403] * 3
    assert buyer.sign_in(NEW_A, WS_A)[1]["ok"] is False   # ACL-3600: a working connection is not replaced
    assert web.shared.read_bytes() == before and buyer.token() == _sha(LIVE_A)


def test_failed_shared_write_is_an_error_and_changes_nothing(web):
    _env_file(web.shared, **_slot("A", LIVE_A, WS_A), **_slot("B", NEW_A, WS_A))
    admin, buyer = web.person(ADMIN).start(), web.person(BUYER).start()
    admin.ask("break_shared")
    before = web.shared.read_bytes()
    answers = [
        admin.call("POST", "/multilogin-save-token", {"token": LIVE_B, "instance": "B"}),
        admin.sign_in(LIVE_B, WS_B, slot="B"),
        admin.call("POST", "/multilogin-logout", {"instance": "A"}),
        admin.call("POST", "/multilogin-slots-repair"),
    ]
    for status, body in answers:
        assert body["ok"] is False and body["error"], (status, body)
    assert [status for status, _ in answers][:3] == [500] * 3
    assert web.shared.read_bytes() == before
    for person in (admin, buyer):
        assert person.token("A") == _sha(LIVE_A) and person.token("B") == _sha(NEW_A)


def test_no_token_value_in_responses_or_logs(web):
    _env_file(web.shared, **_slot("A", OLD_A, WS_A))
    buyer = web.person(BUYER)
    _env_file(buyer.config / ".env", **_slot("A", STALE_A, "ws-stale-test"))
    admin = web.person(ADMIN).start()
    buyer.start()
    admin.sign_in(NEW_A, WS_A)
    admin.call("POST", "/multilogin-save-token", {"token": LIVE_B, "instance": "B"})
    admin.call("POST", "/multilogin-signin", {"email": "mlx@example.com", "password": "invented"},
               signin={"token": LIVE_A, "workspace": WS_A})
    buyer.banner()
    buyer.searched_with()
    buyer.call("POST", "/multilogin-logout", {"instance": "A"})
    admin.ask("break_shared")
    admin.call("POST", "/multilogin-save-token", {"token": NEW_A, "instance": "A"})
    admin.call("POST", "/multilogin-logout", {"instance": "A"})
    for person in (admin, buyer):
        person.stop()
        shown = person.everything_shown()
        for token in ALL_TOKENS:
            for part in token.split("."):
                assert part not in shown


def test_desktop_still_uses_its_own_machine_settings(tmp_path, monkeypatch):
    from config import paths

    for key in paths.SHARED_MLX_KEYS:
        monkeypatch.setenv(key, "")     # recorded by monkeypatch, so whatever load_env sets is undone
        monkeypatch.delenv(key)
    monkeypatch.delenv("ACL_WEB_USER", raising=False)
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path / "machine"))
    shared = tmp_path / "shared" / ".env"
    _env_file(shared, **_slot("A", LIVE_B, WS_B))
    monkeypatch.setenv("ACL_SHARED_ENV", str(shared))
    before = shared.read_bytes()
    _env_file(tmp_path / "machine" / ".env", FB_RPA_ENGINE="recorded_flow")

    written = paths.update_machine_env({"MULTILOGIN_AUTOMATION_TOKEN_A": LIVE_A})
    assert Path(written) == tmp_path / "machine" / ".env" and shared.read_bytes() == before
    monkeypatch.delenv("MULTILOGIN_AUTOMATION_TOKEN_A")
    paths.load_env()
    paths.refresh_shared_multilogin()
    assert os.environ["MULTILOGIN_AUTOMATION_TOKEN_A"] == LIVE_A

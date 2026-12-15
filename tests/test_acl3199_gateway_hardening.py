"""ACL-3199: укрепление шлюза веб-режима (N2–N7, N10 ревью R1210K).

Сети нет: JWKS, хаб и дети подставные, ребёнок — ASGI-приложение. Порт открывается только в N3
(настоящий uvicorn координатора мест на свободном loopback-порту, свой PID).
"""
from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from src.web.web_child import WebChildGuard
from src.web_gateway import children as ch
from src.web_gateway.app import SPAWN_WORKERS, create_app
from src.web_gateway.config import CHILD_DENY_PORTS, DEFAULT_GATEWAY_PORT, DEFAULT_SLOT_PORT, GatewayConfig
from src.web_gateway.hub_identity import OUTAGE_REUSE_MAX_S, HubSessions
from src.web_gateway.trust import JWKS_MAX_AGE_S, AccessError, JwksCache
from tests.test_acl3098_children import make
from tests.test_acl3098_gateway_trust import (
    AUD, KEY_A, PUBLIC, TEAM, FakeChildren, FakeHub, FakeJwks, claims, echo_child, jwt_headers,
)

EMAIL = "user.a@example.com"


def gateway(tmp_path, *, kids=None, hub=None, child=None, transport=None):
    (tmp_path / "shared").mkdir(exist_ok=True)
    (tmp_path / "shared" / ".env").write_text("X=1\n", encoding="utf-8")
    cfg = GatewayConfig(web_root=tmp_path, public_host=PUBLIC, team_domain=TEAM, aud=AUD,
                        allowed_email_domains=("example.com",), hub_url="https://hub.invalid")
    child = child or echo_child()
    transport = transport or httpx.ASGITransport(app=child)
    app = create_app(cfg, jwks=JwksCache(TEAM, fetch=FakeJwks()), hub=hub or HubSessions(cfg.hub_url, post=FakeHub()),
                     children=kids or FakeChildren(), version="v-test",
                     client_factory=lambda: httpx.AsyncClient(transport=transport))
    return app, child


# ── N2: живой, но не отвечающий ребёнок перезапускается ─────────────────

def test_alive_child_that_refuses_connections_three_times_is_stopped_and_respawned(tmp_path):
    _, sp, kids, _ = make(tmp_path)
    first = kids.ensure(EMAIL, "key", True)
    proc = sp.calls[0]["proc"]
    for _ in range(ch.UNREACHABLE_RESTART_AFTER - 1):
        kids.mark_unreachable(EMAIL)
    assert proc.terminated is False and first.alive()
    kids.mark_unreachable(EMAIL)
    assert proc.terminated is True and first.proc is None
    again = kids.ensure(EMAIL, "key", False)
    assert len(sp.calls) == 2 and again.alive()


def test_a_successful_answer_resets_the_count(tmp_path):
    _, sp, kids, _ = make(tmp_path)
    kids.ensure(EMAIL, "key", True)
    for _ in range(ch.UNREACHABLE_RESTART_AFTER - 1):
        kids.mark_unreachable(EMAIL)
    kids.mark_reachable(EMAIL)
    for _ in range(ch.UNREACHABLE_RESTART_AFTER - 1):
        kids.mark_unreachable(EMAIL)
    assert sp.calls[0]["proc"].terminated is False


def test_a_broken_answer_is_not_a_connect_error(tmp_path):
    """Оборвался уже начатый ответ (долгая публикация, сеть) — процесс не убиваем."""
    _, sp, kids, _ = make(tmp_path)
    kids.ensure(EMAIL, "key", True)
    for _ in range(ch.UNREACHABLE_RESTART_AFTER + 2):
        kids.mark_unreachable(EMAIL, connect_failed=False)
    assert sp.calls[0]["proc"].terminated is False


@pytest.mark.parametrize("exc,counts", [(httpx.ConnectError, True), (httpx.ConnectTimeout, False),
                                        (httpx.PoolTimeout, False), (httpx.ReadTimeout, False),
                                        (httpx.RemoteProtocolError, False)])
def test_gateway_counts_only_connect_failures(tmp_path, exc, counts):
    seen: list[bool] = []

    class Kids(FakeChildren):
        def mark_unreachable(self, email, *, connect_failed=True, expected_proc=None):
            seen.append(connect_failed)

    def fail(request):
        raise exc("x", request=request)

    app, _ = gateway(tmp_path, kids=Kids(), transport=httpx.MockTransport(fail))
    res = TestClient(app).get("/", headers=jwt_headers(KEY_A.sign(claims())))
    assert res.status_code == 502 and seen == [counts]


# ── N3: умерший координатор мест виден в /health ────────────────────────

def test_health_is_503_when_the_slot_coordinator_is_not_running(tmp_path):
    app, _ = gateway(tmp_path)
    client = TestClient(app)
    assert client.get("/health").status_code == 200          # без проверки — как раньше
    app.state.slots_alive = lambda: True
    assert client.get("/health").json()["ok"] is True
    app.state.slots_alive = lambda: False
    res = client.get("/health")
    assert res.status_code == 503 and res.json()["ok"] is False
    assert "slot coordinator" in res.json()["error"]


def test_slots_alive_check_follows_the_real_server_thread():
    import serve_gateway

    class Server:
        started = False
        should_exit = False

        def run(self):
            self.started = True
            while not self.should_exit:
                time.sleep(0.01)

    server = Server()
    assert serve_gateway.start_slots_server(server, timeout_s=5) is True
    alive = serve_gateway.slots_alive_check(server)
    assert alive() is True
    server.should_exit = True
    server.acl_thread.join(timeout=5)
    assert alive() is False
    assert serve_gateway.slots_alive_check(object())() is False   # нет потока — не жив


def test_slots_alive_check_sees_a_thread_that_died_on_its_own():
    """Поток упал сам (исключение), а `should_exit` никто не ставил — всё равно «не жив»."""
    import serve_gateway

    class Crashing:
        started = False
        should_exit = False

        def run(self):
            self.started = True
            time.sleep(0.2)
            raise RuntimeError("slot server crashed")

    server = Crashing()
    assert serve_gateway.start_slots_server(server, timeout_s=5) is True
    alive = serve_gateway.slots_alive_check(server)
    server.acl_thread.join(timeout=5)
    assert server.should_exit is False and alive() is False


# ── N4: запуски в своём пуле; сбой хаба ─────────────────────────────────

def test_spawns_never_block_requests_for_a_running_child(tmp_path):
    release = threading.Event()
    started = threading.Semaphore(0)
    running = ch.Child(email="user.b@example.com", config_dir=Path("unused"), port=9402, secret="s" * 40)

    class Proc:
        def poll(self):
            return None

    running.proc = Proc()
    running.ready = True
    threads: dict[str, set[str]] = {"spawn": set(), "running": set()}

    class Kids(FakeChildren):
        def get(self, email):
            return running if email == running.email else None

        def ensure(self, email, key, fresh):
            name = threading.current_thread().name
            if email == running.email:
                threads["running"].add(name)
                return running
            threads["spawn"].add(name)
            started.release()
            release.wait(10)                     # «запуск» висит
            return super().ensure(email, key, fresh)

    app, child = gateway(tmp_path, kids=Kids())

    async def scenario():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=f"https://{PUBLIC}") as c:
            slow = [asyncio.create_task(c.get("/", headers=jwt_headers(KEY_A.sign(claims(
                email=f"user.{i}@example.com", sub=f"s{i}")))))
                    for i in range(SPAWN_WORKERS + 30)]
            for _ in range(SPAWN_WORKERS):
                await asyncio.to_thread(started.acquire, True, 10)
            t0 = time.monotonic()
            fast = await asyncio.wait_for(c.get("/", headers=jwt_headers(KEY_A.sign(claims(
                email="user.b@example.com", sub="sb")))), timeout=10)
            took = time.monotonic() - t0
            release.set()
            await asyncio.gather(*slow)
            return fast.status_code, took

    status, took = asyncio.run(scenario())
    assert status == 200 and took < 5
    assert threads["spawn"] and all(n.startswith("acl-spawn") for n in threads["spawn"])
    assert len(threads["spawn"]) <= SPAWN_WORKERS
    assert threads["running"] and not any(n.startswith("acl-spawn") for n in threads["running"])


class OutageHub(FakeHub):
    def __init__(self) -> None:
        super().__init__()
        self.answer: tuple[int, dict] | None = None

    def __call__(self, url, body):
        if self.answer is not None:
            self.calls += 1
            return self.answer
        return super().__call__(url, body)


def test_hub_outage_reuses_the_last_identity_for_a_new_valid_jwt():
    clock = {"t": 1000.0}
    post = OutageHub()
    hub = HubSessions("https://hub.invalid", post=post, clock=lambda: clock["t"])
    first, fresh = hub.resolve(KEY_A.sign(claims(sub="t1")), EMAIL, time.time() + 600)
    assert fresh is True
    clock["t"] += 3600                                    # кэш по JWT давно истёк, Access выдал новый JWT
    for down in ("raise", (502, {}), (504, None)):
        post.down = down == "raise"
        post.answer = None if down == "raise" else down
        ident, fresh = hub.resolve(KEY_A.sign(claims(sub="t2")), EMAIL, time.time() + 600)
        assert ident == first and fresh is False


def test_hub_outage_without_a_previous_identity_is_503():
    post = OutageHub()
    post.down = True
    hub = HubSessions("https://hub.invalid", post=post)
    with pytest.raises(AccessError) as err:
        hub.resolve(KEY_A.sign(claims()), EMAIL, time.time() + 600)
    assert err.value.status == 503


def test_hub_refusal_is_never_overridden_and_forgets_the_last_identity():
    post = OutageHub()
    hub = HubSessions("https://hub.invalid", post=post)
    hub.resolve(KEY_A.sign(claims(sub="t1")), EMAIL, time.time() + 600)
    post.answer = (403, {"error": "disabled"})
    with pytest.raises(AccessError) as err:
        hub.resolve(KEY_A.sign(claims(sub="t2")), EMAIL, time.time() + 600)
    assert err.value.status == 403
    post.answer = None
    post.down = True
    with pytest.raises(AccessError) as err:           # отключённый не вернётся через сбой хаба
        hub.resolve(KEY_A.sign(claims(sub="t3")), EMAIL, time.time() + 600)
    assert err.value.status == 503


def test_hub_outage_does_not_reuse_an_expired_key_or_another_users_identity():
    clock = {"t": 1000.0}
    post = OutageHub()
    hub = HubSessions("https://hub.invalid", post=post, clock=lambda: clock["t"])
    post.answer = (200, {"key": "k", "email": EMAIL, "role": "admin", "expires_at": "1970-01-01T01:00:00Z"})
    hub.resolve(KEY_A.sign(claims(sub="t1")), EMAIL, time.time() + 600)
    post.answer = (503, {})
    clock["t"] = 3600.0 + 1                              # срок ключа прошёл
    with pytest.raises(AccessError):
        hub.resolve(KEY_A.sign(claims(sub="t2")), EMAIL, time.time() + 600)
    with pytest.raises(AccessError):
        hub.resolve(KEY_A.sign(claims(sub="t3", email="user.b@example.com")), "user.b@example.com",
                    time.time() + 600)


def test_hub_outage_reuse_without_key_expiry_is_bounded():
    clock = {"t": 1000.0}
    post = OutageHub()
    hub = HubSessions("https://hub.invalid", post=post, clock=lambda: clock["t"])
    post.answer = (200, {"key": "k", "email": EMAIL, "role": "buyer"})
    hub.resolve(KEY_A.sign(claims(sub="t1")), EMAIL, time.time() + 600)
    post.answer = (502, {})
    clock["t"] += OUTAGE_REUSE_MAX_S - 1
    assert hub.resolve(KEY_A.sign(claims(sub="t2")), EMAIL, time.time() + 600)[1] is False
    clock["t"] += 2
    with pytest.raises(AccessError):
        hub.resolve(KEY_A.sign(claims(sub="t3")), EMAIL, time.time() + 600)


# ── N5: путь как пришёл ─────────────────────────────────────────────────

@pytest.mark.parametrize("raw", ["/a%3Fb%23c", "/files/x%2Fy", "/q%20space/%25lit"])
def test_proxy_forwards_the_raw_path(tmp_path, raw):
    got: list[bytes] = []

    async def child(scope, receive, send):
        got.append(scope["raw_path"])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    app, _ = gateway(tmp_path, transport=httpx.ASGITransport(app=child))
    res = TestClient(app).get(raw + "?k=v%26w", headers=jwt_headers(KEY_A.sign(claims())))
    assert res.status_code == 200
    assert got == [raw.encode()]


def test_child_path_falls_back_to_an_encoded_path_without_raw_path():
    from starlette.requests import Request as StarletteRequest

    from src.web_gateway.proxy import child_path

    req = StarletteRequest({"type": "http", "method": "GET", "path": "/a b/" + chr(0xFC), "query_string": b"", "headers": []})
    assert child_path(req) == "/a%20b/%C3%BC"


# ── N6: предельный возраст ключей Access ────────────────────────────────

def test_cached_keys_older_than_the_max_age_give_503_then_recover():
    clock = {"t": 0.0}
    fetch = FakeJwks()
    cache = JwksCache(TEAM, fetch=fetch, clock=lambda: clock["t"])
    assert cache.key("kid-a") is not None
    fetch.down = True
    clock["t"] = JWKS_MAX_AGE_S - 60
    assert cache.key("kid-a") is not None                  # ещё в пределах суток
    clock["t"] = JWKS_MAX_AGE_S + 60
    with pytest.raises(AccessError) as err:
        cache.key("kid-a")
    assert err.value.status == 503
    fetch.down = False
    clock["t"] += 31                                        # окно повтора после неудачи
    assert cache.key("kid-a") is not None


# ── N7: websocket без секрета закрывается ───────────────────────────────

def _ws(headers):
    reached: list[str] = []

    async def inner(scope, receive, send):
        reached.append(scope["type"])
        await send({"type": "websocket.accept"})

    guard = WebChildGuard(inner, secret="s" * 40, user=EMAIL)
    sent: list[dict] = []

    async def receive():
        return {"type": "websocket.connect"}

    async def send(msg):
        sent.append(msg)

    scope = {"type": "websocket", "path": "/ws", "raw_path": b"/ws", "query_string": b"", "scheme": "ws",
             "headers": [(k.encode(), v.encode()) for k, v in headers.items()], "server": ("127.0.0.1", 9401),
             "client": ("127.0.0.1", 5000), "root_path": "", "subprotocols": []}
    asyncio.run(guard(scope, receive, send))
    return sent, reached


@pytest.mark.parametrize("headers", [{}, {"x-acl-web-user": EMAIL}, {"x-acl-gateway": "s" * 40},
                                     {"x-acl-gateway": "x" * 40, "x-acl-web-user": EMAIL},
                                     {"x-acl-gateway": "s" * 40, "x-acl-web-user": "user.b@example.com"}])
def test_websocket_without_secret_and_user_is_closed(headers):
    sent, reached = _ws(headers)
    assert reached == [] and sent == [{"type": "websocket.close", "code": 1008}]


def test_websocket_from_the_gateway_passes():
    sent, reached = _ws({"x-acl-gateway": "s" * 40, "x-acl-web-user": EMAIL})
    assert reached == ["websocket"] and sent == [{"type": "websocket.accept"}]


# ── N10: порт шлюза никогда не достаётся ребёнку ────────────────────────

def test_default_gateway_and_slot_ports_are_always_denied_to_children(tmp_path):
    assert {DEFAULT_GATEWAY_PORT, DEFAULT_SLOT_PORT} <= CHILD_DENY_PORTS
    cfg = GatewayConfig(web_root=tmp_path, gateway_port=9500, slot_port=9501, child_ports=(9399, 9452))
    picked = []
    taken: set[int] = set()
    while (port := ch.pick_port(cfg, taken, is_free=lambda p: True)) is not None:
        picked.append(port)
        taken.add(port)
    assert DEFAULT_GATEWAY_PORT not in picked and DEFAULT_SLOT_PORT not in picked
    assert 9399 in picked and 9401 in picked and 9452 in picked


# ── ревью агента: проводка в настоящих точках входа ─────────────────────

MAIN_SCRIPT = r"""  # linux-ok: temp LOCALAPPDATA, same on Linux
import json, os, sys, threading, time
from pathlib import Path
sys.path.insert(0, os.getcwd())
import uvicorn
from fastapi.testclient import TestClient
import serve_gateway
ran = {}

def fake_start(server, **kw):
    t = threading.Thread(target=time.sleep, args=(30,), daemon=True)
    if os.environ["SLOTS_THREAD"] == "alive":
        t.start()
    server.acl_thread = t       # "dead": never started, as a thread that has already exited
    return True

def fake_run(app, **kw):
    ran["health"] = TestClient(app).get("/health").status_code

uvicorn.run = fake_run
serve_gateway.start_slots_server = fake_start
code = serve_gateway.main(["--web-root", str(Path(os.environ["LOCALAPPDATA"]) / "ACL-Web")])
Path(os.environ["RESULT_FILE"]).write_text(json.dumps({"code": code, **ran}), encoding="utf-8")
"""


@pytest.mark.parametrize("thread,status", [("alive", 200), ("dead", 503)])
def test_real_gateway_main_wires_the_slot_health_check(tmp_path, thread, status):
    import json
    import os
    import subprocess
    import sys

    lad = tmp_path / "LocalAppData"  # linux-ok: temp LOCALAPPDATA, same on Linux
    lad.mkdir()
    result = tmp_path / "result.json"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ACL_WEB_", "ACL_SLOT_"))
           and k != "ACL_CONFIG_DIR"}
    env.update({"LOCALAPPDATA": str(lad), "PYTHONIOENCODING": "utf-8", "RESULT_FILE": str(result),  # linux-ok: temp LOCALAPPDATA, same on Linux
                "SLOTS_THREAD": thread})
    root = Path(__file__).resolve().parents[1]
    proc = subprocess.run([sys.executable, "-c", MAIN_SCRIPT], cwd=root, env=env, capture_output=True, text=True,
                          timeout=120)
    assert result.is_file(), proc.stderr[-2000:]
    assert json.loads(result.read_text(encoding="utf-8")) == {"code": 0, "health": status}


def test_gateway_resets_the_connect_error_count_after_a_good_answer(tmp_path):
    seen: list[str] = []

    class Kids(FakeChildren):
        def mark_reachable(self, email, *, expected_proc=None):
            seen.append(email)

    app, _ = gateway(tmp_path, kids=Kids())
    assert TestClient(app).get("/", headers=jwt_headers(KEY_A.sign(claims()))).status_code == 200
    assert seen == [EMAIL]


def test_pool_timeout_is_not_charged_to_the_employee(tmp_path):
    """F3: пул — общий клиент шлюза; его исчерпание другим сотрудником не повод убить этого."""
    seen: list[bool] = []

    class Kids(FakeChildren):
        def mark_unreachable(self, email, *, connect_failed=True, expected_proc=None):
            seen.append(connect_failed)

    def fail(request):
        raise httpx.PoolTimeout("x", request=request)

    app, _ = gateway(tmp_path, kids=Kids(), transport=httpx.MockTransport(fail))
    assert TestClient(app).get("/", headers=jwt_headers(KEY_A.sign(claims()))).status_code == 502
    assert seen == [False]


@pytest.mark.parametrize("answer", [(400, {}), (429, {}), (200, {"email": EMAIL}), (200, None), (500, {}),
                                    (503, {"error": "not configured"})])
def test_non_5xx_hub_trouble_is_503_not_the_last_identity(answer):
    post = OutageHub()
    hub = HubSessions("https://hub.invalid", post=post)
    hub.resolve(KEY_A.sign(claims(sub="t1")), EMAIL, time.time() + 600)
    post.answer = answer
    with pytest.raises(AccessError) as err:
        hub.resolve(KEY_A.sign(claims(sub="t2")), EMAIL, time.time() + 600)
    assert err.value.status == 503


def test_a_programming_error_talking_to_the_hub_never_grants_the_last_identity():
    calls = {"n": 0}

    def post(url, body):
        calls["n"] += 1
        if calls["n"] == 1:
            return FakeHub()(url, body)
        raise KeyError("bug")

    hub = HubSessions("https://hub.invalid", post=post)
    hub.resolve(KEY_A.sign(claims(sub="t1")), EMAIL, time.time() + 600)
    with pytest.raises(AccessError) as err:
        hub.resolve(KEY_A.sign(claims(sub="t2")), EMAIL, time.time() + 600)
    assert err.value.status == 503


def _one_child(ready: bool, locked: bool):
    c = ch.Child(email=EMAIL, config_dir=Path("unused"), port=9402, secret="s" * 40)

    class Proc:
        def poll(self):
            return None

    c.proc, c.ready = Proc(), ready
    if locked:
        c.lock.acquire()
    return c


@pytest.mark.parametrize("ready,pool", [(True, False), (False, True)])
def test_a_child_that_is_not_ready_yet_goes_through_the_spawn_pool(tmp_path, ready, pool):
    c = _one_child(ready, locked=False)
    names: list[str] = []

    class Kids(FakeChildren):
        def get(self, email):
            return c

        def ensure(self, email, key, fresh):
            names.append(threading.current_thread().name)
            return c

    app, _ = gateway(tmp_path, kids=Kids())
    assert TestClient(app).get("/", headers=jwt_headers(KEY_A.sign(claims()))).status_code == 200
    assert names and names[0].startswith("acl-spawn") is pool


def test_requests_during_a_start_wait_without_a_thread_then_503(tmp_path, monkeypatch):
    from src.web_gateway import app as gw_app

    monkeypatch.setattr(gw_app, "START_WAIT_S", 0.5)
    c = _one_child(False, locked=True)
    calls: list[str] = []

    class Kids(FakeChildren):
        def get(self, email):
            return c

        def ensure(self, email, key, fresh):
            calls.append(email)
            return c

    app, _ = gateway(tmp_path, kids=Kids())
    res = TestClient(app).get("/", headers=jwt_headers(KEY_A.sign(claims())))
    assert res.status_code == 503 and "still starting" in res.text and calls == []
    c.lock.release()


def test_ready_flag_is_set_by_a_successful_start_and_cleared_by_a_stuck_restart(tmp_path):
    _, sp, kids, _ = make(tmp_path)
    child = kids.ensure(EMAIL, "key", True)
    assert child.ready is True
    for _ in range(ch.UNREACHABLE_RESTART_AFTER):
        kids.mark_unreachable(EMAIL)
    assert child.ready is False


def test_a_request_waits_for_a_start_in_progress_and_then_goes_through(tmp_path):
    c = _one_child(False, locked=True)

    class Kids(FakeChildren):
        def get(self, email):
            return c

        def ensure(self, email, key, fresh):
            return c

    def finish_start():
        c.ready = True
        c.lock.release()

    timer = threading.Timer(0.5, finish_start)
    timer.start()
    app, _ = gateway(tmp_path, kids=Kids())
    res = TestClient(app).get("/", headers=jwt_headers(KEY_A.sign(claims())))
    timer.join()
    assert res.status_code == 200


def test_success_while_child_lifecycle_lock_is_held_breaks_the_failure_streak(tmp_path):
    _, sp, kids, _ = make(tmp_path)
    child = kids.ensure(EMAIL, "key", True)
    proc = child.proc
    kids.mark_unreachable(EMAIL)
    kids.mark_unreachable(EMAIL)
    with child.lock:
        # ensure/save_key may own this lock while another proxy request succeeds.
        kids.mark_reachable(EMAIL)
    kids.mark_unreachable(EMAIL)
    assert not proc.terminated
    assert child.connect_errors == 1
    kids.mark_unreachable(EMAIL)
    kids.mark_unreachable(EMAIL)
    assert proc.terminated


def test_old_process_observations_do_not_change_a_replacement_failure_streak(tmp_path):
    _, sp, kids, _ = make(tmp_path)
    child = kids.ensure(EMAIL, "key", True)
    old = child.proc
    for _ in range(ch.UNREACHABLE_RESTART_AFTER):
        kids.mark_unreachable(EMAIL, expected_proc=old)
    child = kids.ensure(EMAIL, "key", False)
    current = child.proc
    kids.mark_unreachable(EMAIL, expected_proc=current)
    kids.mark_unreachable(EMAIL, expected_proc=current)
    kids.mark_reachable(EMAIL, expected_proc=old)
    kids.mark_unreachable(EMAIL, expected_proc=old)
    assert child.proc is current and not current.terminated and child.connect_errors == 2
    kids.mark_unreachable(EMAIL, expected_proc=current)
    assert current.terminated


def test_success_counter_observation_does_not_block_the_gateway_event_loop(tmp_path):
    entered, release = threading.Event(), threading.Event()
    owner_thread = threading.get_ident()
    threads = []

    class Kids(FakeChildren):
        def mark_reachable(self, email, *, expected_proc=None):
            threads.append(threading.get_ident())
            entered.set()
            release.wait(2)

    app, _ = gateway(tmp_path, kids=Kids())

    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://" + PUBLIC) as client:
            request = asyncio.create_task(client.get("/", headers=jwt_headers(KEY_A.sign(claims()))))
            try:
                for _ in range(100):
                    if entered.is_set():
                        break
                    await asyncio.sleep(.01)
                assert entered.is_set() and len(threads) == 1 and threads[0] != owner_thread
                health = await asyncio.wait_for(client.get("/health"), .5)
                assert health.status_code == 200 and not request.done()
            finally:
                release.set()
                await request

    asyncio.run(check())

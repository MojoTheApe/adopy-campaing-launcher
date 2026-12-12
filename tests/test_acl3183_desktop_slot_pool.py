"""ACL-3183 G-C: десктопный ACL входит в машинный пул мест профилей только по явной настройке.

Координатор настоящий (`SlotCoordinator`), «сеть» — прямой вызов его сервера через TestClient. Портов
не открывается; проверка «шлюз жив» подменяется функцией.
"""
from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.web import profile_slots
from src.web.profile_slots import MemoryReading, ProfileSlots, RemoteSlots
from src.web_gateway.slots import SlotCoordinator
from src.web_gateway.slots_server import create_slots_app

GB = 1024
TOKEN_A = "slot-token-a-" + "a" * 32
TOKEN_B = "slot-token-b-" + "b" * 32
ENV = (profile_slots.SLOT_URL_ENV, profile_slots.SLOT_TOKEN_ENV, profile_slots.SLOT_TOKEN_FILE_ENV,
       profile_slots.GATEWAY_URL_ENV, "ACL_WEB_USER")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for key in ENV:
        monkeypatch.delenv(key, raising=False)


def coordinator(ceiling=2):
    return SlotCoordinator(ceiling=ceiling, per_holder_max=ceiling, memory=lambda: MemoryReading(
        total_mb=128 * GB, available_mb=120 * GB), measure=lambda p: {}, reattach_grace_s=0.0)


class FileTokenTransport:
    """Сервер координатора с токеном `server_token`; клиент шлёт то, что сейчас в файле десктопа."""

    def __init__(self, coord, server_token: str) -> None:
        self.client = TestClient(create_slots_app(coord, server_token))
        self.down = False
        self.rem: RemoteSlots | None = None

    def __call__(self, path, body):
        if self.down:
            raise OSError("coordinator down")
        res = self.client.post(path, json=body, headers={"x-acl-slot-token": self.rem.current_token()})
        return res.status_code, res.json()


def desktop_remote(tmp_path: Path, transport, *, gateway_up: bool | list[bool] = True) -> RemoteSlots:
    token_file = tmp_path / "gateway" / "slot_token"
    alive = gateway_up if isinstance(gateway_up, list) else [gateway_up]
    rem = RemoteSlots("http://127.0.0.1:1", "", profile_slots.DESKTOP_HOLDER, post=transport,
                      token_file=token_file, gateway_alive=lambda: alive[0], start_thread=False)
    transport.rem = rem
    return rem


def within(seconds=5.0):
    """`cancelled` для acquire: поломка даёт падение теста, а не вечное ожидание места."""
    import time

    end = time.monotonic() + seconds
    return lambda: time.monotonic() > end


def local_memory(seen=None):
    def read():
        if seen is not None:
            seen.append(1)
        return MemoryReading(total_mb=64 * GB, available_mb=60 * GB)
    return read


def wait_first(acquire, stop):
    waits: list[dict] = []
    got: dict = {}
    th = threading.Thread(target=lambda: got.update(g=acquire(cancelled=stop.is_set, on_wait=waits.append)))
    th.start()
    for _ in range(300):
        if waits or "g" in got:
            break
        threading.Event().wait(0.01)
    stop.set()
    th.join(timeout=5)
    return got.get("g"), waits


# ── без явной настройки — как было ──────────────────────────────────────

def test_no_opt_in_means_local_slots_exactly_as_before():
    assert profile_slots.remote_slots_from_env() is None
    seen: list[int] = []
    slots = ProfileSlots(memory=local_memory(seen), settings=lambda: profile_slots.SlotSettings(ceiling=2),
                         tick_s=0.01)
    grant = slots.acquire("j", "p", cancelled=within())
    assert grant is not None and grant["decision"]["reason"] == "memory_ok"
    assert seen


@pytest.mark.parametrize("only", [profile_slots.SLOT_URL_ENV, profile_slots.SLOT_TOKEN_FILE_ENV])
def test_half_an_opt_in_keeps_local_slots(monkeypatch, tmp_path, only):
    """Один URL без файла токена (или наоборот) — не вход в пул: иначе десктоп встал бы без мест."""
    monkeypatch.setenv(only, "http://127.0.0.1:9450" if only == profile_slots.SLOT_URL_ENV
                       else str(tmp_path / "slot_token"))
    assert profile_slots.remote_slots_from_env(start_thread=False) is None


def test_opt_in_builds_a_desktop_client_that_reads_the_token_file(monkeypatch, tmp_path):
    token_file = tmp_path / "gateway" / "slot_token"
    monkeypatch.setenv(profile_slots.SLOT_URL_ENV, "http://127.0.0.1:9450")
    monkeypatch.setenv(profile_slots.SLOT_TOKEN_FILE_ENV, str(token_file))
    rem = profile_slots.remote_slots_from_env(start_thread=False)
    assert rem is not None and rem.holder == "desktop" and rem.gateway_alive is not None
    assert rem.current_token() == ""                  # файла ещё нет — пустой токен, координатор ответит 403
    token_file.parent.mkdir(parents=True)
    token_file.write_text(TOKEN_A + "\n", encoding="utf-8")
    assert rem.current_token() == TOKEN_A


# ── в пуле: места от координатора ───────────────────────────────────────

def test_opted_in_desktop_shares_the_machine_ceiling_with_web_children(tmp_path):
    coord = coordinator(ceiling=1)
    t = FileTokenTransport(coord, TOKEN_A)
    rem = desktop_remote(tmp_path, t)
    (tmp_path / "gateway").mkdir()
    (tmp_path / "gateway" / "slot_token").write_text(TOKEN_A, encoding="utf-8")
    desktop = ProfileSlots(remote=rem, memory=local_memory(), tick_s=0.01)
    child_t = TestClient(create_slots_app(coord, TOKEN_A))
    child = RemoteSlots("http://127.0.0.1:1", TOKEN_A, "holder-web", start_thread=False,
                        post=lambda p, b: (lambda r: (r.status_code, r.json()))(
                            child_t.post(p, json=b, headers={"x-acl-slot-token": TOKEN_A})))
    web = ProfileSlots(remote=child, memory=local_memory(), tick_s=0.01)
    grant = desktop.acquire("d1", "pd", cancelled=within())
    assert grant is not None and grant["decision"]["reason"] == "server_grant"
    assert coord.snapshot()["running"] == 1
    got, waits = wait_first(lambda **kw: web.acquire("w1", "pw", **kw), threading.Event())
    assert got is None and waits[0]["reason"] == "server_queue"
    desktop.release("d1")
    assert coord.snapshot()["running"] == 0


def test_a_new_gateway_token_in_the_file_is_picked_up_without_a_restart(tmp_path):
    coord = coordinator()
    t = FileTokenTransport(coord, TOKEN_B)            # шлюз перезапущен: действует уже токен B
    rem = desktop_remote(tmp_path, t)
    token_file = tmp_path / "gateway" / "slot_token"
    token_file.parent.mkdir()
    token_file.write_text(TOKEN_A, encoding="utf-8")
    assert rem.acquire("j1", "p1")["reason"] == profile_slots.SERVER_QUEUE_DOWN    # старый токен — 403
    token_file.write_text(TOKEN_B, encoding="utf-8")
    assert rem.acquire("j1", "p1")["reason"] == "server_grant"


# ── шлюз лежит: своё решение, не больше двух ────────────────────────────

def test_gateway_down_falls_back_to_local_decision_capped_at_two(tmp_path):
    coord = coordinator()
    t = FileTokenTransport(coord, TOKEN_A)
    t.down = True
    rem = desktop_remote(tmp_path, t, gateway_up=False)
    seen: list[int] = []
    slots = ProfileSlots(remote=rem, memory=local_memory(seen),
                         settings=lambda: profile_slots.SlotSettings(ceiling=8), tick_s=0.01)
    first = slots.acquire("j1", "p1", cancelled=within())
    second = slots.acquire("j2", "p2", cancelled=within())
    assert first is not None and second is not None
    assert first["decision"]["fallback"] == second["decision"]["fallback"] == profile_slots.DESKTOP_FALLBACK
    assert first["decision"]["allow"] and second["decision"]["allow"]
    got, waits = wait_first(lambda **kw: slots.acquire("j3", "p3", **kw), threading.Event())
    assert got is None
    assert waits[0]["reason"] == "ceiling" and waits[0]["ceiling"] == profile_slots.DESKTOP_FALLBACK_MAX
    slots.release("j1")
    third = slots.acquire("j3", "p3", cancelled=within())
    assert third is not None and third["decision"]["allow"]
    assert seen, "the fallback is the desktop's own memory decision"


def test_coordinator_down_but_gateway_up_means_wait_not_fallback(tmp_path):
    coord = coordinator()
    t = FileTokenTransport(coord, TOKEN_A)
    t.down = True
    rem = desktop_remote(tmp_path, t, gateway_up=True)
    slots = ProfileSlots(remote=rem, memory=local_memory(), tick_s=0.01)
    got, waits = wait_first(lambda **kw: slots.acquire("j1", "p1", **kw), threading.Event())
    assert got is None and waits[0]["reason"] == profile_slots.SERVER_QUEUE_DOWN


def test_gateway_health_check_error_counts_as_alive(tmp_path):
    """Сломанная проверка не открывает обход потолка: ждём, а не решаем сами."""
    def boom():
        raise RuntimeError("probe failed")

    rem = RemoteSlots("http://127.0.0.1:1", "", "desktop", post=lambda p, b: (_ for _ in ()).throw(OSError()),
                      token_file=tmp_path / "t", gateway_alive=boom, start_thread=False)
    assert rem.local_fallback_allowed() is False


def test_web_child_never_falls_back_even_when_the_gateway_is_down(monkeypatch):
    monkeypatch.setenv("ACL_WEB_USER", "user.a@example.com")
    monkeypatch.setenv(profile_slots.SLOT_URL_ENV, "http://127.0.0.1:9450")
    monkeypatch.setenv(profile_slots.SLOT_TOKEN_ENV, TOKEN_A)
    monkeypatch.setenv(profile_slots.SLOT_TOKEN_FILE_ENV, "ignored")
    rem = profile_slots.remote_slots_from_env(start_thread=False)
    assert rem is not None and rem.gateway_alive is None and rem.token_file is None
    assert rem.local_fallback_allowed() is False
    rem._post = lambda p, b: (_ for _ in ()).throw(OSError("down"))
    slots = ProfileSlots(remote=rem, memory=lambda: (_ for _ in ()).throw(AssertionError("local memory")),
                         tick_s=0.01)
    got, waits = wait_first(lambda **kw: slots.acquire("j", "p", **kw), threading.Event())
    assert got is None and waits[0]["reason"] == profile_slots.SERVER_QUEUE_DOWN


# ── шлюз пишет токен для десктопа ───────────────────────────────────────

def test_gateway_rewrites_the_slot_token_file_atomically(tmp_path):
    import serve_gateway

    first = serve_gateway.write_slot_token(tmp_path, TOKEN_A)
    assert first == tmp_path / "gateway" / "slot_token"
    assert first.read_text(encoding="utf-8") == TOKEN_A
    serve_gateway.write_slot_token(tmp_path, TOKEN_B)
    assert first.read_text(encoding="utf-8") == TOKEN_B
    assert sorted(p.name for p in first.parent.iterdir()) == ["slot_token"]   # временного файла не осталось


def test_gateway_build_writes_the_token_its_coordinator_accepts(tmp_path, monkeypatch):
    import serve_gateway

    seen: dict = {}
    real = serve_gateway.write_slot_token

    def spy(web_root, token):
        seen["token"] = token
        return real(web_root, token)

    monkeypatch.setattr(serve_gateway, "write_slot_token", spy)
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path / "gateway"))
    _, _, coord, slots_app, _ = serve_gateway.build(tmp_path)
    token = (tmp_path / "gateway" / "slot_token").read_text(encoding="utf-8")
    assert token == seen["token"] and len(token) >= 32
    client = TestClient(slots_app)
    body = {"holder": "desktop", "job_id": "j", "profile_id": "p", "account": "p"}
    assert client.post("/slots/acquire", json=body, headers={"x-acl-slot-token": token}).status_code in (200, 202)
    assert client.post("/slots/acquire", json=body, headers={"x-acl-slot-token": "x" + token}).status_code == 403
    assert os.environ.get(profile_slots.SLOT_TOKEN_ENV) is None


def test_a_reachable_coordinator_always_decides_even_if_the_health_probe_fails(tmp_path):
    """Откат — только когда координатор недоступен: его отказ «потолок» не обходится сбоем проверки шлюза."""
    coord = coordinator(ceiling=1)
    t = FileTokenTransport(coord, TOKEN_A)
    rem = desktop_remote(tmp_path, t, gateway_up=False)
    (tmp_path / "gateway").mkdir()
    (tmp_path / "gateway" / "slot_token").write_text(TOKEN_A, encoding="utf-8")
    slots = ProfileSlots(remote=rem, memory=local_memory(), tick_s=0.01)
    grant = slots.acquire("j1", "p1", cancelled=within())
    assert grant is not None and grant["decision"]["reason"] == "server_grant"
    got, waits = wait_first(lambda **kw: slots.acquire("j2", "p2", **kw), threading.Event())
    assert got is None and waits[0]["reason"] == "server_queue"
    assert coord.snapshot()["running"] == 1


# ── ревью агентов: отказ ≠ недоступен, настоящая проверка шлюза, ребёнок без почты ──

def test_a_refusal_is_not_unreachable_so_a_stale_token_never_falls_back(tmp_path):
    coord = coordinator()
    t = FileTokenTransport(coord, TOKEN_B)
    rem = desktop_remote(tmp_path, t, gateway_up=False)
    (tmp_path / "gateway").mkdir()
    (tmp_path / "gateway" / "slot_token").write_text(TOKEN_A, encoding="utf-8")   # устаревший → 403
    slots = ProfileSlots(remote=rem, memory=local_memory(), tick_s=0.01)
    got, waits = wait_first(lambda **kw: slots.acquire("j1", "p1", **kw), threading.Event())
    assert got is None and waits[0]["reason"] == profile_slots.SERVER_QUEUE_DOWN
    assert "fallback" not in waits[0]


def test_a_child_with_a_slot_token_but_no_email_stays_on_the_coordinator(monkeypatch):
    monkeypatch.setenv(profile_slots.SLOT_URL_ENV, "http://127.0.0.1:9450")
    monkeypatch.setenv(profile_slots.SLOT_TOKEN_ENV, TOKEN_A)
    rem = profile_slots.remote_slots_from_env(start_thread=False)
    assert rem is not None and rem.holder == "anonymous" and rem.gateway_alive is None


def test_a_child_with_its_secret_but_no_slot_settings_never_gets_local_slots(monkeypatch):
    monkeypatch.setenv("ACL_WEB_CHILD_SECRET", "s" * 40)
    rem = profile_slots.remote_slots_from_env(start_thread=False)
    assert rem is not None and rem.gateway_alive is None
    assert rem.acquire("j", "p")["reason"] == profile_slots.SERVER_QUEUE_DOWN


@pytest.fixture
def health_server():
    import http.server

    state = {"code": 200}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(state["code"] if self.path == "/health" else 404)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", state
    srv.shutdown()
    srv.server_close()


@pytest.mark.parametrize("code", [200, 503])
def test_real_health_probe_counts_any_answer_as_alive(monkeypatch, tmp_path, health_server, code):
    url, state = health_server
    state["code"] = code
    monkeypatch.setenv(profile_slots.SLOT_URL_ENV, "http://127.0.0.1:9450")
    monkeypatch.setenv(profile_slots.SLOT_TOKEN_FILE_ENV, str(tmp_path / "slot_token"))
    monkeypatch.setenv(profile_slots.GATEWAY_URL_ENV, url)
    rem = profile_slots.remote_slots_from_env(start_thread=False)
    assert rem.gateway_alive() is True and rem.local_fallback_allowed() is False


def test_real_health_probe_with_nothing_listening_is_down(tmp_path):
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]          # закрыт после with: соединение будет отвергнуто
    assert profile_slots._gateway_health_ok(f"http://127.0.0.1:{port}") is False


def test_default_gateway_url_is_used_without_the_setting(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(profile_slots, "_gateway_health_ok", lambda url: seen.append(url) or True)
    monkeypatch.setenv(profile_slots.SLOT_URL_ENV, "http://127.0.0.1:9450")
    monkeypatch.setenv(profile_slots.SLOT_TOKEN_FILE_ENV, str(tmp_path / "slot_token"))
    profile_slots.remote_slots_from_env(start_thread=False).gateway_alive()
    assert seen == [profile_slots.DEFAULT_GATEWAY_URL]


def test_fallback_profiles_are_unknown_to_the_returning_coordinator_and_new_starts_need_a_grant(tmp_path, caplog):
    """Принятое поведение (Review Focus): поднятые в откате профили координатор не видит; новые — только с выдачей."""
    coord = coordinator(ceiling=1)
    t = FileTokenTransport(coord, TOKEN_A)
    (tmp_path / "gateway").mkdir()
    (tmp_path / "gateway" / "slot_token").write_text(TOKEN_A, encoding="utf-8")
    alive = [False]
    rem = desktop_remote(tmp_path, t, gateway_up=alive)
    slots = ProfileSlots(remote=rem, memory=local_memory(), settings=lambda: profile_slots.SlotSettings(ceiling=8),
                         tick_s=0.01)
    t.down = True
    with caplog.at_level("INFO", logger=profile_slots.__name__):
        assert slots.acquire("f1", "pf", cancelled=within())["decision"]["fallback"] == profile_slots.DESKTOP_FALLBACK
        t.down = False
        alive[0] = True
        grant = slots.acquire("g1", "pg", cancelled=within())
    assert grant["decision"]["reason"] == "server_grant"
    assert coord.snapshot()["running"] == 1          # только выданное место; профиль отката вне счёта
    text = caplog.text
    assert "deciding locally" in text and "Slot coordinator is back" in text


def test_unreadable_token_file_is_logged_once(tmp_path, caplog):
    rem = RemoteSlots("http://127.0.0.1:1", "", "desktop", token_file=tmp_path / "missing", start_thread=False,
                      gateway_alive=lambda: True)
    with caplog.at_level("WARNING", logger=profile_slots.__name__):
        assert rem.current_token() == "" and rem.current_token() == ""
    assert caplog.text.count("is not readable") == 1

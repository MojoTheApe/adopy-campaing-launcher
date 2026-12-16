"""ACL-3098: ребёнок веб-режима берёт места профилей только у машинного координатора.

Координатор настоящий (`SlotCoordinator`), «сеть» — прямой вызов его сервера через TestClient,
сбой сети — исключение в транспорте. Никаких портов не открывается.
"""
from __future__ import annotations

import threading

import pytest
from fastapi.testclient import TestClient

from src.web import profile_slots
from src.web.profile_slots import KEPT_CONVENIENCE, KEPT_REVIEW, MemoryReading, ProfileSlots, RemoteSlots
from src.web_gateway.slots import SlotCoordinator
from src.web_gateway.slots_server import check_loopback_host, create_slots_app

TOKEN = "slot-token-" + "t" * 32
GB = 1024


class Clock:
    def __init__(self) -> None:
        self.t = 5000.0

    def __call__(self) -> float:
        return self.t


def make_coordinator(ceiling=2, per_holder=2, clock=None):
    return SlotCoordinator(ceiling=ceiling, per_holder_max=per_holder, memory=lambda: MemoryReading(
        total_mb=128 * GB, available_mb=120 * GB), measure=lambda p: {}, clock=clock or Clock(),
        reattach_grace_s=0.0)


class Transport:
    """`post(path, body)` через TestClient сервера координатора; `down=True` — сеть недоступна."""

    def __init__(self, coordinator, token=TOKEN) -> None:
        self.client = TestClient(create_slots_app(coordinator, TOKEN))
        self.token = token
        self.down = False
        self.calls: list[str] = []

    def __call__(self, path, body):
        self.calls.append(path)
        if self.down:
            raise OSError("coordinator down")
        res = self.client.post(path, json=body, headers={"x-acl-slot-token": self.token})
        return res.status_code, res.json()


def remote(transport, holder="holder-a"):
    rem = RemoteSlots("http://127.0.0.1:1", "unused", holder, post=transport, start_thread=False)
    rem.run_close = lambda fn: fn()   # closes run inline in these tests; the default is a thread
    return rem


def local_memory_must_not_be_read():
    raise AssertionError("local memory decision consulted in web mode")


def slots_with(rem, **kw):
    return ProfileSlots(remote=rem, memory=local_memory_must_not_be_read, tick_s=0.01, **kw)


# ── сервер координатора ──────────────────────────────────────────────────

def test_wrong_or_missing_slot_token_is_403():
    c = make_coordinator()
    client = TestClient(create_slots_app(c, TOKEN))
    body = {"holder": "h", "job_id": "j", "profile_id": "p", "account": "a"}
    assert client.post("/slots/acquire", json=body).status_code == 403
    assert client.post("/slots/acquire", json=body, headers={"x-acl-slot-token": "wrong"}).status_code == 403
    assert client.post("/slots/acquire", json=body,
                       headers={"x-acl-slot-token": TOKEN[:-1] + "x"}).status_code == 403
    assert client.get("/slots", headers={"x-acl-slot-token": "nope"}).status_code == 403
    ok = client.post("/slots/acquire", json=body, headers={"x-acl-slot-token": TOKEN})
    assert ok.status_code == 200 and ok.json()["granted"] is True


def test_request_carrying_access_jwt_is_403_even_with_token():
    client = TestClient(create_slots_app(make_coordinator(), TOKEN))
    res = client.post("/slots/acquire", json={"holder": "h", "job_id": "j", "profile_id": "p"},
                      headers={"x-acl-slot-token": TOKEN, "Cf-Access-Jwt-Assertion": "x.y.z"})
    assert res.status_code == 403


def test_queued_acquire_is_202_with_position():
    client = TestClient(create_slots_app(make_coordinator(ceiling=1, per_holder=1), TOKEN))
    h = {"x-acl-slot-token": TOKEN}
    assert client.post("/slots/acquire", json={"holder": "a", "job_id": "1", "profile_id": "p1"}, headers=h).status_code == 200
    res = client.post("/slots/acquire", json={"holder": "b", "job_id": "2", "profile_id": "p2"}, headers=h)
    assert res.status_code == 202
    assert res.json() == {"granted": False, "reason": "ceiling", "position": 1}


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
def test_coordinator_binds_loopback(host):
    check_loopback_host(host)


@pytest.mark.parametrize("host", ["0.0.0.0", "", "192.0.2.10", "::", "example.test"])
def test_coordinator_refuses_non_loopback_bind(host):
    with pytest.raises(ValueError):
        check_loopback_host(host)


# ── ребёнок: RemoteSlots внутри ProfileSlots ────────────────────────────

def test_web_child_starts_only_with_a_coordinator_grant_and_releases_it():
    c = make_coordinator(ceiling=1, per_holder=1)
    t = Transport(c)
    slots = slots_with(remote(t))
    grant = slots.acquire("job-1", "prof-1")
    assert grant["decision"]["reason"] == "server_grant"
    assert c.snapshot()["running"] == 1
    slots.release("job-1")
    assert c.snapshot()["running"] == 0


def test_two_children_share_one_ceiling():
    c = make_coordinator(ceiling=1, per_holder=1)
    a = slots_with(remote(Transport(c), holder="A"))
    b = slots_with(remote(Transport(c), holder="B"))
    assert a.acquire("a1", "pa")["decision"]["reason"] == "server_grant"
    stop = threading.Event()
    waits: list[dict] = []
    got: dict = {}

    def run_b():
        got["grant"] = b.acquire("b1", "pb", cancelled=stop.is_set, on_wait=waits.append)

    th = threading.Thread(target=run_b)
    th.start()
    for _ in range(200):
        if waits:
            break
        threading.Event().wait(0.01)
    assert waits and waits[0]["reason"] == "server_queue" and waits[0]["server_reason"] == "ceiling"
    assert c.snapshot()["running"] == 1
    a.release("a1")
    th.join(timeout=5)
    assert got["grant"]["decision"]["reason"] == "server_grant"


def test_coordinator_down_means_no_new_start_and_running_job_untouched():
    c = make_coordinator(ceiling=2)
    t = Transport(c)
    slots = slots_with(remote(t))
    assert slots.acquire("running", "p-run")["decision"]["reason"] == "server_grant"
    t.down = True
    waits: list[dict] = []
    stop = threading.Event()
    got: dict = {}
    th = threading.Thread(target=lambda: got.update(g=slots.acquire("new", "p-new", cancelled=stop.is_set,
                                                                      on_wait=waits.append)))
    th.start()
    for _ in range(200):
        if waits:
            break
        threading.Event().wait(0.01)
    stop.set()
    th.join(timeout=5)
    assert got["g"] is None                      # не стартовало
    assert waits[0]["reason"] == "server_queue_unavailable"
    assert slots.holds("running", "p-run")       # идущее задание не тронуто


def test_once_acquire_leaves_no_waiter_in_the_coordinator():
    c = make_coordinator(ceiling=1, per_holder=1)
    other = slots_with(remote(Transport(c), holder="Z"))
    other.acquire("z", "pz")
    slots = slots_with(remote(Transport(c), holder="A"))
    assert slots.acquire("warmup", "pa", once=True) is None
    assert c.snapshot()["waiting"] == []


def test_kept_window_becomes_warm_and_heartbeat_close_runs_the_evictor():
    c = make_coordinator(ceiling=2)
    closed: list[tuple] = []
    rem = remote(Transport(c))
    slots = ProfileSlots(remote=rem, memory=local_memory_must_not_be_read, tick_s=0.01,
                         evictor=lambda job_id, label, profile, idle_s=0.0: closed.append((job_id, label)) or True)
    slots.acquire("job", "prof")
    slots.keep("job", "Account One", KEPT_CONVENIENCE)
    snap = c.snapshot()
    assert snap["running"] == 0 and len(snap["warm"]) == 1
    lease_id = snap["warm"][0]["lease_id"]
    with c._lock:   # координатор решил, что окно остыло
        c._leases[lease_id]["close"] = "cold"
    rem.heartbeat_once()
    assert closed == [("job", "Account One")]
    assert c.snapshot()["leases"] == []
    assert not slots.kept_labels()


def test_review_window_is_reported_as_review_and_running_job_is_never_closed_by_heartbeat():
    c = make_coordinator(ceiling=2)
    closed: list = []
    rem = remote(Transport(c))
    slots = ProfileSlots(remote=rem, memory=local_memory_must_not_be_read, tick_s=0.01,
                         evictor=lambda *a, **k: closed.append(a) or True)
    slots.acquire("run", "p1")
    slots.acquire("rev", "p2")
    slots.keep("rev", "Acc", KEPT_REVIEW)
    kinds = {lease["job_id"]: lease["kind"] for lease in c.snapshot()["leases"]}
    assert kinds == {"run": "", "rev": "review"}
    with c._lock:
        for lease in c._leases.values():
            lease["close"] = "pressure"
    rem.heartbeat_once()
    assert [a[0] for a in closed] == ["rev"]
    assert slots.holds("run", "p1")


def test_heartbeat_reattaches_after_coordinator_restart():
    clock = Clock()
    c1 = make_coordinator(clock=clock)
    t = Transport(c1)
    rem = remote(t)
    slots = slots_with(rem)
    slots.acquire("job", "prof")
    lease_id = c1.snapshot()["leases"][0]["lease_id"]
    c2 = SlotCoordinator(ceiling=2, memory=lambda: None, measure=lambda p: {}, clock=clock, reattach_grace_s=20)
    t.client = TestClient(create_slots_app(c2, TOKEN))
    rem.heartbeat_once()
    assert [lease["lease_id"] for lease in c2.snapshot()["leases"]] == [lease_id]


def test_slow_close_never_delays_other_heartbeats():
    """A slow MLX stop must not hold the heartbeat loop past the coordinator's lease TTL."""
    import threading
    import time as _time

    c = make_coordinator(ceiling=3)
    rem = RemoteSlots("http://127.0.0.1:1", "unused", "holder-a", post=Transport(c), start_thread=False)
    release = threading.Event()
    calls: list[str] = []
    slots = ProfileSlots(remote=rem, memory=local_memory_must_not_be_read, tick_s=0.01,
                         evictor=lambda *a, **k: True)
    rem.on_close = lambda lease_id, reason: calls.append(lease_id) or release.wait(10)
    slots.acquire("warm", "p1")
    slots.keep("warm", "Acc", KEPT_CONVENIENCE)
    slots.acquire("run", "p2")
    with c._lock:
        for lease in c._leases.values():
            if lease["state"] == "warm":
                lease["close"] = "cold"
    started = _time.monotonic()
    rem.heartbeat_once()
    rem.heartbeat_once()   # the close is still running: not started twice
    assert _time.monotonic() - started < 2
    deadline = _time.monotonic() + 5
    while not calls and _time.monotonic() < deadline:
        _time.sleep(0.01)
    assert len(calls) == 1
    release.set()


def test_web_mode_without_coordinator_never_falls_back_to_local_slots(monkeypatch):
    monkeypatch.delenv("ACL_SLOT_COORDINATOR_URL", raising=False)
    monkeypatch.delenv("ACL_SLOT_TOKEN", raising=False)
    monkeypatch.setenv("ACL_WEB_USER", "user.a@example.com")
    rem = profile_slots.remote_slots_from_env(start_thread=False)
    assert rem is not None
    ans = rem.acquire("j", "p")
    assert ans["allow"] is False and ans["reason"] == profile_slots.SERVER_QUEUE_DOWN


def test_without_coordinator_env_local_profile_slots_is_unchanged(monkeypatch):
    monkeypatch.delenv("ACL_SLOT_COORDINATOR_URL", raising=False)
    monkeypatch.delenv("ACL_WEB_USER", raising=False)
    assert profile_slots.remote_slots_from_env() is None
    seen = []
    slots = ProfileSlots(memory=lambda: seen.append(1) or MemoryReading(total_mb=64 * GB, available_mb=60 * GB),
                         settings=lambda: profile_slots.SlotSettings(ceiling=2), tick_s=0.01)
    grant = slots.acquire("j", "p")
    assert grant["decision"]["reason"] == "memory_ok"
    assert seen, "local memory decision is used on the desktop"


def test_remote_from_env_pops_the_slot_token(monkeypatch):
    monkeypatch.setenv("ACL_SLOT_COORDINATOR_URL", "http://127.0.0.1:9450")
    monkeypatch.setenv("ACL_SLOT_TOKEN", TOKEN)
    monkeypatch.setenv("ACL_WEB_USER", "user.a@example.com")
    rem = profile_slots.remote_slots_from_env(start_thread=False)
    import os

    assert "ACL_SLOT_TOKEN" not in os.environ
    assert rem is not None and rem.holder and "@" not in rem.holder
    assert rem.token == TOKEN

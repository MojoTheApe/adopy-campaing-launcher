"""ACL-3199 N1 и N8: возврат места после перезапуска координатора не превышает потолок и не воскрешает
место неудачной выдачи.

Координатор настоящий, «сеть» — TestClient его сервера, часы подменены. Портов нет.
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from src.web import profile_slots
from src.web.profile_slots import KEPT_REVIEW, MemoryReading, ProfileSlots, RemoteSlots
from src.web_gateway.slots import REATTACH_REFUSED, SlotCoordinator
from src.web_gateway.slots_server import create_slots_app

TOKEN = "slot-token-" + "n" * 32
GB = 1024


class Clock:
    def __init__(self) -> None:
        self.t = 5000.0

    def __call__(self) -> float:
        return self.t


def coord(clock, ceiling=1, grace=0.0):
    return SlotCoordinator(ceiling=ceiling, per_holder_max=ceiling, clock=clock, reattach_grace_s=grace,
                           memory=lambda: MemoryReading(total_mb=128 * GB, available_mb=120 * GB),
                           measure=lambda p: {})


class Transport:
    def __init__(self, c) -> None:
        self.client = TestClient(create_slots_app(c, TOKEN))

    def __call__(self, path, body):
        res = self.client.post(path, json=body, headers={"x-acl-slot-token": TOKEN})
        return res.status_code, res.json()


def within(seconds=5.0):
    import time

    end = time.monotonic() + seconds
    return lambda: time.monotonic() > end


def child(t, holder, **kw):
    rem = RemoteSlots("http://127.0.0.1:1", TOKEN, holder, post=t, start_thread=False)
    rem.run_close = lambda fn: fn()
    slots = ProfileSlots(remote=rem, memory=lambda: (_ for _ in ()).throw(AssertionError("local")), tick_s=0.01,
                         **kw)
    return rem, slots


def restart(t, clock, **kw):
    c2 = coord(clock, grace=20.0, **kw)    # перезапуск: 20 с ждём возвращения мест
    t.client = TestClient(create_slots_app(c2, TOKEN))
    return c2


# ── N1 ──────────────────────────────────────────────────────────────────

def test_reattach_within_grace_is_taken_back_as_before():
    clock = Clock()
    t = Transport(coord(clock))
    rem, slots = child(t, "A")
    slots.acquire("job", "prof", cancelled=within())
    c2 = restart(t, clock)
    rem.heartbeat_once()
    assert c2.snapshot()["running"] == 1


def test_late_reattach_over_the_ceiling_is_refused_and_the_running_job_is_stopped():
    clock = Clock()
    t = Transport(coord(clock))
    stopped: list[str] = []
    rem_a, slots_a = child(t, "A", canceller=stopped.append)
    assert slots_a.acquire("job-a", "prof-a", cancelled=within())["decision"]["reason"] == "server_grant"
    c2 = restart(t, clock)
    clock.t += 30                                    # льготное окно прошло
    tb = Transport(c2)
    _, slots_b = child(tb, "B")
    assert slots_b.acquire("job-b", "prof-b", cancelled=within())["decision"]["reason"] == "server_grant"
    rem_a.heartbeat_once()
    snap = c2.snapshot()
    assert snap["running"] == 1 and [lease["holder"] for lease in snap["leases"]] == ["B"]
    assert stopped == ["job-a"]
    assert rem_a._leases == {}                       # место больше не держим и не продлеваем
    rem_a.heartbeat_once()
    assert c2.snapshot()["running"] == 1             # повторного возврата нет
    slots_a.release("job-a")                         # конец задания: координатору нечего отпускать
    assert [lease["holder"] for lease in c2.snapshot()["leases"]] == ["B"]


def test_late_reattach_of_a_busy_profile_is_refused():
    clock = Clock()
    t = Transport(coord(clock, ceiling=4))
    stopped: list[str] = []
    rem_a, slots_a = child(t, "A", canceller=stopped.append)
    slots_a.acquire("job-a", "shared-prof", cancelled=within())
    c2 = restart(t, clock, ceiling=4)
    clock.t += 30
    _, slots_b = child(Transport(c2), "B")
    assert slots_b.acquire("job-b", "shared-prof", cancelled=within())["decision"]["reason"] == "server_grant"
    rem_a.heartbeat_once()
    assert stopped == ["job-a"]
    assert c2.snapshot()["running"] == 1


def test_late_reattach_refusal_closes_a_kept_review_window():
    clock = Clock()
    t = Transport(coord(clock))
    closed: list[tuple] = []

    def evictor(job_id, label, profile, idle_s=0.0):
        closed.append((job_id, profile))
        return True

    rem_a, slots_a = child(t, "A", evictor=evictor)
    slots_a.acquire("job-a", "prof-a", cancelled=within())
    slots_a.keep("job-a", "Label A", KEPT_REVIEW)
    c2 = restart(t, clock)
    clock.t += 30
    _, slots_b = child(Transport(c2), "B")
    assert slots_b.acquire("job-b", "prof-b", cancelled=within())["decision"]["reason"] == "server_grant"
    rem_a.heartbeat_once()
    assert closed == [("job-a", "prof-a")]
    assert not slots_a.holds("job-a", "prof-a")


def test_coordinator_answers_a_refusal_as_a_decision_not_a_bad_request():
    clock = Clock()
    c = coord(clock, grace=0.0)
    c.acquire(holder="B", job_id="b", profile_id="pb")
    client = TestClient(create_slots_app(c, TOKEN))
    res = client.post("/slots/reattach", json={"lease_id": "L-old", "holder": "A", "job_id": "a",
                                               "profile_id": "pa"}, headers={"x-acl-slot-token": TOKEN})
    assert res.status_code == 200
    assert res.json() == {"ok": False, "refused": "ceiling", "close": REATTACH_REFUSED}
    bad = client.post("/slots/reattach", json={"holder": "A"}, headers={"x-acl-slot-token": TOKEN})
    assert bad.status_code == 400


def test_late_reattach_of_a_convenience_window_needs_no_slot():
    """Удобное окно места не держит: потолок ему не отказ (только занятый профиль)."""
    clock = Clock()
    c = coord(clock, grace=0.0)
    c.acquire(holder="B", job_id="b", profile_id="pb")
    assert c.reattach(lease_id="L-warm", holder="A", job_id="a", profile_id="pa", state="warm",
                      kind="convenience")["ok"] is True
    assert c.reattach(lease_id="L-run", holder="A", job_id="a2", profile_id="pa2")["refused"] == "ceiling"
    assert c.reattach(lease_id="L-rev", holder="A", job_id="a3", profile_id="pa3", state="warm",
                      kind=KEPT_REVIEW)["refused"] == "ceiling"


def test_child_side_refusal_constant_matches_the_coordinator():
    assert profile_slots.REATTACH_REFUSED == REATTACH_REFUSED


# ── N8 ──────────────────────────────────────────────────────────────────

def test_a_lease_from_a_failed_grant_is_forgotten_and_never_reattached(monkeypatch):
    clock = Clock()
    c1 = coord(clock, ceiling=2)
    t = Transport(c1)
    rem, slots = child(t, "A")

    def boom(profile):
        raise RuntimeError("crash between the grant and taking it")

    monkeypatch.setattr(slots, "_reuse_kept", boom)
    try:
        slots.acquire("job-x", "prof-x", cancelled=within())
    except RuntimeError:
        pass
    assert rem._leases == {}                          # не держим и не продлеваем
    assert c1.snapshot()["running"] == 0              # координатор тоже отпустил
    c2 = restart(t, clock, ceiling=2)
    rem.heartbeat_once()
    assert c2.snapshot()["leases"] == []              # после перезапуска не воскресает


def test_cancel_keeps_the_other_jobs_leases(monkeypatch):
    clock = Clock()
    c = coord(clock, ceiling=2)
    rem, slots = child(Transport(c), "A")
    assert slots.acquire("keep", "p-keep", cancelled=within())["decision"]["reason"] == "server_grant"
    rem.cancel("other-job")
    assert [m["job_id"] for m in rem._leases.values()] == ["keep"]

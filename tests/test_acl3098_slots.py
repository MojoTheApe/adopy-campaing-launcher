"""ACL-3098: машинный координатор мест профилей (веб-режим).

Фальшивые часы и память: никакой сети, никакого Multilogin.
"""
from __future__ import annotations

import threading

import pytest

from src.web.profile_slots import MemoryReading
from src.web_gateway.slots import SlotCoordinator, default_server_ceiling

GB = 1024


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, s: float) -> None:
        self.t += s


def coordinator(*, ceiling=4, per_holder=None, ml_limit=None, total_gb=128, free_gb=120,
                clock=None, grace_s=0.0, memory=None, **kw):
    clock = clock or Clock()
    mem = memory or (lambda: MemoryReading(total_mb=total_gb * GB, available_mb=free_gb * GB))
    c = SlotCoordinator(ceiling=ceiling, per_holder_max=per_holder, multilogin_limit=ml_limit,
                        memory=mem, measure=lambda profiles: {}, clock=clock,
                        reattach_grace_s=grace_s, **kw)
    return c, clock


def granted(ans):
    return ans.get("granted") is True


def idle(c, clock, seconds, *lease_ids):
    """Время идёт, дети живы: heartbeat каждые 15 с (как настоящий ребёнок)."""
    left = float(seconds)
    while left > 0:
        step = min(15.0, left)
        clock.advance(step)
        left -= step
        for lid in lease_ids:
            c.heartbeat(lid)


# ── потолок ──────────────────────────────────────────────────────────────

def test_ceiling_never_exceeded_under_30_concurrent_acquires_from_5_holders():
    c, _ = coordinator(ceiling=3, per_holder=3)
    barrier = threading.Barrier(30)
    results = []
    lock = threading.Lock()

    def worker(i):
        barrier.wait()
        ans = c.acquire(holder=f"h{i % 5}", job_id=f"j{i}", profile_id=f"p{i}", account=f"a{i}")
        with lock:
            results.append(ans)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(30)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(1 for r in results if granted(r)) == 3
    assert c.snapshot()["running"] == 3


def test_two_children_never_exceed_ceiling_and_waiters_get_position():
    c, _ = coordinator(ceiling=2, per_holder=2)
    a1 = c.acquire(holder="A", job_id="a1", profile_id="pa1", account="x")
    b1 = c.acquire(holder="B", job_id="b1", profile_id="pb1", account="y")
    a2 = c.acquire(holder="A", job_id="a2", profile_id="pa2", account="x2")
    assert granted(a1) and granted(b1)
    assert not granted(a2)
    assert a2["position"] == 1 and a2["reason"] == "ceiling"
    c.release(a1["lease_id"])
    assert granted(c.acquire(holder="A", job_id="a2", profile_id="pa2", account="x2"))


def test_acquire_is_idempotent_per_job_id():
    c, _ = coordinator(ceiling=2)
    first = c.acquire(holder="A", job_id="j", profile_id="p", account="x")
    again = c.acquire(holder="A", job_id="j", profile_id="p", account="x")
    assert granted(first) and granted(again)
    assert first["lease_id"] == again["lease_id"]
    assert c.snapshot()["running"] == 1


# ── честная очередь ──────────────────────────────────────────────────────

def test_fairness_b_granted_before_a_second():
    # A ждёт 6 заданий и уже держит одно место, B ждёт одно: второе место — B, хотя A ждёт дольше.
    c, clock = coordinator(ceiling=2, per_holder=2)
    assert granted(c.acquire(holder="A", job_id="first", profile_id="p0", account="a"))
    blocker = c.acquire(holder="Z", job_id="z", profile_id="pz", account="z")
    assert granted(blocker)
    for i in range(1, 7):
        c.acquire(holder="A", job_id=f"a{i}", profile_id=f"p{i}", account="a")
        clock.advance(0.1)
    c.acquire(holder="B", job_id="b", profile_id="pb", account="b")
    c.release(blocker["lease_id"])
    assert not granted(c.acquire(holder="A", job_id="a1", profile_id="p1", account="a"))
    assert granted(c.acquire(holder="B", job_id="b", profile_id="pb", account="b"))


def test_fairness_tie_goes_to_the_oldest_request():
    c, clock = coordinator(ceiling=1, per_holder=1)
    hold = c.acquire(holder="Z", job_id="z", profile_id="pz", account="z")
    c.acquire(holder="A", job_id="a", profile_id="pa", account="a")
    clock.advance(1)
    c.acquire(holder="B", job_id="b", profile_id="pb", account="b")
    c.release(hold["lease_id"])
    assert not granted(c.acquire(holder="B", job_id="b", profile_id="pb", account="b"))
    assert granted(c.acquire(holder="A", job_id="a", profile_id="pa", account="a"))


def test_per_holder_cap():
    c, _ = coordinator(ceiling=6, per_holder=2)
    got = [c.acquire(holder="A", job_id=f"a{i}", profile_id=f"p{i}", account="a") for i in range(4)]
    assert [granted(g) for g in got] == [True, True, False, False]
    assert got[2]["reason"] == "holder_cap"
    assert granted(c.acquire(holder="B", job_id="b", profile_id="pb", account="b"))


def test_default_per_holder_cap_is_half_the_ceiling_rounded_up():
    c, _ = coordinator(ceiling=5)
    assert c.per_holder_max == 3
    c1, _ = coordinator(ceiling=1)
    assert c1.per_holder_max == 1


def test_same_profile_is_never_double_granted_and_does_not_block_others():
    c, _ = coordinator(ceiling=4, per_holder=4)
    assert granted(c.acquire(holder="A", job_id="a", profile_id="P", account="acc"))
    second = c.acquire(holder="B", job_id="b", profile_id="P", account="acc")
    assert not granted(second) and second["reason"] == "profile"
    assert granted(c.acquire(holder="B", job_id="b2", profile_id="Q", account="q"))


def test_multilogin_limit_is_respected():
    c, _ = coordinator(ceiling=8, per_holder=8, ml_limit=2)
    got = [c.acquire(holder="A", job_id=f"a{i}", profile_id=f"p{i}", account="a") for i in range(3)]
    assert [granted(g) for g in got] == [True, True, False]
    assert got[2]["reason"] == "multilogin_limit"


# ── память ───────────────────────────────────────────────────────────────

def test_warmup_subtraction_across_holders_grants_exactly_what_fits():
    # 64 ГБ, 92% → держим свободными ~5.1 ГБ; свободно 10 ГБ. Прогревающийся профиль ещё не занял
    # свои 3.5 ГБ, поэтому вычитается: 1-й (5.1 нужно), 2-й (8.6), 3-й (12.1 > 10) — нет.
    c, _ = coordinator(ceiling=10, per_holder=10, total_gb=64, free_gb=10)
    got = [c.acquire(holder=f"h{i}", job_id=f"j{i}", profile_id=f"p{i}", account="a") for i in range(5)]
    assert sum(granted(g) for g in got) == 2
    assert {g["reason"] for g in got if not granted(g)} <= {"memory_low", "order"}


def test_memory_unknown_caps_at_two():
    c, _ = coordinator(ceiling=10, per_holder=10, memory=lambda: None)
    got = [c.acquire(holder=f"h{i}", job_id=f"j{i}", profile_id=f"p{i}", account="a") for i in range(4)]
    assert sum(granted(g) for g in got) == 2


# ── падение ребёнка, release ─────────────────────────────────────────────

def test_crashed_child_heartbeat_expiry_frees_slot_and_next_waiter_is_granted():
    c, clock = coordinator(ceiling=1)
    a = c.acquire(holder="A", job_id="a", profile_id="pa", account="a")
    b = c.acquire(holder="B", job_id="b", profile_id="pb", account="b")
    assert granted(a) and not granted(b)
    for _ in range(3):   # B ждёт и опрашивает, A молчит (упал)
        clock.advance(20)
        b = c.acquire(holder="B", job_id="b", profile_id="pb", account="b")
    assert granted(b)
    assert c.heartbeat(a["lease_id"])["ok"] is False


def test_heartbeat_keeps_lease_alive():
    c, clock = coordinator(ceiling=1)
    a = c.acquire(holder="A", job_id="a", profile_id="pa", account="a")
    for _ in range(10):
        clock.advance(15)
        assert c.heartbeat(a["lease_id"])["ok"] is True
    assert c.snapshot()["running"] == 1


def test_release_is_idempotent():
    c, _ = coordinator(ceiling=1)
    a = c.acquire(holder="A", job_id="a", profile_id="pa", account="a")
    assert c.release(a["lease_id"])["released"] is True
    assert c.release(a["lease_id"])["released"] is False
    assert c.release("no-such-lease")["released"] is False
    assert c.snapshot()["running"] == 0


def test_abandoned_waiter_is_dropped():
    c, clock = coordinator(ceiling=1)
    a = c.acquire(holder="A", job_id="a", profile_id="pa", account="a")
    c.acquire(holder="B", job_id="gone", profile_id="pb", account="b")
    clock.advance(30)
    c.heartbeat(a["lease_id"])
    assert [w["job_id"] for w in c.snapshot()["waiting"]] == []


# ── перезапуск координатора ──────────────────────────────────────────────

def test_restart_reattach_keeps_running_leases_and_grants_nothing_new_during_grace():
    c, clock = coordinator(ceiling=2, grace_s=20.0)
    # Новый координатор (после перезапуска шлюза): ребёнок пере-регистрирует идущее место.
    back = c.reattach(lease_id="L1", holder="A", job_id="a", profile_id="pa", account="a", state="running")
    assert back["ok"] is True
    early = c.acquire(holder="B", job_id="b", profile_id="pb", account="b")
    assert not granted(early) and early["reason"] == "reattach_grace"
    clock.advance(21)
    late = c.acquire(holder="B", job_id="b", profile_id="pb", account="b")
    assert granted(late)
    assert {lease["lease_id"] for lease in c.snapshot()["leases"]} >= {"L1"}
    third = c.acquire(holder="C", job_id="c", profile_id="pc", account="c")
    assert not granted(third) and third["reason"] == "ceiling"


# ── тёплые профили: закрытие по холоду и вытеснение по памяти ────────────

def test_warm_profile_closes_after_idle_minutes():
    c, clock = coordinator(ceiling=2, warm_idle_close_s=15 * 60)
    a = c.acquire(holder="A", job_id="a", profile_id="pa", account="a")
    c.warm(a["lease_id"], kind="convenience")
    idle(c, clock, 14 * 60, a["lease_id"])
    c.tick()
    assert c.heartbeat(a["lease_id"]).get("close") is None
    idle(c, clock, 2 * 60, a["lease_id"])
    c.tick()
    hb = c.heartbeat(a["lease_id"])
    assert hb["close"] == "cold"


def test_reuse_within_idle_window_does_not_reopen_and_marks_running():
    c, clock = coordinator(ceiling=2, warm_idle_close_s=15 * 60)
    a = c.acquire(holder="A", job_id="a", profile_id="pa", account="a")
    c.warm(a["lease_id"], kind="convenience")
    idle(c, clock, 10 * 60, a["lease_id"])
    again = c.acquire(holder="A", job_id="a2", profile_id="pa", account="a")
    assert granted(again) and again["reused_warm"] is True
    snap = c.snapshot()
    assert snap["warm"] == [] and snap["running"] == 1


def test_warm_counts_memory_but_not_ceiling():
    c, _ = coordinator(ceiling=1, per_holder=1)
    a = c.acquire(holder="A", job_id="a", profile_id="pa", account="a")
    c.warm(a["lease_id"], kind="convenience")
    assert granted(c.acquire(holder="B", job_id="b", profile_id="pb", account="b"))


def test_review_window_holds_its_slot_problem_window_does_not():
    c, _ = coordinator(ceiling=1, per_holder=1)
    a = c.acquire(holder="A", job_id="a", profile_id="pa", account="a")
    c.warm(a["lease_id"], kind="review")
    assert c.acquire(holder="B", job_id="b", profile_id="pb", account="b")["reason"] == "ceiling"
    c2, _ = coordinator(ceiling=1, per_holder=1)
    a2 = c2.acquire(holder="A", job_id="a", profile_id="pa", account="a")
    c2.warm(a2["lease_id"], kind="problem")
    assert granted(c2.acquire(holder="B", job_id="b", profile_id="pb", account="b"))


def _pressured(kinds_ages):
    """Тёплые окна заданного вида и возраста, затем память кончилась."""
    state = {"free": 120}
    c, clock = coordinator(ceiling=10, per_holder=10, total_gb=64,
                           memory=lambda: MemoryReading(total_mb=64 * GB, available_mb=state["free"] * GB))
    leases = {}
    for name, kind, held in kinds_ages:
        lease = c.acquire(holder="A", job_id=name, profile_id=f"p-{name}", account=name)
        assert granted(lease)
        c.warm(lease["lease_id"], kind=kind, held=held)
        leases[name] = lease["lease_id"]
        idle(c, clock, 60, *leases.values())
    idle(c, clock, 400, *leases.values())    # все уже не прогреваются
    state["free"] = 4     # ниже запаса 8%: нового профиля не влезает
    return c, clock, leases


def test_memory_pressure_closes_coldest_warm_first_before_refusing():
    c, _, leases = _pressured([("old", "convenience", False), ("new", "convenience", False)])
    ans = c.acquire(holder="B", job_id="b", profile_id="pb", account="b")
    assert not granted(ans) and ans["reason"] in ("memory_low", "below_reserve")
    assert ans.get("closing") == 1
    assert c.heartbeat(leases["old"])["close"] == "pressure"
    assert c.heartbeat(leases["new"]).get("close") is None


def test_stuck_pressure_close_times_out_and_the_next_coldest_is_asked():
    """One window that never closes must not stop eviction for every employee on the machine."""
    from src.web_gateway.slots import PRESSURE_CLOSE_TIMEOUT_S

    c, clock, leases = _pressured([("old", "convenience", False), ("new", "convenience", False)])
    ans = c.acquire(holder="B", job_id="b", profile_id="pb", account="b")
    assert ans.get("closing") == 1 and c.heartbeat(leases["old"])["close"] == "pressure"
    idle(c, clock, PRESSURE_CLOSE_TIMEOUT_S + 15, *leases.values())   # "old" stays open (window busy)
    c.acquire(holder="B", job_id="b", profile_id="pb", account="b")      # the waiter polls again
    assert c.heartbeat(leases["old"]).get("close") is None
    assert c.heartbeat(leases["new"])["close"] == "pressure"


def test_review_problem_and_held_windows_are_never_pressure_evicted():
    c, _, leases = _pressured([("rev", "review", False), ("prob", "problem", False),
                               ("held", "convenience", True)])
    ans = c.acquire(holder="B", job_id="b", profile_id="pb", account="b")
    assert not granted(ans)
    for name in leases:
        assert c.heartbeat(leases[name]).get("close") is None


def test_review_and_problem_close_cold_after_60_min_held_never():
    c, clock = coordinator(ceiling=5, per_holder=5, warm_idle_close_s=15 * 60, kept_idle_close_s=60 * 60)
    rev = c.acquire(holder="A", job_id="r", profile_id="pr", account="r")
    held = c.acquire(holder="A", job_id="h", profile_id="ph", account="h")
    c.warm(rev["lease_id"], kind="review")
    c.warm(held["lease_id"], kind="convenience", held=True)
    both = (rev["lease_id"], held["lease_id"])
    idle(c, clock, 30 * 60, *both)
    c.tick()
    assert c.heartbeat(rev["lease_id"]).get("close") is None
    idle(c, clock, 31 * 60, *both)
    c.tick()
    assert c.heartbeat(rev["lease_id"])["close"] == "cold"
    idle(c, clock, 10 * 3600, held["lease_id"])
    c.tick()
    assert c.heartbeat(held["lease_id"]).get("close") is None


# ── потолок сервера ──────────────────────────────────────────────────────

@pytest.mark.parametrize("total_gb,max_children,expected", [(64, 20, 12), (16, 20, 1), (512, 20, 32), (0, 20, 1)])
def test_default_server_ceiling(total_gb, max_children, expected):
    assert default_server_ceiling(total_gb * GB, max_children) == expected

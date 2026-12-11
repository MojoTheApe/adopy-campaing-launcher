"""ACL-3173 Task 3: the slot coordinator and its child client with buyer holds (fake clock, no network)."""
from __future__ import annotations

import pytest

from src.fb_ads_rpa import profile_lease
from src.web import buyer_holds as bh
from src.web.profile_slots import KEPT_CONVENIENCE, KEPT_PROBLEM, KEPT_REVIEW
from src.web_gateway.children import holder_of
from src.web_gateway.slots import GONE_KEEP_S, SlotCoordinator
from tests.test_acl3098_remote_slots import TOKEN, Transport, remote, slots_with
from tests.test_acl3098_slots import Clock, coordinator, granted

PID = "11111111-2222-4333-8444-555555555555"
PID2 = "66666666-7777-4888-9999-aaaaaaaaaaaa"
BUYER = "buyer@example.com"


def put_hold(pid=PID, email=BUYER):
    h = bh.new_hold(profile_key=pid, account="Acc", email=email, role="buyer")
    with bh.bypass(), profile_lease.profile_lock(pid):
        bh.put(h)
    return h


def warm_lease(c, holder="A", job="j1", pid=PID, kind=KEPT_REVIEW):
    ans = c.acquire(holder=holder, job_id=job, profile_id=pid)
    assert granted(ans)
    c.warm(ans["lease_id"], kind=kind)
    return ans["lease_id"]


def test_drop_profile_marks_warm_gone_and_frees_the_slot_now():
    c, _ = coordinator(ceiling=1, per_holder=1)
    lid = warm_lease(c)                                     # a review window holds the only slot
    assert c.free_slots() == 0
    other = c.acquire(holder="B", job_id="j2", profile_id=PID2)
    assert not granted(other)
    assert c.drop_profile(PID.upper(), "taken") == {"dropped": 1}
    assert lid not in [lease["lease_id"] for lease in c.snapshot()["leases"]]
    assert granted(c.acquire(holder="B", job_id="j2", profile_id=PID2))   # the freed slot went to the waiter


def test_drop_profile_leaves_running_leases_and_other_profiles():
    c, _ = coordinator()
    run = c.acquire(holder="A", job_id="r", profile_id=PID)
    other = warm_lease(c, job="o", pid=PID2)
    assert c.drop_profile(PID) == {"dropped": 0}
    ids = [lease["lease_id"] for lease in c.snapshot()["leases"]]
    assert run["lease_id"] in ids and other in ids


def test_gone_lease_not_counted_in_multilogin_limit_nor_reused_as_warm():
    c, _ = coordinator(ml_limit=1)
    warm_lease(c, kind=KEPT_CONVENIENCE)
    c.drop_profile(PID)
    ans = c.acquire(holder="A", job_id="j2", profile_id=PID2)          # the limit no longer sees it
    assert granted(ans)
    c.release(ans["lease_id"])
    again = c.acquire(holder="A", job_id="j3", profile_id=PID)
    assert granted(again) and again["reused_warm"] is False


def test_heartbeat_and_reattach_of_a_gone_lease_answer_gone_then_forgotten():
    c, clock = coordinator()
    lid = warm_lease(c)
    c.drop_profile(PID, "taken")
    assert c.heartbeat(lid) == {"ok": False, "gone": "taken"}
    assert c.heartbeat(lid) == {"ok": False, "gone": "taken"}           # a lost reply is answered again
    assert c.reattach(lease_id=lid, holder="A", job_id="j1", profile_id=PID, state="warm",
                      kind=KEPT_REVIEW) == {"ok": False, "gone": "taken"}
    clock.advance(GONE_KEEP_S + 1)
    assert c.heartbeat(lid) == {"ok": False, "unknown": True}


def test_waiter_for_held_profile_refused_for_good_and_next_waiter_granted():
    c, _ = coordinator(ceiling=1, per_holder=1)
    busy = c.acquire(holder="A", job_id="j0", profile_id=PID2)
    assert granted(busy)
    first = c.acquire(holder="A", job_id="held-job", profile_id=PID)
    second = c.acquire(holder="B", job_id="next", profile_id="22222222-3333-4444-8555-666666666666")
    assert not granted(first) and not granted(second)
    put_hold()
    c.release(busy["lease_id"])                                        # the queue head is the held one
    assert c.acquire(holder="A", job_id="held-job", profile_id=PID) == {"granted": False, "reason": "held",
                                                                         "final": True}
    assert granted(c.acquire(holder="B", job_id="next", profile_id="22222222-3333-4444-8555-666666666666"))
    assert c.snapshot()["waiting"] == []


def test_new_acquire_for_held_profile_never_queues():
    c, _ = coordinator()
    put_hold()
    assert c.acquire(holder="A", job_id="x", profile_id=PID) == {"granted": False, "reason": "held", "final": True}
    assert c.snapshot()["waiting"] == [] and c.profile_status(PID)["waiting"] == 0


def test_reattach_of_held_profile_refused():
    c, _ = coordinator()
    put_hold()
    ans = c.reattach(lease_id="old", holder="A", job_id="j", profile_id=PID, state="warm", kind=KEPT_REVIEW)
    assert ans["ok"] is False and ans["refused"] == "held" and c.snapshot()["leases"] == []


def test_broken_hold_check_fails_closed_for_that_profile_only():
    def broken(pid):
        if pid == PID:
            raise OSError("disk")
        return False

    c, _ = coordinator(is_held=broken)
    assert c.acquire(holder="A", job_id="x", profile_id=PID)["reason"] == "held"
    assert granted(c.acquire(holder="A", job_id="y", profile_id=PID2))


def test_profile_status_counts_running_waiting_warm():
    c, _ = coordinator(ceiling=1, per_holder=1)
    c.acquire(holder="A", job_id="r", profile_id=PID)
    c.acquire(holder="B", job_id="w", profile_id=PID)
    assert c.profile_status(PID) == {"running": 1, "waiting": 1, "warm": 0}
    assert c.profile_status(PID2) == {"running": 0, "waiting": 0, "warm": 0}


def test_holder_busy_counts_holds():
    c, _ = coordinator()
    me = holder_of(BUYER)
    assert c.holder_busy(me)["holds"] == 0 and c.holder_busy(me)["busy"] is False
    put_hold()
    put_hold(PID2, email="other@example.com")
    got = c.holder_busy(me)
    assert got["busy"] is True and got["holds"] == 1 and got["running"] == 0


def test_holder_busy_fails_closed_when_holds_cannot_be_counted():
    def broken(holder):
        raise OSError("disk")

    c, _ = coordinator(holds_of=broken)
    assert c.holder_busy("abc")["busy"] is True


# ── the child side (RemoteSlots / ProfileSlots) through the real slot server ──

def test_heartbeat_gone_forgets_the_lease_marks_the_job_and_never_reattaches():
    c, _ = coordinator()
    t = Transport(c)
    marked = []
    slots = slots_with(remote(t), on_gone=lambda job_id, why: marked.append((job_id, why)))
    slots.acquire("job-1", PID)
    slots.keep("job-1", "Acc", KEPT_PROBLEM)
    c.drop_profile(PID, "taken")
    t.calls.clear()
    slots._remote.heartbeat_once()
    assert marked == [("job-1", "taken")] and "/slots/reattach" not in t.calls
    assert slots._remote._leases == {} and "job-1" not in slots._running
    t.calls.clear()
    slots._remote.heartbeat_once()
    assert t.calls == []                                               # nothing left to keep alive


def test_lost_gone_reply_then_unknown_still_not_reattached():
    c, clock = coordinator()
    t = Transport(c)
    slots = slots_with(remote(t), on_gone=lambda *a: None)
    slots.acquire("job-1", PID)
    slots.keep("job-1", "Acc", KEPT_REVIEW)
    c.drop_profile(PID)
    put_hold()                                                         # the take wrote the hold first (B3)
    clock.advance(GONE_KEEP_S + 1)                                     # the tombstone is gone too
    closed = []
    slots._remote.on_close = lambda lid, why: closed.append(why)
    slots._remote.heartbeat_once()
    assert c.snapshot()["leases"] == [] and closed and closed[0].endswith(":held")


def test_child_job_for_held_profile_ends_with_the_hold_text():
    c, _ = coordinator()
    slots = slots_with(remote(Transport(c)))
    h = put_hold()
    with pytest.raises(bh.ProfileHeld) as err:
        slots.acquire("job-1", PID)
    assert str(err.value) == h.message() and slots._waiting == {}


def test_remote_profile_status_and_drop_through_the_server():
    c, _ = coordinator()
    rem = remote(Transport(c))
    c.acquire(holder="A", job_id="r", profile_id=PID)
    assert rem.profile_status(PID) == {"running": 1, "waiting": 0, "warm": 0}
    assert rem.drop_profile(PID) is True
    down = Transport(c)
    down.down = True
    rem2 = remote(down)
    assert rem2.profile_status(PID) is None and rem2.drop_profile(PID) is False


def test_new_slot_routes_keep_the_token_rule():
    c, _ = coordinator()
    t = Transport(c, token="wrong")
    assert t("/slots/profile", {"profile_id": PID})[0] == 403
    assert t("/slots/drop-profile", {"profile_id": PID})[0] == 403
    ok = Transport(c)
    assert ok("/slots/profile", {})[0] == 400 and ok("/slots/drop-profile", {})[0] == 400


# ── review fixes (silent-failure-hunter) ──

def test_reattach_gone_through_the_server_is_200_and_the_child_forgets(monkeypatch):
    c, clock = coordinator()
    t = Transport(c)
    rem = remote(t)
    gone = []
    rem.on_gone = lambda lid, why: gone.append(why)
    lid = warm_lease(c)
    rem._leases[lid] = {"job_id": "j1", "profile_id": PID, "account": "", "state": "warm", "kind": KEPT_REVIEW,
                        "held": False}
    c.drop_profile(PID)
    assert t("/slots/reattach", {"lease_id": lid, "holder": "A", "job_id": "j1", "profile_id": PID}) == (
        200, {"ok": False, "gone": "taken"})
    monkeypatch.setattr(c, "heartbeat", lambda lease_id: {"ok": False, "unknown": True})   # lost "gone" reply
    rem.heartbeat_once()
    assert gone == ["taken"] and rem._leases == {}


def test_damaged_hold_record_keeps_the_waiter_waiting_not_failed():
    c, _ = coordinator()
    bh.root().mkdir(parents=True, exist_ok=True)
    bh._path(PID).write_text("{broken", encoding="utf-8")
    first = c.acquire(holder="A", job_id="w", profile_id=PID)
    assert first == {"granted": False, "reason": "held", "position": 1}
    with bh.bypass():
        bh._path(PID).unlink()
    assert granted(c.acquire(holder="A", job_id="w", profile_id=PID))


def test_a_broken_hold_check_makes_the_waiter_wait():
    def broken(pid):
        raise OSError("sharing violation")

    c, _ = coordinator(is_held=broken)
    ans = c.acquire(holder="A", job_id="x", profile_id=PID)
    assert ans["granted"] is False and "final" not in ans


def test_final_answers_are_dropped_on_release():
    c, _ = coordinator(ceiling=1, per_holder=1)
    busy = c.acquire(holder="A", job_id="j0", profile_id=PID2)
    c.acquire(holder="A", job_id="held-job", profile_id=PID)
    put_hold()
    c.release(busy["lease_id"])
    assert "held-job" in c._final
    c.release(job_id="held-job")
    assert c._final == {}

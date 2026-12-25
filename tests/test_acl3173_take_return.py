"""ACL-3173 Task 4: «Открыть у себя» (take_over) and «Вернуть на сервер» (return_hold), fakes only."""
from __future__ import annotations

from uuid import NAMESPACE_URL, uuid5

from datetime import timedelta
from types import SimpleNamespace
import json
import subprocess
import sys
import threading

import pytest

from src.fb_ads_rpa import profile_lease
from src.web import buyer_holds as bh
from src.web import publish_jobs as pj

PID = str(uuid5(NAMESPACE_URL, "acl3173-test-primary"))
BUYER = "buyer@example.com"
OTHER = "other@example.com"


class Coordinator:
    def __init__(self, calls):
        self.calls = calls
        self.status = {"running": 0, "waiting": 0, "warm": 1}
        self.drop_ok = True

    def profile_status(self, pid):
        self.calls.append(("status", pid))
        return self.status

    def drop_profile(self, pid, reason="taken"):
        self.calls.append(("drop", pid, reason))
        if self.drop_ok is None:
            raise OSError("down")
        return self.drop_ok


@pytest.fixture
def rig(monkeypatch):
    calls: list = []
    coord = Coordinator(calls)
    state = SimpleNamespace(calls=calls, coord=coord, stop="closed", gone=True, stop_error=None)
    entry = SimpleNamespace(profile_id=PID, folder_id="folder-1", multilogin_instance="A")
    monkeypatch.setattr(pj, "_take_entry", lambda label: entry if label == "Acc" else None)
    monkeypatch.setattr(pj, "_coordinator", lambda: coord)
    monkeypatch.setattr("src.fb_ads_rpa.mlx_profiles.open_profiles_detailed", lambda: [])
    monkeypatch.setattr(pj, "profile_key_for", lambda label: PID if label == "Acc" else "x")

    def stop(label):
        calls.append(("stop", label))
        assert profile_lease.profile_lock(PID).held_by_current_thread()
        assert bh.get(PID) is None                                   # no hold before the stop returned
        if state.stop_error:
            raise state.stop_error
        return state.stop

    monkeypatch.setattr("src.fb_ads_rpa.rpa_publisher.close_account_profile", stop)
    monkeypatch.setattr(pj, "_profile_gone_on_server", lambda e: calls.append(("probe",)) or state.gone)
    monkeypatch.setattr("src.fb_api.stop_log.record_stop", lambda key: calls.append(("record_stop", key)))
    real_put = bh.put
    monkeypatch.setattr(bh, "put", lambda h: calls.append(("put", h.by_email)) or real_put(h))
    real_audit = bh.audit
    monkeypatch.setattr(bh, "audit", lambda event, **kw: calls.append(("audit", event)) or real_audit(event, **kw))
    monkeypatch.delenv("ACL_MULTI_NODE", raising=False)
    saved = dict(pj._jobs)
    yield state
    pj._jobs.clear()
    pj._jobs.update(saved)


def take(**kw):
    return pj.take_over(kw.pop("account", "Acc"), email=kw.pop("email", BUYER), role=kw.pop("role", "buyer"), **kw)


def names(calls):
    return [c[0] for c in calls]


def test_take_stops_then_drops_slot_then_holds_then_audits(rig):
    status, body = take()
    assert status == 200 and body["held"] is True
    assert names(rig.calls) == ["status", "stop", "record_stop", "probe", "drop", "put", "audit"]
    assert body["profile"] == {"account": "Acc", "profile_id": PID, "folder_id": "folder-1", "workspace": "A"}
    assert body["hold"]["by"] == "buyer" and BUYER not in json.dumps(body)
    assert bh.get(PID).by_email == BUYER


def test_take_copies_the_matching_profile_name_before_close(rig, monkeypatch):
    def profiles():
        assert "stop" not in names(rig.calls)
        return [{"profile_id": "other", "name": "Wrong profile"},
                {"profile_id": PID, "name": "My test profile"}]

    monkeypatch.setattr("src.fb_ads_rpa.mlx_profiles.open_profiles_detailed", profiles)
    status, body = take()
    assert status == 200 and body["profile"]["name"] == "My test profile"
    assert bh.get(PID).profile["name"] == "My test profile"


@pytest.mark.parametrize("error", [RuntimeError("mlx down"), TimeoutError("slow")])
def test_stop_exception_no_hold_plain_error(rig, error):
    rig.stop_error = error
    status, body = take()
    assert (status, body["code"]) == (502, "stop_failed") and body["error"] == pj.TAKE_STOP_FAILED
    assert bh.get(PID) is None and "put" not in names(rig.calls) and "record_stop" in names(rig.calls)


def test_stop_still_running_no_hold(rig):
    rig.stop = "still_running"
    status, body = take()
    assert status == 502 and body["error"] == pj.TAKE_STILL_RUNNING and bh.get(PID) is None


def test_stop_closed_but_launcher_does_not_say_stopped_no_hold(rig):
    rig.gone = False
    status, body = take()
    assert status == 502 and bh.get(PID) is None and "put" not in names(rig.calls)


def test_lease_busy_409_no_stop(rig):
    got, done = threading.Event(), threading.Event()

    def hold_lease():
        with profile_lease.profile_lock(PID):
            got.set()
            done.wait(5)

    t = threading.Thread(target=hold_lease)
    t.start()
    got.wait(5)
    try:
        status, body = take()
    finally:
        done.set()
        t.join(5)
    assert (status, body["code"]) == (409, "busy") and rig.calls == []


def test_active_job_here_409_no_stop(rig):
    pj._jobs["running-1"] = {"account_label": "Acc", "status": "running"}
    status, body = take()
    assert (status, body["code"]) == (409, "busy") and "stop" not in names(rig.calls)


@pytest.mark.parametrize("st,suffix", [({"running": 1, "waiting": 0, "warm": 0}, ""),
                                       ({"running": 0, "waiting": 2, "warm": 0}, " (2 waiting)")])
def test_running_or_waiting_elsewhere_409_no_stop(rig, st, suffix):
    rig.coord.status = st
    status, body = take()
    assert status == 409 and body["error"] == pj.TAKE_BUSY + suffix and "stop" not in names(rig.calls)


@pytest.mark.parametrize("st", [None, {"running": 0}])
def test_coordinator_down_503_no_stop(rig, monkeypatch, st):
    rig.coord.status = st
    status, body = take()
    assert (status, body["code"]) == (503, "queue_down") and "stop" not in names(rig.calls)
    monkeypatch.setattr(pj, "_coordinator", lambda: None)
    assert take()[0] == 503


def test_second_press_same_user_idempotent_no_second_stop(rig):
    first = take()[1]
    rig.calls.clear()
    status, body = take(email=BUYER.upper())
    assert status == 200 and body["hold"]["taken_at"] == first["hold"]["taken_at"] and rig.calls == []


def test_double_click_concurrent_one_stop(rig):
    barrier = threading.Barrier(2)
    out = []

    def press():
        barrier.wait(5)
        out.append(take())

    threads = [threading.Thread(target=press) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert names(rig.calls).count("stop") == 1 and names(rig.calls).count("put") == 1
    codes = sorted(s for s, _ in out)
    assert codes in ([200, 200], [200, 409])


def test_other_user_holds_409(rig):
    take(email=OTHER)
    rig.calls.clear()
    status, body = take()
    assert status == 409 and body["error"].startswith("Already with buyer other until ") and rig.calls == []


def test_not_my_account_403_for_everyone(rig):
    for role in ("buyer", "admin"):
        status, body = take(account="Nope", role=role)
        assert (status, body["code"]) == (403, "forbidden") and body["error"] == pj.TAKE_NOT_MINE
    assert take(email="")[0] == 403 and rig.calls == []


def test_two_servers_refused(rig, monkeypatch):
    monkeypatch.setenv("ACL_MULTI_NODE", "1")
    status, body = take()
    assert (status, body["code"]) == (409, "multi_node") and body["error"] == pj.TAKE_MULTI_NODE
    assert rig.calls == []


def test_hold_write_fails_after_stop_500_no_hold(rig, monkeypatch):
    def boom(hold):
        rig.calls.append(("put",))
        raise OSError("disk full")

    monkeypatch.setattr(bh, "put", boom)
    status, body = take()
    assert (status, body["code"]) == (500, "save_failed") and body["error"] == pj.TAKE_SAVE_FAILED
    assert bh.get(PID) is None and "drop" in names(rig.calls)


@pytest.mark.parametrize("drop", [False, None])
def test_unconfirmed_slot_release_does_not_activate_a_hold(rig, drop):
    rig.coord.drop_ok = drop
    status, body = take()
    assert (status, body["code"]) == (503, "queue_down")
    assert bh.get(PID) is None and "put" not in names(rig.calls)


def test_kept_problem_window_marker_copied_and_job_closed(rig, monkeypatch):
    released = []
    monkeypatch.setattr(pj._slots, "release", lambda job_id: released.append(job_id))
    pj._jobs["kept-1"] = {"account_label": "Acc", "status": "done", "kept_kind": "problem", "profile_closed": False,
                          "profile_problem": {"kind": "checkpoint", "reason": "Meta asked to confirm",
                                              "next": "Confirm in the window"},
                          "step": "Ad set 2", "done": 1, "total": 3, "errors": [], "creative_notices": []}
    status, body = take(job_id="kept-1")
    problem = body["hold"]["problem"]
    assert status == 200 and problem["problem_reason"] == "Meta asked to confirm" and problem["done"] == 1
    assert problem["kind"] == "problem" and problem["total"] == 3 and problem["step"] == "Ad set 2"
    assert pj._jobs["kept-1"]["profile_closed"] is True and released == ["kept-1"]
    assert bh.get(PID).job_id == "kept-1"


def test_marker_survives_child_restart(rig, tmp_path):
    take()
    code = ("import json,sys; from pathlib import Path; from src.fb_ads_rpa import profile_lease as pl; "
            "pl._lease_root=lambda: Path(sys.argv[1]); from src.web import buyer_holds as bh; "
            "h=bh.get(sys.argv[2]); print(json.dumps(h.public()))")
    out = subprocess.run([sys.executable, "-c", code, str(profile_lease._lease_root()), PID],
                         capture_output=True, text=True, timeout=60, cwd=".")
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout)["by"] == "buyer"


def test_return_by_holder_clears_and_audits(rig):
    take()
    status, body = pj.return_hold(PID, email=BUYER)
    assert status == 200 and body["held"] is False and bh.get(PID) is None
    assert [r["event"] for r in bh.audit_lines()] == ["take", "return"]


def test_return_when_not_held_idempotent(rig):
    assert pj.return_hold(PID, email=BUYER) == (200, {"ok": True, "held": False})


def test_return_by_other_buyer_403_admin_ok(rig):
    take()
    status, body = pj.return_hold(PID, email=OTHER, role="buyer")
    assert (status, body["code"]) == (403, "forbidden") and bh.get(PID) is not None
    assert pj.return_hold(PID, email=OTHER, role="admin")[0] == 200 and bh.get(PID) is None


def test_return_checks_the_holder_again_under_the_lease(rig, monkeypatch):
    from dataclasses import replace

    assert take()[0] == 200
    read = bh.get
    replacement = replace(read(PID), by_email=OTHER)

    def get(key):
        return replacement if profile_lease.profile_lock(PID).held_by_current_thread() else read(key)

    def unexpected_delete(key):
        pytest.fail("An earlier holder cannot delete a replacement hold")

    monkeypatch.setattr(bh, "get", get)
    monkeypatch.setattr(bh, "delete", unexpected_delete)
    assert pj.return_hold(PID, email=BUYER, role="buyer")[0] == 403


def test_admin_return_any_and_damaged_hold(rig):
    bh.root().mkdir(parents=True, exist_ok=True)
    bh._path(PID).write_text("{broken", encoding="utf-8")
    assert pj.return_hold(PID, email=BUYER, role="buyer")[0] == 403
    assert pj.return_hold(PID, email="admin@example.com", role="admin", any_holder=True)[0] == 200
    assert not bh._path(PID).exists()


def test_only_return_allows_next_open_expiry_keeps_it_blocked(rig, monkeypatch):
    take()
    with pytest.raises(bh.ProfileHeld):
        with profile_lease.profile_lock(PID):
            pass
    pj.return_hold(PID, email=BUYER)
    with profile_lease.profile_lock(PID):
        pass
    take()
    later = bh.now() + timedelta(hours=9)
    monkeypatch.setattr(bh, "now", lambda: later)
    with pytest.raises(bh.ProfileHeld):
        with profile_lease.profile_lock(PID):
            pass


def test_mark_taken_sets_notice_once_per_job(rig):
    pj._jobs["k"] = {"account_label": "Acc", "status": "done", "kept_kind": "review", "profile_closed": False,
                     "errors": [], "creative_notices": []}
    pj._mark_taken("k")
    assert pj._jobs["k"]["profile_closed"] is True
    pj._mark_taken("missing")


# ── review gaps (pr-test-analyzer) ──

@pytest.mark.parametrize("answer,gone", [("stopped", True), ("running", False), (None, False), (OSError, False)])
def test_profile_gone_probe_real_mapping(monkeypatch, answer, gone):
    from src.fb_api import warm

    asked = []

    def state(pid, instance):
        asked.append((pid, instance))
        if answer is OSError:
            raise OSError("launcher down")
        return answer

    monkeypatch.setattr(warm, "_default_lock_state", state)
    entry = SimpleNamespace(profile_id=PID, multilogin_instance="B")
    assert pj._profile_gone_on_server(entry) is gone and asked == [(PID, "B")]
    asked.clear()
    pj._profile_gone_on_server(SimpleNamespace(profile_id=PID, multilogin_instance=""))
    assert asked == [(PID, "A")]


def test_problem_marker_survives_child_restart(rig, monkeypatch):
    monkeypatch.setattr(pj._slots, "release", lambda job_id: None)
    pj._jobs["kept-1"] = {"account_label": "Acc", "status": "done", "kept_kind": "problem", "profile_closed": False,
                          "profile_problem": {"kind": "checkpoint", "reason": "Meta asked to confirm"},
                          "step": "Ad set 2", "done": 1, "total": 3, "errors": [], "creative_notices": []}
    assert take(job_id="kept-1")[0] == 200
    code = ("import json,sys; from pathlib import Path; from src.fb_ads_rpa import profile_lease as pl; "
            "pl._lease_root=lambda: Path(sys.argv[1]); from src.web import buyer_holds as bh; "
            "print(json.dumps(bh.get(sys.argv[2]).public()))")
    out = subprocess.run([sys.executable, "-c", code, str(profile_lease._lease_root()), PID],
                         capture_output=True, text=True, timeout=60, cwd=".")
    assert out.returncode == 0, out.stderr
    problem = json.loads(out.stdout)["problem"]
    assert problem["problem_reason"] == "Meta asked to confirm" and problem["step"] == "Ad set 2"
    assert (problem["done"], problem["total"], problem["job_id"]) == (1, 3, "kept-1")


def test_another_process_holding_the_lease_makes_the_take_busy(rig):
    code = ("import sys; from pathlib import Path; from src.fb_ads_rpa import profile_lease as pl; "
            "pl._lease_root=lambda: Path(sys.argv[1]); lease=pl.profile_lock(sys.argv[2]); lease.acquire(); "
            "print('ready', flush=True); sys.stdin.readline()")
    proc = subprocess.Popen([sys.executable, "-c", code, str(profile_lease._lease_root()), PID],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, cwd=".")
    try:
        assert proc.stdout.readline().strip() == "ready"
        status, body = take()
        assert (status, body["code"]) == (409, "busy") and rig.calls == [] and bh.get(PID) is None
    finally:
        proc.communicate("\n", timeout=30)


def test_return_answers_busy_while_the_lease_is_used(rig):
    take()
    got, done = threading.Event(), threading.Event()

    def hold_lease():
        with bh.bypass(), profile_lease.profile_lock(PID):
            got.set()
            done.wait(5)

    t = threading.Thread(target=hold_lease)
    t.start()
    got.wait(5)
    try:
        assert pj.return_hold(PID, email=BUYER)[0] == 409 and bh.get(PID) is not None
    finally:
        done.set()
        t.join(5)


def test_the_real_queue_marks_a_dropped_kept_job_taken(rig):
    slots = pj._make_slots(None)
    pj._jobs["k2"] = {"account_label": "Acc", "status": "done", "kept_kind": "review", "profile_closed": False,
                      "errors": [], "creative_notices": []}
    slots._on_gone("k2", "taken")
    assert pj._jobs["k2"]["profile_closed"] is True


def test_idle_close_of_a_taken_account_counts_as_closed(rig):
    take()
    res = pj._stop_idle_profile("Acc", PID, busy_msg="busy")
    assert res == {"ok": True, "held": True}


def test_taken_notice_once_even_when_take_and_gone_both_mark(rig):
    pj._jobs["k3"] = {"account_label": "Acc", "status": "done", "kept_kind": "review", "profile_closed": False,
                      "errors": [], "creative_notices": []}
    pj._mark_taken("k3")
    pj._mark_taken("k3")
    assert pj._jobs["k3"]["creative_notices"].count(pj.TAKEN_NOTICE) == 1


def test_dolphin_account_refused_plainly(rig, monkeypatch):
    monkeypatch.setattr(pj, "profile_key_for", lambda label: "dolphin:42")
    status, body = take()
    assert (status, body["code"]) == (409, "unsupported") and rig.calls == []


@pytest.fixture
def coordinated(rig, monkeypatch):
    from src.web import operational_auth, profile_ownership
    grant = SimpleNamespace(actor=BUYER, owner=BUYER)
    monkeypatch.setattr(profile_ownership, "enabled", lambda: True)
    monkeypatch.setattr(operational_auth, "current_grant", lambda: grant)
    monkeypatch.setattr(operational_auth, "verify_entry", lambda *args: rig.calls.append(("authorize",)))
    def begin(actual, target):
        assert actual is grant and target == "device:fixture"
        assert profile_lease.profile_lock(PID).held_by_current_thread()
        rig.calls.append(("begin",))
        return 2
    def finish(actual, epoch, target):
        assert actual is grant and epoch == 2 and target == "device:fixture"
        assert bh.get(PID) is not None
        rig.calls.append(("finish",))
        return 3
    monkeypatch.setattr(profile_ownership, "begin_handoff", begin)
    monkeypatch.setattr(profile_ownership, "confirm_server_close", finish)
    return rig


def test_managed_handoff_requires_device_and_proves_stop_before_grant(coordinated):
    assert take()[0] == 409
    assert coordinated.calls == []
    status, body = take(trusted_device_owner="device:fixture")
    assert status == 200 and body["ownership_epoch"] == 3
    assert names(coordinated.calls) == [
        "status", "authorize", "begin", "stop", "record_stop", "probe", "drop", "put", "audit", "finish"]
    assert pj.return_hold(PID, email=BUYER)[0] == 409
    assert bh.get(PID) is not None


def test_managed_ambiguous_stop_never_grants_recipient(coordinated):
    coordinated.gone = False
    assert take(trusted_device_owner="device:fixture")[0] == 502
    assert names(coordinated.calls) == ["status", "authorize", "begin", "stop", "record_stop", "probe"]

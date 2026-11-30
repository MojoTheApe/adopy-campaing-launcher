"""ACL-2975: a closing profile is looked at every second (local process only), budgets unchanged.

Fake clocks and fakes only: no Multilogin, no Meta.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.fb_api import open_timing, warm
from src.fb_api import profile as prof
from tests.test_acl1812_warm_sessions import PID, Rig

REAL_TIMER = open_timing.OpenTimer


def _entry():
    return SimpleNamespace(profile_id=PID, folder_id="F", multilogin_instance="A", ad_account_id="act_1")


def test_poll_intervals_are_one_second_and_budgets_are_unchanged():
    assert prof.CLOSING_POLL_S == 1.0 and warm.CLOSING_LOOK_S == 1.0
    assert warm.CLOSE_WAIT_S == 120.0 and prof.CLOSING_WAIT_S == 30.0
    assert warm.CLOSE_POLL_S == 3.0   # _release_after_lock talks to the local MLX launcher: stays 3 s


def test_warm_wait_goes_on_within_one_second_of_the_process_disappearing(tmp_path):
    rig = Rig(tmp_path)
    rig.scan_result[PID] = ("closing", None)
    gone_at = 2.4          # fake seconds after the wait began
    began = [None]
    looks: list[float] = []
    calls = {"lock": 0, "release": 0}

    def sleep(seconds):
        rig.now[0] += seconds
        if began[0] is None:
            began[0] = rig.now[0] - seconds
        if rig.now[0] - began[0] >= gone_at:
            rig.scan_result[PID] = ("none", None)

    orig_scan = rig.reg._scan

    def scan(ids):
        looks.append(rig.now[0])
        return orig_scan(ids)

    rig.reg._sleep = sleep
    rig.reg._scan = scan
    rig.reg._lock_state = lambda *a: calls.__setitem__("lock", calls["lock"] + 1)
    rig.reg._release_lock = lambda *a: calls.__setitem__("release", calls["release"] + 1)
    result = rig.reg.open_one("Acc", _entry())
    assert result["ok"] and len(rig.started) == 1
    seen_at = looks[-1] - began[0]
    assert gone_at <= seen_at < gone_at + 1.0 + 1e-9, "noticed within 1 s of the process disappearing"
    assert calls == {"lock": 0, "release": 0}, "no Multilogin call while waiting"


def test_warm_wait_total_limit_is_the_same(tmp_path):
    rig = Rig(tmp_path)
    rig.scan_result[PID] = ("closing", None)
    start = rig.now[0]
    rig.reg._sleep = lambda s: rig.now.__setitem__(0, rig.now[0] + s)
    result = rig.reg.open_one("Acc", _entry())
    assert result["code"] == "profile_closing"
    assert rig.now[0] - start <= warm.CLOSE_WAIT_S + warm.CLOSING_LOOK_S


def test_profile_closing_loop_looks_every_second_and_keeps_its_budget():
    slept: list[float] = []
    with pytest.raises(prof.ProfileError):
        prof.open_profile(PID, "", "A", local_probe=lambda pid: ("closing", 1),
                          launcher_factory=lambda inst: pytest.fail("MLX must not be asked"),
                          sleep=slept.append)
    assert set(slept) == {1.0} and sum(slept) == prof.CLOSING_WAIT_S


def test_profile_closing_loop_goes_on_after_the_process_is_gone_with_no_mlx_call():
    answers = iter([("closing", 1), ("closing", 1), ("closing", 1), ("none", None)])
    slept: list[float] = []

    class Launcher:
        config = None

        def start_profile(self, folder, pid, headless=False):
            return SimpleNamespace(port=7777, folder_id="f", ws_endpoint=None, newly_started=True)

    import src.fb_api.profile as p
    orig = p.running_state
    p.running_state = lambda launcher, pid: ("not_running", None)
    try:
        got = prof.open_profile(PID, "", "A", local_probe=lambda pid: next(answers),
                                launcher_factory=lambda inst: Launcher(), sleep=slept.append)
    finally:
        p.running_state = orig
    assert got.port == "7777" and slept == [1.0, 1.0, 1.0]


def test_adopt_after_abort_looks_every_second_with_the_same_budget():
    slept: list[float] = []
    with pytest.raises(prof.ProfileError):
        prof._adopt_after_abort(PID, lambda pid: ("no_port", None), slept.append)
    assert set(slept) == {1.0} and sum(slept) == prof.CLOSING_WAIT_S
    states = iter([("closing", None), ("port", 4321)])
    slept.clear()
    assert prof._adopt_after_abort(PID, lambda pid: next(states), slept.append) == 4321
    assert slept == [1.0]


def test_the_closing_wait_is_its_own_step_in_the_open_event(monkeypatch):
    import src.acl_event_log as log
    events = []
    monkeypatch.setattr(log, "emit", lambda t, p=None, **kw: events.append(p))
    now = [100.0]
    from src.fb_ads_rpa import profile_proxy_gate as gate
    monkeypatch.setattr(gate, "ensure_profile_has_proxy", lambda *a, **k: None)
    timer = REAL_TIMER("Acc", "A", "warm", clock=lambda: now[0])
    answers = iter([("closing", 1)] * 4 + [("port", 4321)])

    def sleep(s):
        now[0] += s

    with open_timing.activate(timer):
        prof.open_profile(PID, "", "A", local_probe=lambda pid: next(answers), sleep=sleep)
    timer.emit("started")
    assert events[-1]["steps"]["closing_wait"] == 4.0


def test_the_warm_closing_wait_is_its_own_step(monkeypatch, tmp_path):
    import src.acl_event_log as log
    events = []
    monkeypatch.setattr(log, "emit", lambda t, p=None, **kw: events.append(p))
    rig = Rig(tmp_path)
    rig.scan_result[PID] = ("closing", None)
    monkeypatch.setattr(open_timing, "OpenTimer",
                        lambda account, slot, path: REAL_TIMER(account, slot, path, clock=lambda: rig.now[0]))

    def sleep(s):
        rig.now[0] += s
        rig.scan_result[PID] = ("none", None)

    rig.reg._sleep = sleep
    rig.reg.open_one("Acc", _entry())
    assert events[-1]["steps"]["closing_wait"] == 1.0

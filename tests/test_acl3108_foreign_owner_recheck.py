"""ACL-3108: a warm profile kept by a dashboard that has since died is usable again without a restart.

`WarmRegistry._load` remembers a profile kept warm by another live dashboard process (`_foreign`). Before
ACL-3108 that verdict was never re-checked, so once the neighbour stopped the profile stayed refused with
`other_dashboard` until ACL was restarted. Now `_adopt` and `_reopen_manual` re-check the owner at every
refusal with `pid_alive(owner_pid, owner_started)`; a live neighbour is refused exactly as before.

Fakes only: no psutil, no Multilogin, no CDP, no network.
"""
from __future__ import annotations

import json
import socket

import pytest

from src.fb_api import warm
from src.fb_api.connection import confirmed_reopen
from tests.test_acl1812_warm_sessions import ACT, PID, FakeQueue, Rig, _s90, entry
from src.web import profile_slots as ps

NEIGHBOUR = 424242
STARTED = 5.0
ADOPT_REFUSAL = ("This profile is kept warm by another dashboard window on this computer. "
                 "Use that window, or close it first. Nothing was changed.")
REOPEN_REFUSAL = "Another dashboard owns this profile; nothing was changed."


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*_a, **_kw):
        raise AssertionError("ACL-3108 tests must not touch the network")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)


@pytest.fixture(autouse=True)
def _no_restart_cooldown(monkeypatch):
    monkeypatch.setenv("ACL_PROFILE_RESTART_COOLDOWN_S", "0")


class Liveness:
    """Strict fake of `_pid_alive`: alive only for the exact (pid, start time) pairs, and it records calls."""

    def __init__(self, *alive):
        self.alive = set(alive)
        self.calls: list[tuple[int, float]] = []

    def __call__(self, pid, created):
        self.calls.append((pid, created))
        return (pid, created) in self.alive


def neighbour_rig(tmp_path, alive: Liveness) -> Rig:
    """A store record kept by dashboard 424242 (started at 5.0, robot tab "T-theirs"), loaded by our registry."""
    first = Rig(tmp_path)
    first.warm_up()
    path = first.store._file()
    data = json.loads(path.read_text(encoding="utf-8"))
    data["profiles"][PID].update(owner_pid=NEIGHBOUR, owner_started=STARTED, target_id="T-theirs")
    path.write_text(json.dumps(data), encoding="utf-8")
    rig = Rig(tmp_path)
    rig.reg = warm.WarmRegistry(
        store=rig.store, wall=lambda: rig.now[0], scan=rig._scan, tab_factory=rig._tab,
        start_profile=rig._start, close_window=rig._stop, slot_queue=lambda: FakeQueue(rig),
        gate=rig.gate, sleep=rig._sleep_fake, cpu=lambda: 10.0, stops=rig.stops,
        pid_alive=alive,
        pending_close=lambda pid: rig.pending.pop(pid, None),
        pending_restore=lambda pid, prev: rig.pending.setdefault(pid, prev),
        memory=lambda: ps.MemoryReading(64000, 40000), settings=lambda: _s90(), usage=None,
        mono=lambda: rig.now[0] - 1_800_000_000.0)
    assert PID in rig.reg._foreign and not rig.reg.is_warm(PID), "the neighbour is alive at load"
    alive.calls.clear()
    return rig


def stored(rig: Rig) -> dict:
    return rig.store.load()["profiles"][PID]


# ───────────────────────── a dead neighbour frees the profile ─────────────────────────

def test_owner_dead_after_load_adopt_succeeds_without_restart(tmp_path):
    alive = Liveness((NEIGHBOUR, STARTED))
    rig = neighbour_rig(tmp_path, alive)
    alive.alive.clear()
    rig.scan_result[PID] = ("port", 9333)
    res = rig.reg.open_one("Acc", entry())
    assert res["ok"] is True and res["code"] == "adopted", res
    assert rig.reg.is_warm(PID)
    assert PID not in rig.reg._foreign
    assert stored(rig)["owner_pid"] == rig.reg._me[0]


def test_owner_dead_after_load_manual_reopen_proceeds(tmp_path):
    alive = Liveness((NEIGHBOUR, STARTED))
    rig = neighbour_rig(tmp_path, alive)
    alive.alive.clear()
    rig.scan_result[PID] = ("no_port", None)
    with confirmed_reopen(True):
        res = rig.reg.open_one("Acc", entry())
    assert res["ok"] is True, res
    assert rig.stopped == ["Acc"] and len(rig.started) == 1


# ───────────────────────── a live neighbour is refused exactly as before ─────────────────────────

def test_owner_alive_adopt_is_refused_as_today(tmp_path):
    alive = Liveness((NEIGHBOUR, STARTED))
    rig = neighbour_rig(tmp_path, alive)
    rig.scan_result[PID] = ("port", 9333)
    res = rig.reg.open_one("Acc", entry())
    assert res["ok"] is False and res["code"] == "other_dashboard"
    assert res["message"] == ADOPT_REFUSAL
    assert rig.reg.is_warm(PID) is False and PID in rig.reg._foreign
    kept = stored(rig)
    assert (kept["owner_pid"], kept["owner_started"], kept["target_id"]) == (NEIGHBOUR, STARTED, "T-theirs")
    assert rig.started == [] and rig.stopped == [] and rig.tabs == []
    assert PID not in rig.reg._dead_targets, "a live neighbour's tab is never queued for closing"


def test_owner_alive_manual_reopen_is_refused_and_stops_nothing(tmp_path):
    alive = Liveness((NEIGHBOUR, STARTED))
    rig = neighbour_rig(tmp_path, alive)
    rig.scan_result[PID] = ("no_port", None)
    with confirmed_reopen(True):
        res = rig.reg.open_one("Acc", entry())
    assert res["ok"] is False and res["code"] == "other_dashboard"
    assert res["message"] == REOPEN_REFUSAL
    assert rig.stopped == [] and rig.started == []
    assert stored(rig)["owner_pid"] == NEIGHBOUR and PID in rig.reg._foreign
    assert PID not in rig.reg._dead_targets


# ───────────────────────── pid reuse, every press, the dead tab ─────────────────────────

def test_reused_pid_with_another_start_time_is_dead(tmp_path):
    alive = Liveness((NEIGHBOUR, STARTED))
    rig = neighbour_rig(tmp_path, alive)
    alive.alive = {(NEIGHBOUR, 9.0)}          # same pid, another process
    rig.scan_result[PID] = ("port", 9333)
    res = rig.reg.open_one("Acc", entry())
    assert res["ok"] is True and res["code"] == "adopted", res
    assert (NEIGHBOUR, STARTED) in alive.calls, "the record's start time reaches pid_alive"


def test_liveness_is_checked_at_every_refusal(tmp_path):
    alive = Liveness((NEIGHBOUR, STARTED))
    rig = neighbour_rig(tmp_path, alive)
    rig.scan_result[PID] = ("port", 9333)
    first = rig.reg.open_one("Acc", entry())
    assert first["code"] == "other_dashboard"
    alive.alive.clear()
    second = rig.reg.open_one("Acc", entry())
    assert second["ok"] is True and second["code"] == "adopted", second
    assert len(alive.calls) >= 2


def test_dead_owner_tab_becomes_stale_target_of_our_session(tmp_path):
    alive = Liveness((NEIGHBOUR, STARTED))
    rig = neighbour_rig(tmp_path, alive)
    alive.alive.clear()
    rig.scan_result[PID] = ("port", 9333)
    assert rig.reg.open_one("Acc", entry())["ok"] is True
    rig.checkout(act=ACT).release()
    assert rig.tabs and rig.tabs[0].closed_targets == ["T-theirs"], "the dead dashboard's robot tab is closed"
    assert PID not in rig.reg._dead_targets


def test_owner_pid_equal_to_this_process_is_not_foreign(tmp_path):
    rig = Rig(tmp_path)
    rig.reg._foreign[PID] = {"owner_pid": rig.reg._me[0], "owner_started": rig.reg._me[1]}
    rig.alive_pids = {rig.reg._me[0]}
    rig.scan_result[PID] = ("port", 9333)
    res = rig.reg.open_one("Acc", entry())
    assert res["ok"] is True and res["code"] == "adopted", res


def test_helper_tolerates_a_concurrent_register(tmp_path):
    rig = Rig(tmp_path)
    rig.reg._foreign[PID] = {"owner_pid": NEIGHBOUR, "owner_started": STARTED}
    rig.alive_pids = {NEIGHBOUR}
    rig.reg.register(PID, account="Acc", port=9333, dashboard_started=False)
    assert rig.reg._foreign_owner_live(PID) is False

    calls = []
    rig.reg._pid_alive = lambda pid, c: calls.append(pid) or True
    assert rig.reg._foreign_owner_live("unknown") is False
    assert calls == []


def test_liveness_is_checked_at_every_manual_reopen_refusal(tmp_path):
    alive = Liveness((NEIGHBOUR, STARTED))
    rig = neighbour_rig(tmp_path, alive)
    rig.scan_result[PID] = ("no_port", None)
    with confirmed_reopen(True):
        first = rig.reg.open_one("Acc", entry())
        assert first["code"] == "other_dashboard" and rig.stopped == []
        alive.alive.clear()
        second = rig.reg.open_one("Acc", entry())
    assert second["ok"] is True, second
    assert rig.stopped == ["Acc"] and len(rig.started) == 1


def test_dead_owner_tab_survives_a_refusal_for_another_reason(tmp_path):
    alive = Liveness((NEIGHBOUR, STARTED))
    rig = neighbour_rig(tmp_path, alive)
    alive.alive.clear()
    rig.scan_result[PID] = ("port", 9333)
    rig.others = True                         # another job holds the profile: refused for that reason
    first = rig.reg.open_one("Acc", entry())
    assert first["ok"] is False and first["code"] != "other_dashboard", first
    assert PID not in rig.reg._foreign and rig.reg._dead_targets[PID] == "T-theirs"
    kept = stored(rig)
    assert kept["owner_pid"] == NEIGHBOUR and kept["target_id"] == "T-theirs", "a refusal leaves the record alone"
    rig.others = False
    assert rig.reg.open_one("Acc", entry())["code"] == "adopted"
    rig.checkout(act=ACT).release()
    assert rig.tabs[0].closed_targets == ["T-theirs"]


# ───────────────────────── a restarted neighbour is still a neighbour ─────────────────────────

RESTARTED = 515151


def restarted_neighbour(tmp_path) -> tuple[Rig, Liveness]:
    """We loaded dashboard 424242 as the owner; it stopped and a restarted one (515151) took the profile since."""
    alive = Liveness((NEIGHBOUR, STARTED))
    rig = neighbour_rig(tmp_path, alive)
    path = rig.store._file()
    data = json.loads(path.read_text(encoding="utf-8"))
    data["profiles"][PID].update(owner_pid=RESTARTED, owner_started=7.0, target_id="T-new")
    path.write_text(json.dumps(data), encoding="utf-8")
    alive.alive = {(RESTARTED, 7.0)}
    return rig, alive


def test_restarted_neighbour_keeps_the_profile_on_adopt(tmp_path):
    rig, _alive = restarted_neighbour(tmp_path)
    rig.scan_result[PID] = ("port", 9333)
    res = rig.reg.open_one("Acc", entry())
    assert res["ok"] is False and res["code"] == "other_dashboard" and res["message"] == ADOPT_REFUSAL
    assert rig.reg.is_warm(PID) is False and PID not in rig.reg._dead_targets
    kept = stored(rig)
    assert (kept["owner_pid"], kept["target_id"]) == (RESTARTED, "T-new")


def test_restarted_neighbour_keeps_the_profile_on_manual_reopen(tmp_path):
    rig, _alive = restarted_neighbour(tmp_path)
    rig.scan_result[PID] = ("no_port", None)
    with confirmed_reopen(True):
        res = rig.reg.open_one("Acc", entry())
    assert res["ok"] is False and res["code"] == "other_dashboard" and res["message"] == REOPEN_REFUSAL
    assert rig.stopped == [] and rig.started == []
    assert stored(rig)["owner_pid"] == RESTARTED


def test_restarted_neighbour_that_stops_too_frees_the_profile_and_its_tab(tmp_path):
    rig, alive = restarted_neighbour(tmp_path)
    rig.scan_result[PID] = ("port", 9333)
    assert rig.reg.open_one("Acc", entry())["code"] == "other_dashboard"
    alive.alive.clear()
    assert rig.reg.open_one("Acc", entry())["code"] == "adopted"
    rig.checkout(act=ACT).release()
    assert rig.tabs[0].closed_targets == ["T-new"]

"""ACL-2972: the per-open `profile.open` event names every wait (clocks only, fake clocks here).

No Multilogin, no Meta, no disk of the machine: fake registry hooks move one fake clock.
"""
from __future__ import annotations

import contextlib
import json
from types import SimpleNamespace

import pytest

from src.fb_ads_rpa import profile_proxy_gate as gate
from src.fb_api import launch, mlx_session, open_timing, stop_log, warm
from src.fb_api import profile as prof
from src.meta_campaign_agent.multilogin_launcher import MultiloginLauncherError, StartedProfile

PID = "profile-fake-id"
REAL_TIMER = open_timing.OpenTimer
FOLDER = "folder-fake-id"


@pytest.fixture
def events(monkeypatch):
    got = []
    import src.acl_event_log as log
    monkeypatch.setattr(log, "emit", lambda t, p=None, **kw: got.append((t, p, kw)))
    return got


@pytest.fixture
def clock(monkeypatch):
    now = [100.0]
    real = REAL_TIMER
    monkeypatch.setattr(open_timing, "OpenTimer",
                        lambda account, slot, path: real(account, slot, path, clock=lambda: now[0]))
    return now


@pytest.fixture
def quiet(monkeypatch):
    monkeypatch.setattr(gate, "ensure_profile_has_proxy", lambda *a, **k: None)
    monkeypatch.setattr(prof, "running_state", lambda l, p: ("not_running", None))
    monkeypatch.setattr(stop_log, "wait_or_refusal", lambda *a, **k: "")
    monkeypatch.setattr(launch, "_record", lambda *a, **k: None)
    monkeypatch.setattr(launch, "_PACER", launch.StartPacer(limit=lambda: 0))
    monkeypatch.setattr(mlx_session, "note_failure", lambda *a, **k: None)
    monkeypatch.setattr(warm, "_proxy_refusal", lambda *a: "")


class _Queue:
    def __init__(self, now):
        self.now = now

    def acquire(self, slot_id, pid, **kw):
        self.now[0] += 2.0
        return {"ok": True}

    def release(self, slot_id):
        pass

    def holds(self, *a):
        return False


@contextlib.contextmanager
def _lease_cm(now):
    now[0] += 1.0
    yield None


def _registry(tmp_path, now, start):
    stops = SimpleNamespace(refusal=lambda *a: "", restart_wait_s=lambda p: 0.0, record=lambda p: None)
    reg = warm.WarmRegistry(store=warm.WarmStore(tmp_path / "w.json"),
                            scan=lambda ids: {i: ("none", None) for i in ids},
                            start_profile=start, slot_queue=lambda: _Queue(now), stops=stops,
                            memory=lambda: None, sleep=lambda s: None, mono=lambda: now[0], wall=lambda: now[0])
    real_register = reg.register

    def register(*a, **k):
        now[0] += 0.5
        return real_register(*a, **k)

    reg.register = register
    reg._wait_for_memory = lambda cancelled: (now.__setitem__(0, now[0] + 3.0), "")[1]
    reg._wait_start_turn = lambda pid, cancelled, job: (now.__setitem__(0, now[0] + 4.0), True)[1]
    return reg


def test_warm_open_names_every_wait_and_they_add_up(events, clock, quiet, monkeypatch, tmp_path):
    now = clock
    monkeypatch.setattr(warm, "try_lease", lambda pid, *, busy_message, busy_code: _lease_cm(now))

    def start(pid, folder, instance):
        now[0] += 7.0
        return SimpleNamespace(port="7001", started_now=False, folder_id=folder)

    reg = _registry(tmp_path, now, start)
    # a job context makes the start-turn wait run
    monkeypatch.setattr(warm, "_JOB_WAIT", SimpleNamespace(get=lambda: SimpleNamespace(cancelled=lambda: False)))
    res = reg.open_one("Doc1", SimpleNamespace(profile_id=PID, folder_id=FOLDER, multilogin_instance="B"))
    assert res["ok"], res
    (etype, payload, kw), = events
    steps = payload["steps"]
    assert {"memory_wait", "start_turn", "slot_wait", "lease", "register"} <= set(steps)
    assert steps["memory_wait"] == 3.0 and steps["start_turn"] == 4.0 and steps["slot_wait"] == 2.0
    assert steps["lease"] == 1.0 and steps["register"] == 0.5 and steps["start_profile"] == 7.0
    assert payload["first_look"] == "none" and payload["start_attempt"] == 1
    assert abs(sum(steps.values()) - payload["total_s"]) <= 0.05 * payload["total_s"]


class _FolderLauncher:
    """Lookup of the folder and the start each take fake seconds."""

    def __init__(self, now, fail=None):
        self.now, self.fail = now, fail

    def _resolve_folder_id(self, pid):
        self.now[0] += 1.5
        return FOLDER

    def start_profile(self, folder_id, profile_id, *, headless=False):
        folder = folder_id or self._resolve_folder_id(profile_id)
        self.now[0] += 6.0
        if self.fail:
            raise self.fail
        return StartedProfile(profile_id, folder, port="7001", newly_started=True)


def _open_profile(launcher, probe=lambda p: ("none", None)):
    with mlx_session.scope(account="Doc1"):
        return prof.open_profile(PID, "", "B", launcher_factory=lambda i: launcher, local_probe=probe,
                                 sleep=lambda s: None)


def _outer(clock):
    return REAL_TIMER("Doc1", "B", "warm", clock=lambda: clock[0])


def test_start_is_split_into_folder_lookup_and_mlx_start(events, clock, quiet):
    timer = _outer(clock)
    with open_timing.activate(timer):
        _open_profile(_FolderLauncher(clock))
    timer.emit("started")
    payload = events[-1][1]
    assert payload["steps"]["folder_lookup"] == 1.5 and payload["steps"]["mlx_start"] == 6.0
    assert payload["first_look"] == "none" and payload["running_state"] == "not_running"
    assert abs(sum(payload["steps"].values()) - payload["total_s"]) <= 0.05 * payload["total_s"]


def test_failed_start_records_mlx_status_and_error_code(events, clock, quiet):
    err = MultiloginLauncherError("Start profile failed HTTP 500: boom", status=500, error_code="SERVER_BUSY")
    timer = _outer(clock)
    with open_timing.activate(timer):
        with pytest.raises(Exception):
            _open_profile(_FolderLauncher(clock, fail=err))
    timer.emit("start_failed")
    payload = events[-1][1]
    assert payload["mlx_status"] == 500 and payload["mlx_error"] == "SERVER_BUSY" and payload["mlx_attempt"] == 1


def test_first_look_stays_the_first_and_payload_has_no_ids(events, clock, quiet):
    timer = _outer(clock)
    with open_timing.activate(timer):
        open_timing.note("first_look", "closing", first=True)
        _open_profile(_FolderLauncher(clock))
    timer.emit("started")
    payload = events[-1][1]
    assert payload["first_look"] == "closing"
    text = json.dumps(payload)
    assert PID not in text and FOLDER not in text and "Bearer" not in text and "token" not in text.lower()


def test_tab_lock_and_status_queue_steps_join_the_same_event(events, clock, monkeypatch):
    from src.web import warm_api

    monkeypatch.setattr(warm_api, "note_tab_lock", lambda label: clock.__setitem__(0, clock[0] + 0.7) or False)
    monkeypatch.setattr(warm_api, "request_status_read",
                        lambda label: clock.__setitem__(0, clock[0] + 0.3) or "queued")
    monkeypatch.setattr(warm_api, "_set_result", lambda *a: None)
    monkeypatch.setattr(warm_api, "_SKIP_REASON", {})
    monkeypatch.setattr(warm_api, "_OPEN_NOTE", {})
    reg = warm.WarmRegistry.__new__(warm.WarmRegistry)
    reg._scan = lambda ids: {ids[0]: ("port", 7001)}
    reg._adopt = lambda label, pid, port: warm._result(True, "ok", "already_open")
    reg._wall = lambda: 1.0
    monkeypatch.setattr(warm, "_proxy_refusal", lambda *a: "")
    from src.fb_api import mlx_session as mlx
    monkeypatch.setattr(mlx, "begin_batch", lambda b: None)
    monkeypatch.setattr(mlx, "refusal", lambda *a: None)
    results = reg.open_many([("Doc1", SimpleNamespace(profile_id=PID, folder_id="F", multilogin_instance="B"))],
                            on_result=lambda l, r: warm_api._on_open_result("job", l, r))
    assert results["Doc1"]["ok"]
    opens = [e for e in events if e[0] == "profile.open"]
    assert len(opens) == 1
    steps = opens[0][1]["steps"]
    assert steps["tab_lock"] == 0.7 and steps["status_queue"] == 0.3


def test_a_broken_log_never_breaks_the_open(clock, quiet, monkeypatch):
    import src.acl_event_log as log
    monkeypatch.setattr(log, "emit", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disk")))
    opened = _open_profile(_FolderLauncher(clock))
    assert opened.port == "7001"


def test_nested_steps_are_not_counted_twice():
    t = [0.0]
    timer = REAL_TIMER("A", "A", "warm", clock=lambda: t[0])
    with timer.step("outer"):
        t[0] += 1
        with timer.step("inner"):
            t[0] += 2
        t[0] += 1
    assert timer.steps == {"outer": 2.0, "inner": 2.0}


def test_every_account_gets_one_on_result_in_order_skipped_or_not(events, monkeypatch):
    reg = warm.WarmRegistry.__new__(warm.WarmRegistry)
    reg._scan = lambda ids: {ids[0]: ("port", 7001)}
    reg._adopt = lambda label, pid, port: warm._result(True, "ok", "already_open")
    reg._wall = lambda: 1.0
    monkeypatch.setattr(warm, "_proxy_refusal", lambda *a: "")
    skipped = {"S1", "S3", "S5"}
    monkeypatch.setattr(mlx_session, "begin_batch", lambda b: None)
    monkeypatch.setattr(mlx_session, "refusal",
                        lambda batch, slot, label: {"message": "lost", "code": "mlx_session"} if label in skipped else None)
    labels = ["S1", "A2", "S3", "A4", "S5"]   # skipped first, middle and last
    seen = []
    items = [(l, SimpleNamespace(profile_id=PID, folder_id="F", multilogin_instance="B")) for l in labels]
    results = reg.open_many(items, on_result=lambda l, r: seen.append((l, bool(r.get("skipped")))))
    assert [l for l, _ in seen] == labels and list(results) == labels
    assert [s for _, s in seen] == [True, False, True, False, True]
    assert len([e for e in events if e[0] == "profile.open"]) == 2

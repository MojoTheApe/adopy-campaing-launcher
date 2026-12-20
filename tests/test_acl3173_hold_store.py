"""ACL-3173 Task 1: the buyer hold store (src/web/buyer_holds.py)."""
from __future__ import annotations

from uuid import NAMESPACE_URL, uuid5

from datetime import datetime, timedelta, timezone
import json
import logging
import os
import threading

import pytest

from src.fb_ads_rpa import profile_lease
from src.web import buyer_holds as bh

PID = str(uuid5(NAMESPACE_URL, "acl3173-test-primary"))
PID2 = str(uuid5(NAMESPACE_URL, "acl3173-test-other"))
BUYER = "buyer@example.com"
T0 = datetime(2026, 1, 5, 9, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self, at=T0):
        self.at = at

    def __call__(self):
        return self.at


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(bh, "now", c)
    return c


def take(key=PID, **kw):
    hold = bh.new_hold(profile_key=key, account=kw.pop("account", "Account A"), email=kw.pop("email", BUYER),
                       role=kw.pop("role", "buyer"), **kw)
    with profile_lease.profile_lock(key):
        bh.put(hold)
    return hold


def test_root_is_under_lease_root():
    assert bh.root() == profile_lease._lease_root() / "holds"
    assert not bh.root().exists()                                     # nothing created by reading
    assert bh.get(PID) is None and bh.active() == [] and not bh.root().exists()


def test_put_get_roundtrip(clock):
    hold = take(problem={"kind": "review", "reason": "x"}, job_id="j1", profile={"profile_id": PID})
    got = bh.get(PID)
    assert got == hold and got.problem == {"kind": "review", "reason": "x"} and got.job_id == "j1"
    assert got.expires() == T0 + timedelta(hours=8) and got.name == "buyer"
    data = json.loads(next(bh.root().glob("*.json")).read_text(encoding="utf-8"))
    assert data["v"] == 1 and data["by_email"] == BUYER and "damaged" not in data


def test_put_failure_leaves_no_partial_file(clock, monkeypatch):
    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(bh.os, "replace", boom)
    with pytest.raises(OSError):
        take()
    assert list(bh.root().iterdir()) == [] and bh.get(PID) is None


def test_put_and_delete_need_the_profile_lease(clock):
    hold = bh.new_hold(profile_key=PID, account="A", email=BUYER, role="buyer")
    with pytest.raises(RuntimeError):
        bh.put(hold)
    take()
    with pytest.raises(RuntimeError):
        bh.delete(PID)
    with bh.bypass(), profile_lease.profile_lock(PID):          # held: only the take/return path gets in
        assert bh.delete(PID) is True and bh.delete(PID) is False


def test_expiry_retains_hold_for_reconciliation(clock):
    take()
    clock.at = T0 + timedelta(hours=8) - timedelta(seconds=1)
    assert bh.get(PID) is not None
    clock.at = T0 + timedelta(hours=8, seconds=1)
    assert bh.get(PID).expired() and len(bh.active()) == 1


@pytest.mark.parametrize("content", ["{not json", json.dumps({"v": 2, "profile_key": PID}), json.dumps([1]),
                                     json.dumps({"v": 1, "profile_key": PID, "by_email": BUYER,
                                                 "taken_at": "soon", "expires_at": "later"})])
def test_damaged_or_unknown_version_reads_as_held(content):
    bh.root().mkdir(parents=True)
    bh._path(PID).write_text(content, encoding="utf-8")
    hold = bh.get(PID)
    assert hold is not None and hold.damaged and hold.message() == bh.DAMAGED_MESSAGE
    with pytest.raises(bh.ProfileHeld) as err:
        bh.check(PID)
    assert "damaged" in str(err.value)
    assert bh.get(PID2) is None                                       # only that profile


def test_unreadable_file_is_held_only_for_that_profile(monkeypatch):
    bh.root().mkdir(parents=True)
    bad = bh._path(PID)
    bad.write_text("{}", encoding="utf-8")
    real = type(bad).read_text

    def read_text(self, *a, **kw):
        if self == bad:
            raise PermissionError("locked")
        return real(self, *a, **kw)

    monkeypatch.setattr(type(bad), "read_text", read_text)
    assert bh.get(PID).damaged and bh.get(PID2) is None


def test_file_of_another_profile_under_this_name_is_damaged(clock):
    take(PID2)
    bh._path(PID2).replace(bh._path(PID))
    assert bh.get(PID).damaged


@pytest.mark.parametrize("raw,hours", [("", 8.0), ("12", 12.0), ("1", 1.0), ("72", 72.0), ("0", 8.0),
                                       ("100", 8.0), ("x", 8.0), ("nan", 8.0)])
def test_hold_hours_default_8_bounds_1_72(monkeypatch, caplog, raw, hours):
    monkeypatch.setenv("ACL_HOLD_HOURS", raw)
    with caplog.at_level(logging.WARNING):
        assert bh.hold_hours() == hours
    assert ("ACL_HOLD_HOURS" in caplog.text) == (raw in ("0", "100", "x", "nan"))


def test_sweep_deletes_and_audits_expire_once(clock):
    take()
    take(PID2, account="Account B")
    clock.at = T0 + timedelta(hours=9)
    assert sorted(h.account for h in bh.sweep()) == ["Account A", "Account B"]
    assert bh.sweep() == []
    events = [r["event"] for r in bh.audit_lines()]
    assert events.count("expire") == 2 and len(list(bh.root().glob("*.json"))) == 2


def test_sweep_keeps_active_and_damaged(clock):
    take()
    bh._path(PID2).write_text("{oops", encoding="utf-8")
    clock.at = T0 + timedelta(hours=1)
    assert bh.sweep() == [] and bh.get(PID) is not None and bh.get(PID2).damaged


def test_sweep_skips_a_busy_lease(clock):
    take()
    clock.at = T0 + timedelta(hours=9)
    got, done = threading.Event(), threading.Event()

    def hold_lease():
        with bh.bypass(), profile_lease.profile_lock(PID):
            got.set()
            done.wait(5)

    with bh.bypass():
        t = threading.Thread(target=hold_lease)
        t.start()
    got.wait(5)
    try:
        assert bh.sweep() == [] and bh._path(PID).exists()
    finally:
        done.set()
        t.join(5)
    assert len(bh.sweep()) == 1


def test_sweep_does_not_delete_a_new_hold(clock, monkeypatch):
    take()
    clock.at = T0 + timedelta(hours=9)
    real = bh._read
    calls = []

    def racing(path, key):
        calls.append(key)
        if key is not None:                              # the re-read under the lease: a new take happened
            with profile_lease.profile_lock(PID):
                bh.put(bh.new_hold(profile_key=PID, account="Account A", email="other@example.com",
                                   role="buyer"))
        return real(path, key)

    monkeypatch.setattr(bh, "_read", racing)
    assert bh.sweep() == []
    monkeypatch.setattr(bh, "_read", real)
    assert bh.get(PID).by_email == "other@example.com"
    assert "expire" not in [r["event"] for r in bh.audit_lines()]


def test_audit_lines_have_event_account_by_time(clock):
    hold = take()
    bh.audit("take", hold=hold)
    row = bh.audit_lines()[0]
    assert row == {"time": T0.isoformat(timespec="seconds"), "event": "take", "profile_key": PID,
                   "account": "Account A", "by": BUYER}


def test_skip_recorded_and_counted_audit_only(clock):
    hold = take()
    before = bh._path(PID).read_bytes()
    for what in ("publish", "read"):
        with pytest.raises(bh.ProfileHeld) as err:
            bh.check(PID, what)
        assert err.value.hold == hold and "buyer buyer" in str(err.value) and "until" in str(err.value)
    assert bh._path(PID).read_bytes() == before                         # B1: never rewritten
    assert bh.skips(hold) == {"count": 2, "last_what": "read", "last_at": T0.isoformat(timespec="seconds")}


def test_skip_never_recreates_returned_hold(clock):
    hold = take()
    with bh.bypass(), profile_lease.profile_lock(PID):
        bh.delete(PID)
    bh.record_skip(hold, "late read")                                   # a skip racing the return
    assert bh.get(PID) is None and not bh._path(PID).exists()


def test_check_profile_id_any_case_and_bypass(clock):
    take()
    with pytest.raises(bh.ProfileHeld):
        bh.check_profile_id(PID.upper(), "start")
    bh.check_profile_id("not-a-uuid")                                   # left to the caller
    with bh.bypass():
        bh.check(PID)
        with bh.bypass():
            pass
        bh.check(PID)
    with pytest.raises(bh.ProfileHeld):
        bh.check(PID)


def test_bypass_is_thread_local(clock):
    take()
    seen = []
    with bh.bypass():
        t = threading.Thread(target=lambda: seen.append(pytest.raises(bh.ProfileHeld, bh.check, PID)))
        t.start()
        t.join(5)
    assert len(seen) == 1


def test_public_view_has_no_email(clock):
    hold = take(profile={"profile_id": PID, "folder_id": "f", "workspace": "w"})
    view = hold.public()
    assert BUYER not in json.dumps(view) and view["by"] == "buyer" and view["profile"]["folder_id"] == "f"
    assert bh.by_email("BUYER@example.com ") == [hold] and bh.by_email("x@example.com") == []


# ── review fixes ──

def test_damaged_hold_removed_by_its_id_only_while_damaged(clock):
    bh.root().mkdir(parents=True)
    bh._path(PID).write_text("{broken", encoding="utf-8")
    [held] = bh.active()
    assert held.damaged and held.file_id == bh._path(PID).stem and held.profile_key == ""
    assert bh.delete_damaged("not-an-id") is False
    assert bh.delete_damaged(held.file_id) is True and bh.get(PID) is None
    assert bh.audit_lines()[-1]["event"] == "return" and bh.audit_lines()[-1]["damaged"] is True
    take()
    assert bh.delete_damaged(bh._path(PID).stem) is False and bh.get(PID) is not None


def test_store_problem_reported_when_the_folder_cannot_be_listed(monkeypatch):
    assert bh.store_problem() == ""
    bh.root().mkdir(parents=True)

    def denied(self, pattern):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(type(bh.root()), "glob", denied)
    assert "cannot be read" in bh.store_problem() and bh.active() == []


def test_sweep_goes_on_when_one_expiry_marker_cannot_be_written(clock, monkeypatch):
    take()
    take(PID2, account="Account B")
    clock.at = T0 + timedelta(hours=9)
    stuck = bh._path(PID)
    real = bh._replace_text

    def replace(path, content):
        if path == stuck.with_suffix(".expire-revision"):
            raise PermissionError(13, "in use")
        return real(path, content)

    monkeypatch.setattr(bh, "_replace_text", replace)
    assert [h.account for h in bh.sweep()] == ["Account B"]
    assert stuck.exists() and bh._path(PID2).exists()


def test_sweep_rechecks_the_expiry_under_the_lease(clock, monkeypatch):
    """The first look says expired; under the lease the same hold is no longer expired: it stays."""
    take()
    calls = []

    def expired(self, at=None):
        calls.append(1)
        return len(calls) == 1

    monkeypatch.setattr(bh.Hold, "expired", expired)
    assert bh.sweep() == [] and bh._path(PID).exists() and len(calls) >= 2


def test_delayed_second_damaged_return_preserves_the_replacement(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, get_ident

    path = bh._path(PID)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("broken", encoding="utf-8")
    delayed = Event()
    resume = Event()
    worker = None
    original_read = bh._read
    original_lock = profile_lease.machine_file_lock

    def pause_once():
        if get_ident() == worker and not delayed.is_set():
            delayed.set()
            assert resume.wait(5)

    def read(path, key):
        observed = original_read(path, key)
        # In the old path, reproduce the pause after it observed the damaged hold.
        pause_once()
        return observed

    def lock(path, timeout=None):
        # The fixed path pauses before acquiring the shared lock and reading the hold.
        pause_once()
        return original_lock(path, timeout=timeout)

    def stale_admin_return():
        nonlocal worker
        worker = get_ident()
        return bh.delete_damaged(path.stem)

    monkeypatch.setattr(bh, "_read", read)
    monkeypatch.setattr(profile_lease, "machine_file_lock", lock)
    with ThreadPoolExecutor(max_workers=1) as pool:
        stale = pool.submit(stale_admin_return)
        try:
            assert delayed.wait(5)
            assert bh.delete_damaged(path.stem)
            replacement = bh.new_hold(profile_key=PID, account="Test", email="buyer@example.com", role="buyer")
            with profile_lease.profile_lock(PID):
                bh.put(replacement)
        finally:
            resume.set()
        assert stale.result(timeout=5) is False
    with pytest.raises(bh.ProfileHeld):
        bh.check(PID)


def test_damaged_admin_return_obeys_an_existing_profile_lease():
    path = bh._path(PID)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("broken", encoding="utf-8")
    with bh.bypass(), profile_lease.profile_lock(PID):
        with pytest.raises(TimeoutError):
            bh.delete_damaged(path.stem)
    assert bh.delete_damaged(path.stem)

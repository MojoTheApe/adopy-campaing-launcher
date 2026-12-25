"""Pending read closures belong to the profile opening before a buyer handoff."""
from types import SimpleNamespace

import pytest

from src.analysis_agent import account_spend as spend
from src.fb_ads_rpa import browser, profile_lease
from src.web import publish_jobs
from tests.test_acl3173_take_return import BUYER, PID, rig, take  # noqa: F401


@pytest.fixture
def pending_close(monkeypatch):
    pending = {}
    timers = []
    closes = []
    monkeypatch.setattr(spend, "_PENDING_CLOSE", pending)
    monkeypatch.setattr(spend, "_close_started", closes.append)
    monkeypatch.setattr(spend.threading, "Timer",
                        lambda delay, fn, args: SimpleNamespace(start=lambda: timers.append(lambda: fn(*args))))
    return SimpleNamespace(pending=pending, timers=timers, closes=closes)


def defer_close():
    opened = spend._ReadOpen(account="Acc", profile_id=PID, started=True)
    with profile_lease.profile_lock(PID):
        spend._finish_started(opened, keep_for_next=True)
    return opened


def return_profile():
    assert take()[0] == 200
    assert publish_jobs.return_hold(PID, email=BUYER)[0] == 200


def test_first_attach_after_return_does_not_adopt_the_old_close(rig, pending_close, monkeypatch, tmp_path):
    old_opening = defer_close()
    assert pending_close.pending[PID] is old_opening
    return_profile()

    next_read = spend._ReadOpen(account="Acc", profile_id=PID)
    connection = object()
    monkeypatch.setattr(browser, "MultiloginDirectCDPProvider", object)
    monkeypatch.setattr(spend, "_mlx_profile_dir", lambda *args: tmp_path)
    monkeypatch.setattr(spend, "_attach_existing", lambda *a, **kw: connection)
    entry = SimpleNamespace(profile_id=PID, folder_id="", multilogin_instance="A")
    with profile_lease.profile_lock(PID), spend.opening_closed_profile(next_read):
        assert spend._attach_only(entry, "Acc") is connection
        assert not next_read.started, "the first read must not inherit the stopped browser’s close obligation"
    assert PID not in pending_close.pending


def test_delayed_close_cannot_stop_the_returned_profile(rig, pending_close):
    defer_close()
    return_profile()
    pending_close.timers[0]()
    assert pending_close.closes == []
    assert PID not in pending_close.pending


def test_pending_close_created_after_return_still_runs(rig, pending_close):
    defer_close()
    return_profile()
    new_opening = defer_close()
    pending_close.timers[0]()
    assert pending_close.pending[PID] is new_opening and pending_close.closes == []
    pending_close.timers[1]()
    assert pending_close.closes == [new_opening]

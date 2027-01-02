# -*- coding: utf-8 -*-
"""ACL-3739: профиль, который подняло и оставило открытым чтение, закрывается «Close profiles».

Настоящие путь чтения, реестр и очередь мест; Multilogin, процессы и Graph подменены.
"""
from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from src.analysis_agent import account_spend as sp
from src.fb_ads_rpa.operations import profile_lock
from src.fb_api import connection, stop_log, warm
from tests.test_acl2790_keep_profile_for_queued_action import _in_thread, _kept, _live_rig, _read


@pytest.fixture
def world(monkeypatch, tmp_path):
    rig = _live_rig(monkeypatch, tmp_path, ["Acc1"])
    pid = rig.pid["Acc1"]
    rig.pid1 = pid
    rig.closed = []
    rig.hand = None                      # что показывает машина вместо нашего окна
    rig.entry = SimpleNamespace(profile_id=pid, folder_id="", multilogin_instance="A")

    def scan(ids):
        shown = rig.hand or (("port", 9222) if pid in rig.open else ("none", None))
        return {p: shown for p in ids}

    def close(entry, label):
        rig.closed.append(label)
        rig.open.discard(entry.profile_id)
        return "closed"

    def registry():                      # новый объект = дешборд после перезапуска
        return warm.WarmRegistry(store=warm.WarmStore(tmp_path / "warm_sessions.json"), scan=scan,
                                 close_window=close, slot_queue=lambda: rig.queue,
                                 stops=stop_log.StopLog(tmp_path / "profile_stops.json"))

    rig.registry = registry
    rig.reg = registry()
    monkeypatch.setattr(rig.api, "_warm_registry", lambda: rig.reg)
    # Холодный путь чтения (на сервере он единственный).
    monkeypatch.setattr(connection, "prepare_existing", lambda *a, **k: False)
    monkeypatch.setattr(sp, "may_open_closed_profile", lambda: True)
    return rig


def _chip(rig):
    return rig.reg.states([("Acc1", rig.pid1)])["Acc1"]


def _close(rig):
    return rig.reg.close_one("Acc1", rig.entry)


def test_a_window_a_read_kept_is_closed_after_a_restart_and_read_again(world):
    rig = world
    assert _in_thread(lambda: _read(rig, "Acc1")) == "ok"
    assert rig.pid1 in rig.open and len(_kept(rig)) == 1

    rig.reg = rig.registry()
    assert _chip(rig)["closable"] is True
    assert _close(rig)["code"] == "closed"
    assert rig.closed == ["Acc1"] and rig.pid1 not in rig.open
    assert _kept(rig) == [], "the place the read kept is free"

    assert _in_thread(lambda: _read(rig, "Acc1")) == "ok"
    assert rig.starts == [rig.pid1, rig.pid1] and len(_kept(rig)) == 1


def test_the_mark_does_not_change_how_later_actions_connect(world):
    rig = world
    _in_thread(lambda: _read(rig, "Acc1"))
    assert not rig.reg.is_warm(rig.pid1) and rig.reg.session(rig.pid1) is None
    # Тёплый путь позже берёт уже открытое окно в реестр — оно остаётся «поднятым дешбордом».
    rig.reg.register(rig.pid1, account="Acc1", port=9222, dashboard_started=False)
    assert _close(rig)["code"] == "closed"


def test_an_older_record_of_the_profile_does_not_erase_the_mark(world):
    rig = world
    rig.reg.register(rig.pid1, account="Acc1", port=9111, dashboard_started=False)
    _in_thread(lambda: _read(rig, "Acc1"))
    assert _chip(rig)["closable"] is True and _close(rig)["code"] == "closed"


def test_a_profile_that_was_already_open_is_not_closed(world):
    rig = world
    rig.open.add(rig.pid1)
    assert _in_thread(lambda: _read(rig, "Acc1")) == "ok"
    assert _chip(rig)["closable"] is False
    assert _close(rig)["code"] == "not_ours" and rig.closed == []


@pytest.mark.parametrize("shown,code", [(("no_port", None), "open_by_hand"), (("port", 9555), "not_ours")])
def test_a_window_a_person_reopened_is_not_closed(world, shown, code):
    rig = world
    _in_thread(lambda: _read(rig, "Acc1"))
    assert _chip(rig)["closable"] is True
    rig.hand = shown
    assert _chip(rig)["closable"] is False
    assert _close(rig)["code"] == code and rig.closed == []


@pytest.mark.parametrize("seen_closed", ["screen", "close", "stop_journal"])
def test_once_the_window_is_gone_the_mark_is_dropped(world, seen_closed):
    rig = world
    _in_thread(lambda: _read(rig, "Acc1"))
    assert _chip(rig)["closable"] is True
    rig.hand = ("none", None)
    if seen_closed == "screen":
        _chip(rig)
    elif seen_closed == "close":
        assert _close(rig)["code"] == "already_closed"
    else:
        rig.reg.forget_stopped(rig.pid1)
    rig.hand = ("port", 9222)            # даже тот же порт после этого — уже не наше окно
    assert _close(rig)["code"] == "not_ours" and rig.closed == []


def test_a_profile_in_use_is_not_closed(world):
    """Чтение, изменение и Publish держат замок профиля: пока он занят, Close ничего не трогает."""
    rig = world
    _in_thread(lambda: _read(rig, "Acc1"))
    assert _chip(rig)["closable"] is True
    took, free = threading.Event(), threading.Event()

    def holder():
        with profile_lock(rig.pid1):
            took.set()
            free.wait(20)

    thread = threading.Thread(target=holder, daemon=True)
    thread.start()
    assert took.wait(5)
    try:
        assert _close(rig)["code"] == "busy"
    finally:
        free.set()
        thread.join(5)
    assert rig.closed == [] and len(_kept(rig)) == 1

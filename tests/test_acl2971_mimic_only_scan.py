"""ACL-2971: обход процессов читает cmdline/create_time только у Mimic/MLX-процессов.

Только подставные процессы: ни Multilogin, ни Meta, ни живых аккаунтов.
"""
from __future__ import annotations

import sys
import types

import pytest

from src.fb_api import profile as prof
from src.fb_api import warm

PID = "550e8400-e29b-41d4-a716-446655440000"
OTHER = "another-profile"
MIMIC = "C:/Users/u/mlx/deps/mimic_154/chrome.exe"
PLAIN = "C:/Program Files/Google/Chrome/chrome.exe"


def _udd(pid):
    return f"C:/Users/u/mlx/profiles/ws/folder/{pid}"


class LazyProc:
    """Как psutil.Process после process_iter(["name","exe"]): info без cmdline, cmdline() по запросу."""

    def __init__(self, exe, cmdline=None, created=100.0, cmdline_exc=None, exe_missing=False):
        self.info = {"name": "chrome.exe", "exe": None if exe_missing else exe}
        self._cmdline = cmdline or []
        self._created = created
        self._exc = cmdline_exc
        self.cmdline_calls = 0
        self.create_calls = 0

    def cmdline(self):
        self.cmdline_calls += 1
        if self._exc:
            raise self._exc
        return self._cmdline

    def create_time(self):
        self.create_calls += 1
        return self._created


def _args(pid, port=None, extra=()):
    a = ["chrome.exe", f"--user-data-dir={_udd(pid)}", *extra]
    if port:
        a.append(f"--remote-debugging-port={port}")
    return a


def _probe(procs, stopped_at=None, listens=lambda p, port: True):
    return prof.local_debug_port(PID, process_iter=lambda: procs, accepting=lambda p: True,
                                 listens=listens, stopped_at=stopped_at)


def test_command_line_is_read_only_for_mimic_processes():
    plain = [LazyProc(PLAIN, _args(PID, 9999)) for _ in range(50)]
    mine = LazyProc(MIMIC, _args(PID, 63405))
    other = LazyProc(MIMIC, _args(OTHER, 65442))
    assert _probe(plain + [other, mine]) == ("port", 63405)
    assert all(p.cmdline_calls == 0 and p.create_calls == 0 for p in plain)
    assert mine.cmdline_calls == 1 and other.cmdline_calls == 1


def test_results_port_closing_no_port_none_are_unchanged():
    assert _probe([LazyProc(MIMIC, _args(PID, 63405))]) == ("port", 63405)
    assert _probe([LazyProc(MIMIC, _args(PID, 63405))], listens=lambda p, port: False) == ("closing", 63405)
    assert _probe([LazyProc(MIMIC, _args(PID))]) == ("no_port", None)
    assert _probe([LazyProc(MIMIC, _args(OTHER, 1234))]) == ("none", None)
    assert _probe([]) == ("none", None)
    # браузер, переживший нашу остановку (create_time читается лениво)
    assert _probe([LazyProc(MIMIC, _args(PID, 63405), created=100.0)], stopped_at=200.0) == ("closing", 63405)
    # дочерний процесс Chrome пропускается
    assert _probe([LazyProc(MIMIC, _args(PID, 63405, ("--type=renderer",)))]) == ("none", None)


def test_a_process_without_a_readable_exe_is_skipped_not_an_error():
    blind = LazyProc(MIMIC, _args(PID, 1111), exe_missing=True)
    mine = LazyProc(MIMIC, _args(PID, 63405))
    assert _probe([blind, mine]) == ("port", 63405)
    assert blind.cmdline_calls == 0
    assert _probe([blind]) == ("none", None)


@pytest.mark.parametrize("exc_name", ["AccessDenied", "NoSuchProcess", "ZombieProcess"])
def test_unreadable_cmdline_or_vanished_process_is_skipped(exc_name):
    import psutil

    exc = getattr(psutil, exc_name)(1)
    gone = LazyProc(MIMIC, cmdline_exc=exc)
    mine = LazyProc(MIMIC, _args(PID, 63405))
    assert _probe([gone, mine]) == ("port", 63405)
    assert _probe([gone]) == ("none", None)


def test_a_vanished_create_time_does_not_hide_the_process():
    import psutil

    p = LazyProc(MIMIC, _args(PID, 63405))
    p.create_time = lambda: (_ for _ in ()).throw(psutil.NoSuchProcess(1))
    assert _probe([p], stopped_at=200.0) == ("port", 63405)


def test_a_non_mimic_browser_with_a_debug_port_is_ignored():
    chrome = LazyProc(PLAIN, _args(PID, 9999))
    assert _probe([chrome]) == ("none", None)
    assert chrome.cmdline_calls == 0


def test_the_old_prefilled_info_still_works():
    p = types.SimpleNamespace(info={"name": "chrome.exe", "exe": MIMIC, "create_time": 100.0,
                                    "cmdline": _args(PID, 63405)})
    assert _probe([p]) == ("port", 63405)


def test_macos_selection_keeps_is_mimic_executable(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    seen = []
    monkeypatch.setattr(prof, "is_mimic_executable", lambda exe: (seen.append(exe), "mlx-home" in str(exe))[1])
    mac = LazyProc("/Users/u/mlx-home/mimic/chrome", _args(PID, 63405))
    plain = LazyProc("/Applications/Chrome", _args(PID, 9999))
    assert _probe([plain, mac]) == ("port", 63405)
    assert plain.cmdline_calls == 0 and seen


def _fake_psutil(monkeypatch, procs, iter_attrs):
    mod = types.SimpleNamespace(
        process_iter=lambda attrs=None: (iter_attrs.append(list(attrs or [])), iter(procs))[1],
        CONN_LISTEN="LISTEN")
    monkeypatch.setitem(sys.modules, "psutil", mod)
    return mod


def test_scan_local_walks_with_name_and_exe_only(monkeypatch):
    plain = [LazyProc(PLAIN, _args(PID, 9999)) for _ in range(20)]
    mine = LazyProc(MIMIC, _args(PID, 63405))
    mine.net_connections = lambda kind="tcp": [types.SimpleNamespace(
        status="LISTEN", laddr=types.SimpleNamespace(port=63405))]
    attrs = []
    _fake_psutil(monkeypatch, plain + [mine], attrs)
    monkeypatch.setattr(prof, "find_profile_dir_fast", lambda pid: None)
    out = warm.scan_local([PID, OTHER])
    assert attrs == [["name", "exe"]]
    assert all(p.cmdline_calls == 0 for p in plain)
    assert mine.cmdline_calls == 1            # один раз на оба профиля
    assert out[OTHER] == ("none", None)
    assert out[PID][0] in ("port", "closing")  # accepting() — настоящая проверка сокета, поэтому допускаем оба


def test_scan_local_skips_unreadable_and_keeps_going(monkeypatch):
    import psutil

    blind = LazyProc(MIMIC, exe_missing=True)
    denied = LazyProc(MIMIC, cmdline_exc=psutil.AccessDenied(1))
    mine = LazyProc(MIMIC, _args(PID))
    attrs = []
    _fake_psutil(monkeypatch, [blind, denied, mine], attrs)
    monkeypatch.setattr(prof, "find_profile_dir_fast", lambda pid: None)
    assert warm.scan_local([PID])[PID] == ("no_port", None)


def test_profile_folder_is_looked_up_only_when_needed():
    calls = []

    def lookup():
        calls.append(1)
        return None

    mine = LazyProc(MIMIC, _args(PID, 63405))
    assert prof.local_debug_port(PID, process_iter=lambda: [mine], profile_dir=lookup,
                                 accepting=lambda p: True, listens=lambda proc, port: True) == ("port", 63405)
    assert calls == []                                   # папка профиля не понадобилась
    prof.local_debug_port(PID, process_iter=lambda: [LazyProc(MIMIC, _args(OTHER, 1))], profile_dir=lookup,
                          accepting=lambda p: True, listens=lambda proc, port: True)
    assert calls == [1]


def test_find_profile_dir_finds_the_usual_layout_without_a_full_walk(tmp_path, monkeypatch):
    monkeypatch.setenv("MLX_HOME", str(tmp_path))
    target = tmp_path / "profiles" / "ws" / "folder" / PID
    target.mkdir(parents=True)
    (tmp_path / "profiles" / "ws" / "folder" / OTHER).mkdir()
    monkeypatch.setattr(type(tmp_path), "rglob", lambda self, pat: (_ for _ in ()).throw(AssertionError("rglob")))
    assert prof.find_profile_dir(PID) == target

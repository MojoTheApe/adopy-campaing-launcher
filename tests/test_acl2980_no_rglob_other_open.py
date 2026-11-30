"""ACL-2980: чужой Mimic открыт, своей папки нет — полного обхода папок профилей нет."""
from __future__ import annotations

import time
from pathlib import Path

from src.fb_api import profile as prof

PID = "-".join(["aaaaaaaa", "bbbb", "cccc", "dddd", "eeeeeeeeeeee"])
OTHER = "-".join(["11111111", "2222", "3333", "4444", "555555555555"])
MIMIC = "C:/Users/u/mlx/deps/mimic_154/chrome.exe"


class Proc:
    def __init__(self, pid, port):
        self.info = {"name": "chrome.exe", "exe": MIMIC}
        self._cmd = ["chrome.exe", f"--user-data-dir=C:/Users/u/mlx/profiles/ws/f/{pid}",
                     f"--remote-debugging-port={port}"]

    def cmdline(self):
        return self._cmd

    def create_time(self):
        return 1.0


def _no_walk(monkeypatch, counter):
    def boom(self, pattern):
        counter.append(pattern)
        time.sleep(0.5)  # настоящий обход занимал бы секунды
        return iter(())
    monkeypatch.setattr(Path, "rglob", boom)


def test_other_profile_open_and_no_local_folder_does_not_walk(tmp_path, monkeypatch):
    monkeypatch.setenv("MLX_HOME", str(tmp_path))
    root = tmp_path / "profiles"
    for i in range(300):
        (root / "ws" / f"folder{i}" / f"p{i}").mkdir(parents=True)
    walks = []
    _no_walk(monkeypatch, walks)
    began = time.monotonic()
    got = prof.local_debug_port(PID, process_iter=lambda: [Proc(OTHER, 65442)],
                                profile_dir=lambda: prof.find_profile_dir_fast(PID),
                                accepting=lambda p: True, listens=lambda p, port: True)
    assert got == ("none", None)
    assert walks == []
    assert time.monotonic() - began < 0.5


def test_fast_lookup_never_walks_but_finds_the_usual_layout(tmp_path, monkeypatch):
    monkeypatch.setenv("MLX_HOME", str(tmp_path))
    target = tmp_path / "profiles" / "ws" / "folder" / PID
    target.mkdir(parents=True)
    walks = []
    _no_walk(monkeypatch, walks)
    assert prof.find_profile_dir_fast(PID) == target
    assert prof.find_profile_dir_fast(OTHER) is None
    assert walks == []


def test_full_lookup_still_walks_as_a_last_resort(tmp_path, monkeypatch):
    monkeypatch.setenv("MLX_HOME", str(tmp_path))
    deep = tmp_path / "profiles" / "a" / "b" / "c" / PID
    deep.mkdir(parents=True)
    assert prof.find_profile_dir(PID) == deep
    assert prof.find_profile_dir_fast(PID) is None


def test_probe_local_results_are_unchanged(tmp_path, monkeypatch):
    monkeypatch.setenv("MLX_HOME", str(tmp_path))
    seen = []
    real = prof.find_profile_dir
    monkeypatch.setattr(prof, "find_profile_dir", lambda pid, **kw: (seen.append(kw), real(pid, **kw))[1])
    assert prof.local_debug_port(PID, process_iter=lambda: [Proc(PID, 63405)],
                                 profile_dir=lambda: prof.find_profile_dir_fast(PID),
                                 accepting=lambda p: True, listens=lambda p, port: True) == ("port", 63405)
    assert prof.local_debug_port(PID, process_iter=lambda: [Proc(PID, 63405)],
                                 accepting=lambda p: True, listens=lambda p, port: False) == ("closing", 63405)
    assert prof.local_debug_port(PID, process_iter=lambda: []) == ("none", None)
    assert seen == []

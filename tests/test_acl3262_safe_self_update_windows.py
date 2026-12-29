"""cmd.exe: a start_dashboard.bat shifted by its own update still finishes it (ACL-3262).

See test_acl3262_safe_self_update.py.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time

import pytest

from tests.acl3211_launcher_harness import base_env
from tests.acl3211_launcher_swap import PORT_BUSY, UPDATED, current
from tests.test_acl3211_launcher_swap_windows import _simulate, fakes  # noqa: F401 — fakes: fixture

# ACL-1582: runs only in the Windows CI job; the reason is in the marker.
pytestmark = pytest.mark.windows_only(reason="runs start_dashboard.bat in cmd.exe")


@pytest.mark.parametrize("mode", ("longer", "shorter"))
def test_a_shifted_bat_launcher_does_not_break_the_update(mode, fakes, tmp_path):
    old = current("start_dashboard.bat")
    title = b"title Adopy Campaign Manager"
    assert title in old
    new = old.replace(title, title + b"\r\nREM " + b"x" * 200 if mode == "longer" else b"title ACL", 1)
    run = _simulate(tmp_path / "run", fakes, old, new)

    assert run["updated"] == "True", run
    assert UPDATED in run["stdout"] and PORT_BUSY in run["stdout"], run
    assert run["stderr"] == "", run
    assert run["stdout"].count("Checking for updates...") == 1


def _plain_folder(root, fakes):
    """An installed folder with stand-in python, curl and netstat and nothing to update:
    the launcher ends at "port is used by another application"."""
    bin_dir, python = fakes
    checkout = root / "acl"
    (checkout / ".venv" / "Scripts").mkdir(parents=True)
    shutil.copyfile(python, checkout / ".venv" / "Scripts" / "python.exe")
    (checkout / "start_dashboard.bat").write_bytes(current("start_dashboard.bat"))
    env = base_env(root)
    env.update({"PATH": str(bin_dir) + os.pathsep + env["PATH"], "PYTHONPATH": str(bin_dir),
                "SIM_LOG": str(root / "sim.log"), "LOCALAPPDATA": str(root / "localappdata"),
                "TEMP": str(root), "TMP": str(root)})
    return checkout, env


def _start(checkout, env, *args):
    return subprocess.Popen(["cmd.exe", "/d", "/c", str(checkout / "start_dashboard.bat"), *args], cwd=checkout,
                            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True)


def _assert_reached_the_end(process):
    stdout, stderr = process.communicate(timeout=120)
    assert PORT_BUSY in stdout and stderr == "", (process.returncode, stdout, stderr)


def test_two_starts_do_not_stop_each_other(fakes, tmp_path):
    """The second start must not write the copy the first one is running from."""
    checkout, env = _plain_folder(tmp_path, fakes)
    copies = tmp_path / "localappdata" / "ACL"
    for pair in range(30):
        if pair % 3 == 0:  # also the very first starts, when there is no copy yet
            for copy in copies.glob("acl_start_*"):
                copy.unlink()
        first = _start(checkout, env)
        time.sleep((pair % 10) * 0.03)
        second = _start(checkout, env)
        _assert_reached_the_end(first)
        _assert_reached_the_end(second)


def test_an_identical_copy_is_not_rewritten(fakes, tmp_path):
    checkout, env = _plain_folder(tmp_path, fakes)
    _assert_reached_the_end(_start(checkout, env))
    [copy] = (tmp_path / "localappdata" / "ACL").glob("acl_start_*.bat")
    mark = str(copy) + ":mark"  # an NTFS stream: writing the file over drops it
    with open(mark, "w") as stream:
        stream.write("kept")
    _assert_reached_the_end(_start(checkout, env))
    with open(mark) as stream:
        assert stream.read() == "kept"


def test_an_argument_is_ignored_when_the_copy_cannot_be_made(fakes, tmp_path):
    checkout, env = _plain_folder(tmp_path, fakes)
    (tmp_path / "localappdata").mkdir()
    (tmp_path / "localappdata" / "ACL").write_text("a file, so the folder cannot be created")
    _assert_reached_the_end(_start(checkout, env, "something"))

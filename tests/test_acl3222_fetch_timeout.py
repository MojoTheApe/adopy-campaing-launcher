"""Every update git fetch gives up on a network that never answers (ACL-3222).

A fake git accepts the fetch and never returns; it also starts a helper process
(like git-remote-https) that writes a heartbeat. Each path must give up within
the bound, say so plainly, go on with the installed version and leave no helper
running. The cmd.exe and PowerShell paths are in
test_acl3222_fetch_timeout_windows.py.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.acl3211_launcher_harness import STARTED, base_env
from tests.acl3222_hanging_git import LIMIT, assert_helper_stopped, make_hanging_git
from tests.test_acl3211_launcher_fetch_no_prompt import _INSTALL_FAIL, _installer, _launcher

_BASH = shutil.which("bash")
_NO_ANSWER = "GitHub did not answer within"


@pytest.fixture
def hanging(tmp_path):
    bin_dir, beat = make_hanging_git(tmp_path)
    env = base_env(tmp_path)
    env.update({"PATH": str(bin_dir) + os.pathsep + env["PATH"], "HANG_BEAT": str(beat),
                "ACL_GIT_FETCH_TIMEOUT_S": str(LIMIT), "PYTHONPATH": str(bin_dir)})
    return bin_dir, beat, env


def _bash(script: Path, cwd: Path, env: dict) -> tuple[subprocess.CompletedProcess, float]:
    started = time.monotonic()
    result = subprocess.run([_BASH, script.as_posix()], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, timeout=120)
    return result, time.monotonic() - started


@pytest.mark.skipif(not _BASH, reason="bash is required to run the shell scripts")
def test_the_sh_launcher_gives_up_and_starts_the_installed_version(hanging, tmp_path):
    _, beat, env = hanging
    script, _ = _launcher(tmp_path)
    result, took = _bash(script, tmp_path, env)

    assert took < 30, took
    assert _NO_ANSWER in result.stdout, result.stdout + result.stderr
    assert "could not reach GitHub - continuing with the installed version." in result.stdout
    assert result.stdout.rstrip().endswith(STARTED)
    assert result.returncode == 0
    assert_helper_stopped(beat)


@pytest.mark.skipif(not _BASH or os.name == "nt", reason="the macOS installer stops processes with ps and SIGKILL")  # linux-ok: runs on Linux, skipped on Windows
@pytest.mark.parametrize("fresh", ["0", "1"], ids=["update", "fresh_clone"])
def test_the_mac_installer_gives_up(hanging, tmp_path, fresh):
    _, beat, env = hanging
    result, took = _bash(_installer(tmp_path, tmp_path, fresh=fresh), tmp_path, env)

    assert took < 30, took
    assert _NO_ANSWER in result.stdout + result.stderr, result.stdout + result.stderr
    assert _INSTALL_FAIL in result.stdout
    assert result.returncode == 1
    assert_helper_stopped(beat)


@pytest.fixture
def badge_git(hanging, monkeypatch):
    from src.web import acl_update

    bin_dir, beat, _ = hanging
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("HANG_BEAT", str(beat))
    monkeypatch.setenv("PYTHONPATH", str(bin_dir))
    monkeypatch.setattr(acl_update, "CHECK_FETCH_TIMEOUT_S", LIMIT)
    monkeypatch.setattr(acl_update, "BADGE_FETCH_TIMEOUT_S", LIMIT)
    monkeypatch.setattr(acl_update, "_git_out",
                        lambda *a, **k: "a" * 40 if a == ("rev-parse", "HEAD") else "")
    return acl_update, beat


def test_the_update_button_check_gives_up(badge_git, monkeypatch):
    acl_update, beat = badge_git
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    started = time.monotonic()
    result = acl_update.check(fetch=True, use_cache=False)

    assert time.monotonic() - started < 30
    assert result["available"] is False
    assert result["note"] == "Could not reach GitHub — staying on the installed version."
    assert_helper_stopped(beat)


def test_the_release_badge_gives_up_with_a_plain_message(badge_git, monkeypatch):
    acl_update, beat = badge_git
    monkeypatch.setattr(acl_update, "_latest_release_tag", lambda: "acl-release-x")
    monkeypatch.setattr(acl_update, "_project_remote", lambda: "origin")
    monkeypatch.setattr(acl_update, "_badge_state", {"checked": None, "fetching": True, "last": None})
    started = time.monotonic()
    acl_update._badge_refresh()

    assert time.monotonic() - started < 30
    assert acl_update._badge_state["fetching"] is False
    last = acl_update._badge_state["last"]
    assert last["text"] == "release unknown"
    assert last["tooltip"] == "The latest release could not be determined: GitHub did not answer in time."
    assert_helper_stopped(beat)

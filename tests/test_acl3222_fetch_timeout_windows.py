"""cmd.exe and PowerShell: the update fetch gives up on a silent network (ACL-3222).

start_dashboard.bat, enable_stable_updates.bat and "Install ACL.bat"; the other
paths and the fake git are described in test_acl3222_fetch_timeout.py.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time

import pytest

from tests.acl3211_launcher_harness import PROJECT_URL, RUNNER, STARTED, base_env
from tests.acl3222_hanging_git import LIMIT, assert_helper_stopped, make_exe, make_hanging_git
from tests.test_acl3211_launcher_fetch_no_prompt_windows import (
    _ENABLE_FAIL, _enable_stable, _launcher, _run, fake_git,  # noqa: F401 — fake_git: fixture
)
from tests.test_acl3221_install_bat_fetch_no_prompt_windows import _DRIVER, ROOT

# ACL-1582: runs only in the Windows CI job; the reason is in the marker.
pytestmark = pytest.mark.windows_only(reason="runs the .bat launchers and installer on a silent network")

_NO_ANSWER = "GitHub did not answer within"


@pytest.fixture
def hanging(tmp_path, fake_git):
    """The hanging git first on PATH; fake_git's python.exe runs the real fetch limiter."""
    bin_dir, beat = make_hanging_git(tmp_path)
    env = base_env(tmp_path)
    env.update({"PATH": os.pathsep.join([str(bin_dir), str(fake_git[0]), env["PATH"]]),
                "PYTHONPATH": os.pathsep.join([str(bin_dir), str(fake_git[0])]),
                "HANG_BEAT": str(beat), "FAKE_GATE_LOG": str(tmp_path / "gate.log"),
                "REAL_GIT_FETCH": str(ROOT / RUNNER), "ACL_GIT_FETCH_TIMEOUT_S": str(LIMIT)})
    return env, beat


def _timed(script, cwd, env):
    started = time.monotonic()
    result = _run(script, cwd, env)
    return result, time.monotonic() - started


def test_the_bat_launcher_gives_up_and_starts_the_installed_version(hanging, fake_git, tmp_path):
    env, beat = hanging
    script, local = _launcher(tmp_path)
    result, took = _timed(script, tmp_path, env)

    assert took < 30, took
    assert _NO_ANSWER in result.stdout, result.stdout + result.stderr
    assert "could not reach GitHub - continuing with the installed version." in result.stdout
    assert result.stdout.rstrip().endswith(STARTED)
    assert result.returncode == 0
    assert_helper_stopped(beat)


def test_enabling_stable_updates_gives_up(hanging, fake_git, tmp_path):
    env, beat = hanging
    folder = tmp_path / "acl"
    folder.mkdir()
    result, took = _timed(_enable_stable(folder, fake_git[0]), folder, env)

    assert took < 30, took
    assert _NO_ANSWER in result.stdout, result.stdout + result.stderr
    assert _ENABLE_FAIL in result.stdout
    assert result.returncode == 1
    assert_helper_stopped(beat)


def test_the_windows_installer_fetch_gives_up_and_leaves_the_install(tmp_path):
    bin_dir, beat = make_hanging_git(tmp_path)
    # The installer also asks git for the origin and the tree state.
    module = bin_dir / "hanggit.py"
    module.write_text(module.read_text(encoding="utf-8").replace(
        '    if " fetch " in args:',
        '    if " get-url " in args:\n        print(os.environ["FAKE_ORIGIN"])\n        return 0\n'
        '    if " fetch " in args:'), encoding="utf-8")
    (tmp_path / "driver.ps1").write_text(_DRIVER, encoding="utf-8")
    folder = tmp_path / "Documents" / "ACL"
    (folder / ".git").mkdir(parents=True)
    env = base_env(tmp_path)
    env.update({"PYTHONPATH": str(bin_dir), "HANG_BEAT": str(beat), "FAKE_ORIGIN": PROJECT_URL,
                "ACL_GIT_FETCH_TIMEOUT_S": str(LIMIT)})
    started = time.monotonic()
    result = subprocess.run(
        [shutil.which("powershell.exe"), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
         str(tmp_path / "driver.ps1"), "-Bat", str(ROOT / "Install ACL.bat"), "-Git", str(bin_dir / "git.exe"),
         "-Folder", str(folder)],
        env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)

    assert time.monotonic() - started < 40
    message = " ".join(result.stdout.split())
    assert f"no answer within {LIMIT} seconds" in message, result.stdout + result.stderr
    assert "an existing ACL install is untouched" in message
    assert result.returncode == 1
    assert sorted(p.name for p in folder.iterdir()) == [".git"]
    assert_helper_stopped(beat)

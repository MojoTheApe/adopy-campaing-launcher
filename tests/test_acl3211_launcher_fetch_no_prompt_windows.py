"""start_dashboard.bat и enable_stable_updates.bat: git fetch не спрашивает учётку (ACL-3211).

Блок обновлений start_dashboard.bat с местом вызова и копия
enable_stable_updates.bat запускаются в cmd.exe: с поддельным git.exe, который
записывает окружение и аргументы, и с настоящим git против локального сервера,
всегда требующего вход. Поддельный git — настоящий .exe (обёртка pip/distlib):
.cmd, вызванный из .bat без `call`, не вернул бы управление. Пояснения — в
test_acl3211_launcher_fetch_no_prompt.py.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.acl3211_launcher_harness import (
    BAT_LABEL, FAKE_GIT_PY, ROOT, RUNNER, SSH_CASES, STARTED, assert_no_prompt_fetch, base_env, fetches, launcher_text,
    private_github, prompting_env,  # noqa: F401 — private_github: фикстура
)

# ACL-1582: файл идёт только в Windows-задание CI; причина — в маркере.
pytestmark = pytest.mark.windows_only(reason="runs start_dashboard.bat and enable_stable_updates.bat in cmd.exe")

_LEAK = "echo AFTER [%GIT_ASKPASS%] [%GIT_TERMINAL_PROMPT%] [%GIT_SSH_COMMAND%]\r\n"
_ENABLE_FAIL = "ERROR: could not fetch the promoted channel origin/main."
# & и кавычки в команде ssh: без отложенного раскрытия cmd разрезал бы строку.
_SPECIAL = '"C:/x&y/ssh.exe" -i "C:/a b/k"'
BAT_SSH_CASES = {**SSH_CASES, "special_characters": ({"GIT_SSH_COMMAND": _SPECIAL}, _SPECIAL + " -o BatchMode=yes")}


_FAKE_GATE_PY = r"""import os, subprocess, sys

def main():
    if sys.argv[1].endswith("acl_git_fetch.py"):  # the real fetch limiter (ACL-3222)
        return subprocess.call([sys.executable, os.environ["REAL_GIT_FETCH"], *sys.argv[2:]])
    with open(os.environ["FAKE_GATE_LOG"], "a", encoding="utf-8") as log:
        log.write(" ".join(sys.argv[1:]) + chr(10))
    return 1
"""


def _exe(scripts, folder, name, module):
    maker = scripts.ScriptMaker(None, str(folder))
    maker.executable = sys.executable
    maker.variants = {""}
    made = maker.make(f"{name} = {module}:main")
    assert any(m.endswith(name + ".exe") for m in made), made


@pytest.fixture
def fake_git(tmp_path):
    """git.exe в PATH и python.exe-гейт для копии enable_stable_updates.bat."""
    scripts = pytest.importorskip("pip._vendor.distlib.scripts")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "fakegit.py").write_text(FAKE_GIT_PY, encoding="utf-8")
    (bin_dir / "fakegate.py").write_text(_FAKE_GATE_PY, encoding="utf-8")
    _exe(scripts, bin_dir, "git", "fakegit")
    _exe(scripts, bin_dir, "python", "fakegate")
    return bin_dir, tmp_path / "git.log"


def _env(fake_git, tmp_path, **extra):
    bin_dir, log = fake_git
    env = base_env(tmp_path)
    env["PATH"] = str(bin_dir) + os.pathsep + env["PATH"]
    env["FAKE_GIT_LOG"] = str(log)
    env["PYTHONPATH"] = str(bin_dir)
    env["FAKE_GATE_LOG"] = str(tmp_path / "gate.log")
    env["REAL_GIT_FETCH"] = str(ROOT / RUNNER)
    env.update(extra)
    return env


def _run(script, cwd, env):
    return subprocess.run(["cmd.exe", "/d", "/c", str(script)], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=60)


def _crlf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\n", "\r\n")


# ── start_dashboard.bat ───────────────────────────────────────────────────────

def _launcher(tmp_path, tail=""):
    """Место вызова обновления, «старт дашборда», затем подпрограммы с :update."""
    text = launcher_text("start_dashboard.bat")
    call_site = text[text.index('set "UPDATE_NOW="'):text.index("\nnetstat -aon")]
    subroutines = text[text.index("\n:update\n"):]
    local = tmp_path / "localappdata"
    (local / "ACL").mkdir(parents=True, exist_ok=True)
    (local / "ACL" / "update_once").write_text("", encoding="utf-8")
    python = tmp_path / ".venv" / "Scripts" / "python.exe"
    python.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(tmp_path / "bin" / "python.exe", python)
    (tmp_path / "scripts").mkdir(exist_ok=True)
    shutil.copyfile(ROOT / RUNNER, tmp_path / RUNNER)
    script = tmp_path / "harness.bat"
    script.write_text(
        "@echo off\r\nsetlocal\r\nset \"PY=python\"\r\nset \"BOOTSTRAP_PY=python\"\r\n"
        + _crlf(call_site) + "\r\n" + tail + f"echo {STARTED}\r\nexit /b 0\r\n" + _crlf(subroutines),
        encoding="utf-8", newline="")
    return script, local


def test_the_update_fetch_runs_without_any_prompt(fake_git, tmp_path):
    script, local = _launcher(tmp_path)
    result = _run(script, tmp_path, _env(fake_git, tmp_path, **prompting_env()))

    calls = fetches(fake_git[1])
    assert len(calls) == 1, result.stdout + result.stderr
    assert_no_prompt_fetch(calls[0])
    assert "could not reach GitHub - continuing with the installed version." in result.stdout
    assert result.stdout.rstrip().endswith(STARTED), "дашборд должен запуститься на текущей версии"
    assert result.returncode == 0
    assert not (local / "ACL" / "update_once").exists(), "одноразовая просьба не должна повторяться"


def test_a_successful_fetch_goes_on_with_the_update(fake_git, tmp_path):
    script, _ = _launcher(tmp_path)
    result = _run(script, tmp_path, _env(fake_git, tmp_path, FAKE_FETCH_OK="1"))

    assert "could not reach GitHub" not in result.stdout
    assert "promoted channel origin/main is unavailable - skipping update." in result.stdout
    assert result.stdout.rstrip().endswith(STARTED)


@pytest.mark.parametrize("case", sorted(BAT_SSH_CASES))
def test_ssh_runs_in_batch_mode_keeping_the_users_own_command(fake_git, tmp_path, case):
    given, expected = BAT_SSH_CASES[case]
    script, _ = _launcher(tmp_path)
    _run(script, tmp_path, _env(fake_git, tmp_path, **given))
    assert fetches(fake_git[1])[0]["GIT_SSH_COMMAND"] == expected


def test_a_core_ssh_command_with_special_characters_is_kept(fake_git, tmp_path):
    script, _ = _launcher(tmp_path)
    _run(script, tmp_path, _env(fake_git, tmp_path, FAKE_CORE_SSH=_SPECIAL))
    assert fetches(fake_git[1])[0]["GIT_SSH_COMMAND"] == _SPECIAL + " -o BatchMode=yes"


def test_the_launcher_keeps_its_own_environment(fake_git, tmp_path):
    """Переменные ставятся только для fetch: дальше скрипт живёт с прежними."""
    script, _ = _launcher(tmp_path, tail=_LEAK)
    result = _run(script, tmp_path, _env(fake_git, tmp_path, GIT_ASKPASS="C:\\ask-the-user.exe"))
    assert "AFTER [C:\\ask-the-user.exe] [] []" in result.stdout


def _real_git_env(private_github, fake_git):
    """Real git; the fake .venv python only forwards to the fetch limiter."""
    env = dict(private_github["env"])
    env.update({"PYTHONPATH": str(fake_git[0]), "REAL_GIT_FETCH": str(ROOT / RUNNER)})
    return env


def test_a_real_fetch_that_needs_a_login_starts_the_dashboard_without_asking(private_github, fake_git, tmp_path):
    script, _ = _launcher(tmp_path)
    for folder in (".venv", "scripts"):  # the launcher runs the limiter from its checkout
        shutil.copytree(tmp_path / folder, private_github["repo"] / folder)
    result = _run(script, private_github["repo"], _real_git_env(private_github, fake_git))

    assert private_github["server"].hits >= 1, "fetch не дошёл до сервера — тест ничего не проверил"
    assert not private_github["marker"].exists(), "git спросил учётку через askpass"
    assert "could not reach GitHub - continuing with the installed version." in result.stdout
    assert result.stdout.rstrip().endswith(STARTED)
    assert result.returncode == 0


# ── enable_stable_updates.bat ─────────────────────────────────────────────────

def _enable_stable(folder, gate_dir=None, leak=False):
    """Копия enable_stable_updates.bat в `folder` (он сам делает cd в свою папку).

    Её python.exe — поддельный гейт из `gate_dir`: записывает argv и отвечает
    «не пройден», так что auto_update не пишется. Без `gate_dir` — пустой файл,
    до которого дело не доходит: fetch падает раньше.
    """
    text = (ROOT / "enable_stable_updates.bat").read_bytes().decode("utf-8")
    if leak:
        call = "call " + BAT_LABEL + "\r\n"
        assert call in text, "fetch должен идти через подпрограмму"
        text = text.replace(call, call + _LEAK)
    script = folder / "enable_stable_updates.bat"
    script.write_bytes(text.encode("utf-8"))
    python = folder / ".venv" / "Scripts" / "python.exe"
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_bytes((gate_dir / "python.exe").read_bytes() if gate_dir else b"")
    return script


def test_enabling_stable_updates_fetches_without_any_prompt(fake_git, tmp_path):
    folder = tmp_path / "acl"
    folder.mkdir()
    script = _enable_stable(folder, fake_git[0])
    result = _run(script, folder, _env(fake_git, tmp_path, **prompting_env()))

    calls = fetches(fake_git[1])
    assert len(calls) == 1, result.stdout + result.stderr
    assert_no_prompt_fetch(calls[0])
    assert _ENABLE_FAIL in result.stdout
    assert result.returncode == 1
    assert not (tmp_path / "localappdata" / "ACL" / "auto_update").exists()


def test_a_successful_enable_fetch_goes_on_to_the_gate(fake_git, tmp_path):
    folder = tmp_path / "acl"
    folder.mkdir()
    script = _enable_stable(folder, fake_git[0])
    result = _run(script, folder, _env(fake_git, tmp_path, FAKE_FETCH_OK="1"))

    assert _ENABLE_FAIL not in result.stdout
    assert "Stable updates were NOT enabled." in result.stdout  # поддельный гейт ответил «нет»
    gate = (tmp_path / "gate.log").read_text(encoding="utf-8").split()
    assert gate == [str(Path("scripts") / "acl_update_gate.py"), "--candidate", "origin/main", "--enroll"]
    assert not (tmp_path / "localappdata" / "ACL" / "auto_update").exists()


@pytest.mark.parametrize("case", sorted(BAT_SSH_CASES))
def test_enable_ssh_runs_in_batch_mode_keeping_the_users_own_command(fake_git, tmp_path, case):
    given, expected = BAT_SSH_CASES[case]
    folder = tmp_path / "acl"
    folder.mkdir()
    script = _enable_stable(folder, fake_git[0])
    _run(script, folder, _env(fake_git, tmp_path, **given))
    assert fetches(fake_git[1])[0]["GIT_SSH_COMMAND"] == expected


def test_enable_keeps_its_own_environment(fake_git, tmp_path):
    folder = tmp_path / "acl"
    folder.mkdir()
    script = _enable_stable(folder, fake_git[0], leak=True)
    result = _run(script, folder, _env(fake_git, tmp_path, FAKE_FETCH_OK="1", GIT_ASKPASS="C:\\ask-the-user.exe"))
    assert "AFTER [C:\\ask-the-user.exe] [] []" in result.stdout


def test_a_real_enable_fetch_that_needs_a_login_fails_plainly_without_asking(private_github, fake_git, tmp_path):
    script = _enable_stable(private_github["repo"], fake_git[0])
    result = _run(script, private_github["repo"], _real_git_env(private_github, fake_git))

    assert private_github["server"].hits >= 1, "fetch не дошёл до сервера — тест ничего не проверил"
    assert not private_github["marker"].exists(), "git спросил учётку через askpass"
    assert _ENABLE_FAIL in result.stdout
    assert result.returncode == 1

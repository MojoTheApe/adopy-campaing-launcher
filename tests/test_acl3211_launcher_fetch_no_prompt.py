"""Запуск и установка ACL: git fetch никогда не спрашивает учётку (ACL-3211).

Когда репозиторий проекта станет приватным, `git fetch` в start_dashboard.sh и
«Install ACL.command» на ПК без сохранённой учётки GitHub получит отказ. Без
защиты git открыл бы окно входа (askpass / Git Credential Manager) или ждал бы
ответа в консоли — и дашборд не запустился бы. Те же правила, что у
scripts/acl_update_gate.py и src/web/acl_update.py (ACL-3205).

В start_dashboard.sh fetch вынесен в scripts/acl_launcher_git_fetch.sh: строка
вызова той же длины, что и прежний `git fetch` (см. test_acl3211_launcher_offsets.py).
Настоящий кусок скрипта запускается в bash отдельно: с поддельным git, который
записывает окружение и аргументы, и с настоящим git против локального сервера,
всегда требующего вход. Общие помощники — tests/acl3211_launcher_harness.py;
.bat — test_acl3211_launcher_fetch_no_prompt_windows.py.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.acl3222_hanging_git import make_exe, shim
from tests.acl3211_launcher_harness import (
    FAKE_GIT_PY, HELPER, HELPER_CALL, ROOT, SSH_CASES, STARTED, assert_no_prompt_env, assert_no_prompt_fetch, base_env, fetches,
    launcher_text, private_github, prompting_env,  # noqa: F401 — private_github: фикстура
)

_BASH = shutil.which("bash")

pytestmark = pytest.mark.skipif(not _BASH, reason="bash is required to run the shell scripts")

_LEAK = 'echo "AFTER [${GIT_ASKPASS-}] [${GIT_TERMINAL_PROMPT-}] [${GIT_SSH_COMMAND-}]"\n'
_INSTALL_FAIL = "FAIL: Could not fetch the production release from GitHub."


@pytest.fixture
def fake_git(tmp_path):
    """git в PATH: обёртка-скрипт над модулем поддельного git (журнал в FAKE_GIT_LOG)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "fakegit.py").write_text(FAKE_GIT_PY, encoding="utf-8")
    git = bin_dir / "git"
    python = Path(sys.executable).as_posix()
    git.write_text(f'#!/bin/sh\nexec "{python}" "{(bin_dir / "fakegit.py").as_posix()}" "$@"\n',
                   encoding="utf-8", newline="\n")
    git.chmod(0o755)
    shim(bin_dir / "python3")  # the fetch limiter (ACL-3222) when there is no .venv
    if os.name == "nt":  # linux-ok: extra git.exe, the limiter cannot run the sh wrapper on Windows
        make_exe(bin_dir, "git", "fakegit")
    return bin_dir, tmp_path / "git.log"


def _env(fake_git, tmp_path, **extra):
    bin_dir, log = fake_git
    env = base_env(tmp_path)
    env["PYTHONPATH"] = str(bin_dir)
    env["PATH"] = str(bin_dir) + os.pathsep + env["PATH"]
    env["FAKE_GIT_LOG"] = str(log)
    env.update(extra)
    return env


def _run(script, cwd, env):
    return subprocess.run([_BASH, script.as_posix()], cwd=cwd, env=env, capture_output=True,
                          text=True, timeout=60)


# ── start_dashboard.sh: обновление при перезапуске ────────────────────────────

def _launcher(tmp_path, tail=""):
    """Блок обновлений start_dashboard.sh с местом вызова, затем «старт дашборда»."""
    text = launcher_text("start_dashboard.sh")
    # Помощник лежит в scripts/ checkout'а; обвязка работает в другой папке,
    # поэтому вызов ведёт на настоящий файл по полному пути.
    assert text.count(HELPER_CALL) == 1
    text = text.replace(HELPER_CALL, f"sh '{(ROOT / HELPER).as_posix()}'")
    start = text.index("# ---------------------------------------------------------------- Updates")
    end = text.index("\nif lsof -nP")
    config = tmp_path / "config"
    config.mkdir(exist_ok=True)
    (config / "update_once").write_text("", encoding="utf-8")
    script = tmp_path / "harness.sh"
    script.write_text(
        "CONFIG_DIR='" + config.as_posix() + "'\n"
        "PY=false\nBOOTSTRAP_PY=false\n"
        "pause_exit() { echo \"PAUSE_EXIT $1\"; exit \"$1\"; }\n"
        + text[start:end] + "\n" + tail + f"echo '{STARTED}'\n",
        encoding="utf-8", newline="\n")
    return script, config


def test_the_update_fetch_runs_without_any_prompt(fake_git, tmp_path):
    script, config = _launcher(tmp_path)
    result = _run(script, tmp_path, _env(fake_git, tmp_path, **prompting_env()))

    calls = fetches(fake_git[1])
    assert len(calls) == 1, result.stdout + result.stderr
    assert_no_prompt_fetch(calls[0])
    assert "could not reach GitHub - continuing with the installed version." in result.stdout
    assert result.stdout.rstrip().endswith(STARTED), "дашборд должен запуститься на текущей версии"
    assert result.returncode == 0
    assert not (config / "update_once").exists(), "одноразовая просьба не должна повторяться"


def test_a_successful_fetch_goes_on_with_the_update(fake_git, tmp_path):
    """Защита не ломает обычный путь: с учёткой fetch проходит и обновление идёт дальше."""
    script, _ = _launcher(tmp_path)
    result = _run(script, tmp_path, _env(fake_git, tmp_path, FAKE_FETCH_OK="1"))

    assert "could not reach GitHub" not in result.stdout
    # Поддельный git не знает origin/main — следующий шаг обновления это и говорит.
    assert "promoted channel origin/main is unavailable - skipping update." in result.stdout
    assert result.stdout.rstrip().endswith(STARTED)


@pytest.mark.parametrize("case", sorted(SSH_CASES))
def test_ssh_runs_in_batch_mode_keeping_the_users_own_command(fake_git, tmp_path, case):
    given, expected = SSH_CASES[case]
    script, _ = _launcher(tmp_path)
    _run(script, tmp_path, _env(fake_git, tmp_path, **given))
    assert fetches(fake_git[1])[0]["GIT_SSH_COMMAND"] == expected


def test_the_launcher_shell_keeps_its_own_environment(fake_git, tmp_path):
    """Переменные ставятся только для fetch: дальше скрипт живёт с прежними."""
    script, _ = _launcher(tmp_path, tail=_LEAK)
    result = _run(script, tmp_path, _env(fake_git, tmp_path, GIT_ASKPASS="ask-the-user.exe"))
    assert "AFTER [ask-the-user.exe] [] []" in result.stdout


def _with_python3(env, tmp_path):
    """The fetch limiter's python3, without putting the fake git on PATH."""
    shim(tmp_path / "python3-bin" / "python3")
    return {**env, "PATH": str(tmp_path / "python3-bin") + os.pathsep + env["PATH"]}


def test_a_real_fetch_that_needs_a_login_starts_the_dashboard_without_asking(private_github, tmp_path):
    script, _ = _launcher(tmp_path)
    result = _run(script, private_github["repo"], _with_python3(private_github["env"], tmp_path))

    assert private_github["server"].hits >= 1, "fetch не дошёл до сервера — тест ничего не проверил"
    assert not private_github["marker"].exists(), "git спросил учётку через askpass"
    assert "could not reach GitHub - continuing with the installed version." in result.stdout
    assert result.stdout.rstrip().endswith(STARTED)
    assert result.returncode == 0


# ── Install ACL.command: fetch выпуска при обновлении установки ───────────────

def _installer(tmp_path, checkout, fresh="0", tail=""):
    """Fetch выпуска из «Install ACL.command» вместе с его помощником."""
    text = launcher_text("Install ACL.command")
    helper = text.index("git_no_prompt() (")
    start = text.rfind("\n\n", 0, helper) + 2  # вместе с поясняющим комментарием
    end = text.index("\n", text.index('|| fail "Could not fetch the production release from GitHub.'))
    script = tmp_path / "install-harness.sh"
    script.write_text(
        "fail() { echo \"FAIL: $*\"; exit 1; }\n"
        f"FRESH={fresh}\n"
        "CHECKOUT='" + checkout.as_posix() + "'\n"
        + text[start:end] + "\n" + tail + "echo 'HARNESS: fetched'\n",
        encoding="utf-8", newline="\n")
    return script


def _installer_args(checkout):
    return f"-C {checkout.as_posix()} fetch --quiet origin main:refs/remotes/origin/main --tags"


def test_the_installer_update_fetch_runs_without_any_prompt(fake_git, tmp_path):
    script = _installer(tmp_path, tmp_path)
    result = _run(script, tmp_path, _env(fake_git, tmp_path, **prompting_env()))

    calls = fetches(fake_git[1])
    assert len(calls) == 1, result.stdout + result.stderr
    assert calls[0]["ARGS"] == "-c core.askPass= " + _installer_args(tmp_path)
    assert_no_prompt_env(calls[0])
    assert calls[0]["GIT_SSH_COMMAND"] == "ssh -o BatchMode=yes"
    assert _INSTALL_FAIL in result.stdout
    assert "gh auth login" in result.stdout, "сообщение должно сказать, как войти"
    assert result.returncode == 1


def test_right_after_a_fresh_clone_the_fetch_may_still_ask(fake_git, tmp_path):
    """Свежая установка: человек только что входил для clone — fetch как раньше."""
    script = _installer(tmp_path, tmp_path, fresh="1")
    _run(script, tmp_path, _env(fake_git, tmp_path, GIT_TERMINAL_PROMPT="1"))
    call = fetches(fake_git[1])[0]
    assert call["ARGS"] == _installer_args(tmp_path)
    assert call["GIT_TERMINAL_PROMPT"] == "1"


def test_a_successful_installer_fetch_goes_on(fake_git, tmp_path):
    script = _installer(tmp_path, tmp_path)
    result = _run(script, tmp_path, _env(fake_git, tmp_path, FAKE_FETCH_OK="1"))
    assert "FAIL:" not in result.stdout
    assert result.stdout.rstrip().endswith("HARNESS: fetched")


@pytest.mark.parametrize("case", sorted(SSH_CASES))
def test_the_installer_ssh_runs_in_batch_mode_keeping_the_users_own_command(fake_git, tmp_path, case):
    given, expected = SSH_CASES[case]
    script = _installer(tmp_path, tmp_path)
    _run(script, tmp_path, _env(fake_git, tmp_path, **given))
    assert fetches(fake_git[1])[0]["GIT_SSH_COMMAND"] == expected


def test_the_installer_keeps_its_own_environment(fake_git, tmp_path):
    script = _installer(tmp_path, tmp_path, tail=_LEAK)
    result = _run(script, tmp_path, _env(fake_git, tmp_path, FAKE_FETCH_OK="1", GIT_ASKPASS="ask-the-user.exe"))
    assert "AFTER [ask-the-user.exe] [] []" in result.stdout


def test_a_real_installer_fetch_that_needs_a_login_fails_plainly_without_asking(private_github, tmp_path):
    script = _installer(tmp_path, private_github["repo"])
    result = _run(script, private_github["repo"], _with_python3(private_github["env"], tmp_path))

    assert private_github["server"].hits >= 1, "fetch не дошёл до сервера — тест ничего не проверил"
    assert not private_github["marker"].exists(), "git спросил учётку через askpass"
    assert _INSTALL_FAIL in result.stdout
    assert result.returncode == 1

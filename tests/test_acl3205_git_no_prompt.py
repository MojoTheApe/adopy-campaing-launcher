"""Git в acl_update никогда не спрашивает учётку и не виснет (ACL-3205).

Когда репозиторий проекта станет приватным, `git fetch` значка версии на ПК
без сохранённой учётки GitHub получит 401. Без защиты git открыл бы окно входа
(askpass / Git Credential Manager) или ждал бы ответа в консоли. Здесь git
поднимает настоящий fetch против локального сервера, который всегда отвечает
401: askpass вызываться не должен, fetch должен быстро упасть, а значок —
показать обычное «release unknown» без повторов подряд.
"""
from __future__ import annotations

import http.server
import os
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.web import acl_update as u  # noqa: E402

TAG = "acl-release-2026-12-11.0900"


# ── окружение каждого вызова git ──────────────────────────────────────────

def test_every_git_call_runs_without_any_prompt(monkeypatch):
    for name in ("GIT_ASKPASS", "SSH_ASKPASS", "git_askpass"):
        monkeypatch.setenv(name, "/bin/ask-the-user")
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "1")
    monkeypatch.setenv("GCM_INTERACTIVE", "always")
    monkeypatch.setenv("ACL3205_KEEP_ME", "yes")
    seen: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(argv, **kwargs):
        seen.append((list(argv), dict(kwargs.get("env") or {})))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(u.subprocess, "run", fake_run)
    monkeypatch.setattr("scripts.acl_git_fetch.run_bounded", fake_run)  # fetch: time limit (ACL-3222)
    u._git("fetch", "--quiet", "origin", "main", "--tags")
    u._git_out("rev-parse", "HEAD")

    assert len(seen) == 2
    for argv, env in seen:
        assert env, "git запущен с окружением по умолчанию — askpass не убран"
        assert env["GIT_TERMINAL_PROMPT"] == "0"
        assert env["GCM_INTERACTIVE"] == "never"
        assert not {k.upper() for k in env} & {"GIT_ASKPASS", "SSH_ASKPASS"}
        assert env["ACL3205_KEEP_ME"] == "yes", "остальное окружение должно сохраниться"
        assert argv[:3] == ["git", "-c", "core.askPass="], "core.askPass из конфига тоже не должен сработать"
    assert seen[0][0][3:] == ["fetch", "--quiet", "origin", "main", "--tags"]


def test_the_process_environment_itself_is_not_changed(monkeypatch):
    monkeypatch.setenv("GIT_ASKPASS", "/bin/ask-the-user")
    monkeypatch.setattr(u.subprocess, "run",
                        lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "", ""))
    u._git("status")
    assert os.environ["GIT_ASKPASS"] == "/bin/ask-the-user"


# ── настоящий fetch против сервера, требующего вход ───────────────────────

class _AlwaysUnauthorized(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 — имя задаёт http.server
        self.server.hits += 1  # type: ignore[attr-defined]
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="github"')
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_POST = do_GET

    def log_message(self, *args):  # тишина в выводе тестов
        pass


@pytest.fixture
def private_github(tmp_path, monkeypatch):
    """Клон, чей github.com-remote ведёт на локальный сервер, всегда отвечающий 401.

    Глобальный и системный конфиг git отключены (никакого GCM с этого ПК), а
    askpass-программа и core.askPass в конфиге клона записывают каждый вызов.
    """
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _AlwaysUnauthorized)
    server.hits = 0  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    repo = tmp_path / "clone"
    repo.mkdir()
    marker = tmp_path / "askpass-called.txt"
    askpass = tmp_path / "askpass.sh"
    askpass.write_text(f'#!/bin/sh\necho "$1" >> "{marker.as_posix()}"\necho nobody\n', encoding="utf-8", newline="\n")
    askpass.chmod(askpass.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    empty_global = tmp_path / "gitconfig-global"
    empty_global.write_text("", encoding="utf-8")

    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty_global))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_ASKPASS", askpass.as_posix())
    monkeypatch.setenv("SSH_ASKPASS", askpass.as_posix())
    monkeypatch.delenv("GIT_TERMINAL_PROMPT", raising=False)

    def git(*args):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)

    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    git("config", "commit.gpgsign", "false")
    git("config", "core.askPass", askpass.as_posix())
    git("config", f"url.http://127.0.0.1:{server.server_port}/.insteadOf", "https://github.com/")
    (repo / "a.txt").write_text("base\n", encoding="utf-8")
    git("add", "a.txt")
    git("commit", "-q", "-m", "base")
    url = "https://github.com/" + u.PROJECT_REPO + ".git"
    git("remote", "add", "origin", url)

    monkeypatch.setattr(u, "_ROOT", repo)
    monkeypatch.setattr(u, "_badge_state", {"checked": None, "fetching": False, "last": None})
    monkeypatch.setattr(u, "_latest_release_tag", lambda: TAG)
    try:
        yield {"repo": repo, "marker": marker, "server": server}
    finally:
        server.shutdown()
        server.server_close()


def test_a_fetch_that_needs_a_login_fails_fast_without_asking(private_github):
    started = time.monotonic()
    result = u._git("fetch", "--quiet", "origin", "main", "--tags", timeout=20)
    took = time.monotonic() - started

    assert private_github["server"].hits >= 1, "fetch не дошёл до сервера — тест ничего не проверил"
    assert result.returncode != 0
    assert not private_github["marker"].exists(), "git спросил учётку через askpass"
    assert took < 15


def test_the_badge_shows_could_not_check_after_an_auth_failure(private_github, monkeypatch):
    # `git remote -v` показывает адрес уже после insteadOf (127.0.0.1), поэтому
    # remote проекта называем сами; fetch всё равно идёт через настоящий git.
    monkeypatch.setattr(u, "_project_remote", lambda: "origin")
    u._badge_refresh()

    assert not private_github["marker"].exists(), "git спросил учётку через askpass"
    assert private_github["server"].hits >= 1
    state = u._badge_state
    assert state["fetching"] is False and state["checked"] is not None
    last = state["last"]
    assert last["known"] is False and last["kind"] == "unknown"
    assert last["text"] == "release unknown"

    # Неудача не запускает повтор сразу: следующий запрос шапки отдаёт тот же
    # «release unknown» и не трогает сеть до RELEASE_REFRESH_S.
    refreshes: list[int] = []
    monkeypatch.setattr(u, "_badge_refresh", lambda: refreshes.append(1))
    got = u.release_badge()
    assert refreshes == []
    assert got["channel"] == "source" and got["text"] == "release unknown"


def test_the_update_check_says_github_was_unreachable_after_an_auth_failure(private_github, monkeypatch, tmp_path):
    monkeypatch.setattr(u, "get_local_config_dir", lambda: str(tmp_path))
    u.forget_cache()
    try:
        got = u.check(use_cache=False)
    finally:
        u.forget_cache()

    assert not private_github["marker"].exists(), "git спросил учётку через askpass"
    assert private_github["server"].hits >= 1
    assert got["available"] is False
    assert "Could not reach GitHub" in got["note"]

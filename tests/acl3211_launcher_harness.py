"""Общие помощники ACL-3211: окружение, сервер «всегда 401», поддельный git и его журнал."""
from __future__ import annotations

import http.server
import os
import stat
import subprocess
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STARTED = "HARNESS: dashboard starts on the current version"
HELPER = "scripts/acl_launcher_git_fetch.sh"
RUNNER = "scripts/acl_git_fetch.py"  # the fetch time limit (ACL-3222)
HELPER_CALL = "sh " + HELPER
BAT_LABEL = ":git_fetch_origin_main_noprompt"
PROJECT_URL = "https://github.com/maragents/adopy-campaing-launcher.git"
LOGGED = ("GIT_TERMINAL_PROMPT", "GCM_INTERACTIVE", "GIT_ASKPASS", "SSH_ASKPASS", "GIT_SSH_COMMAND", "GIT_SSH")

# Варианты ssh: (что задано у пользователя, каким должен стать GIT_SSH_COMMAND у fetch).
# GIT_SSH без GIT_SSH_COMMAND (plink и т. п.) не перекрываем: GIT_SSH_COMMAND
# заменил бы программу пользователя. Это осознанное исключение из BatchMode.
SSH_CASES = {
    "default": ({}, "ssh -o BatchMode=yes"),
    "own_command": ({"GIT_SSH_COMMAND": "ssh -i acl_key"}, "ssh -i acl_key -o BatchMode=yes"),
    "core_ssh_command": ({"FAKE_CORE_SSH": "ssh -p 2222"}, "ssh -p 2222 -o BatchMode=yes"),
    "git_ssh_only": ({"GIT_SSH": "plink.exe"}, ""),
    "git_ssh_and_command": ({"GIT_SSH": "plink.exe", "GIT_SSH_COMMAND": "ssh -i acl_key"},
                            "ssh -i acl_key -o BatchMode=yes"),
}

# Поддельный git как модуль Python: в .sh его зовёт обёртка-скрипт, в .bat —
# настоящий .exe (обёртка pip/distlib), потому что .cmd, вызванный из .bat без
# `call`, не вернул бы управление.
FAKE_GIT_PY = r'''import os, sys

LOGGED = %r

def main():
    args = sys.argv[1:]
    joined = " " + " ".join(args) + " "
    with open(os.environ["FAKE_GIT_LOG"], "a", encoding="utf-8") as log:
        log.write("CALL" + chr(10))
        log.write("ARGS=" + " ".join(args) + chr(10))
        for name in LOGGED:
            log.write(name + "=" + os.environ.get(name, "") + chr(10))
    if " fetch " in joined:
        if os.environ.get("FAKE_FETCH_OK"):
            return 0
        sys.stderr.write("fatal: Authentication failed for 'https://github.com/x.git/'" + chr(10))
        return 128
    if " rev-parse --git-dir " in joined:
        print(".git")
        return 0
    if " config --get core.sshCommand " in joined:
        if os.environ.get("FAKE_CORE_SSH"):
            print(os.environ["FAKE_CORE_SSH"])
            return 0
        return 1
    return 128

if __name__ == "__main__":
    sys.exit(main())
''' % (LOGGED,)


def launcher_text(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def base_env(tmp_path: Path) -> dict[str, str]:
    """Окружение без настроек git этого ПК: ни глобального, ни системного конфига."""
    empty_global = tmp_path / "gitconfig-global"
    empty_global.write_text("", encoding="utf-8")
    env = {k: v for k, v in os.environ.items()
           if k.upper() not in {"GIT_ASKPASS", "SSH_ASKPASS", "GIT_SSH_COMMAND", "GIT_SSH",
                                "GIT_TERMINAL_PROMPT", "GCM_INTERACTIVE"}}
    env.update({"GIT_CONFIG_GLOBAL": str(empty_global), "GIT_CONFIG_NOSYSTEM": "1",
                "LOCALAPPDATA": str(tmp_path / "localappdata")})
    return env


def prompting_env(**extra: str) -> dict[str, str]:
    """Всё, что у пользователя могло бы открыть окно входа."""
    env = {"GIT_ASKPASS": "ask-the-user.exe", "SSH_ASKPASS": "ask-the-user.exe",
           "GIT_TERMINAL_PROMPT": "1", "GCM_INTERACTIVE": "always"}
    env.update(extra)
    return env


def read_log(log: Path) -> list[dict[str, str]]:
    """Вызовы поддельного git: по словарю на вызов."""
    calls: list[dict[str, str]] = []
    if not log.exists():
        return calls
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.rstrip()
        if line == "CALL":
            calls.append({})
        elif calls and "=" in line:
            key, _, value = line.partition("=")
            calls[-1][key] = value
    return calls


def fetches(log: Path) -> list[dict[str, str]]:
    return [c for c in read_log(log) if " fetch " in " " + c["ARGS"] + " "]


def assert_no_prompt_env(call: dict[str, str]) -> None:
    assert call["GIT_TERMINAL_PROMPT"] == "0"
    assert call["GCM_INTERACTIVE"] == "never"
    assert call["GIT_ASKPASS"] == "", "унаследованный askpass открыл бы окно"
    assert call["SSH_ASKPASS"] == "", "унаследованный askpass открыл бы окно"


def assert_no_prompt_fetch(call: dict[str, str]) -> None:
    assert call["ARGS"] == "-c core.askPass= fetch --quiet origin main --tags", call["ARGS"]
    assert_no_prompt_env(call)
    assert call["GIT_SSH_COMMAND"] == "ssh -o BatchMode=yes"


class _AlwaysUnauthorized(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 — имя задаёт http.server
        self.server.hits += 1  # type: ignore[attr-defined]
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="github"')
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_POST = do_GET

    def log_message(self, *args):
        pass


@pytest.fixture
def private_github(tmp_path):
    """Клон, чей origin (github.com) ведёт на локальный сервер, всегда отвечающий 401.

    Глобальный и системный конфиг git отключены (никакого GCM этого ПК), а
    askpass-программа в окружении и core.askPass в конфиге клона записывают
    каждый вызов.
    """
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _AlwaysUnauthorized)
    server.hits = 0  # type: ignore[attr-defined]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    repo = tmp_path / "clone"
    repo.mkdir()
    marker = tmp_path / "askpass-called.txt"
    askpass = tmp_path / "askpass.sh"
    askpass.write_text(f'#!/bin/sh\necho "$1" >> "{marker.as_posix()}"\necho nobody\n',
                       encoding="utf-8", newline="\n")
    askpass.chmod(askpass.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    env = base_env(tmp_path)
    env.update({"GIT_ASKPASS": askpass.as_posix(), "SSH_ASKPASS": askpass.as_posix()})

    def git(*args):
        subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True, text=True)

    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    git("config", "commit.gpgsign", "false")
    git("config", "core.askPass", askpass.as_posix())
    git("config", f"url.http://127.0.0.1:{server.server_port}/.insteadOf", "https://github.com/")
    (repo / "a.txt").write_text("base\n", encoding="utf-8")
    git("add", "a.txt")
    git("commit", "-q", "-m", "base")
    git("remote", "add", "origin", PROJECT_URL)
    try:
        yield {"repo": repo, "marker": marker, "server": server, "env": env}
    finally:
        server.shutdown()
        server.server_close()

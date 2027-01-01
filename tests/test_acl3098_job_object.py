"""ACL-3098: процессы сотрудников живут в Job Object шлюза (Windows).

Настоящие процессы: шлюз-подставка, его ребёнок, приостановленный старт. Останавливаются только
свои PID. Платформенно-нейтральные проверки того же кода — в `test_acl3098_children.py`.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest

from src.web_gateway import children as ch

pytestmark = pytest.mark.windows_only(reason="Win32 Job Object, CREATE_SUSPENDED and NtResumeProcess")

ROOT = Path(__file__).resolve().parents[1]


def _env(tmp_path: Path) -> dict[str, str]:
    return {"SYSTEMROOT": os.environ.get("SYSTEMROOT", ""), "ACL_CONFIG_DIR": str(tmp_path)}


def test_children_die_with_the_gateway_process():
    """A crashed gateway must not leave orphan workspaces (a restarted one would start a second ACL per folder)."""
    script = (
        "import sys, time\n"
        f"sys.path.insert(0, {str(ROOT)!r})\n"
        "from src.web_gateway.children import _default_spawn\n"
        "p = _default_spawn([sys.executable, '-c', 'import time; time.sleep(120)'], None, '.')\n"
        "print(p.pid, flush=True)\n"
        "time.sleep(120)\n"
    )
    gateway = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)
    try:
        child_pid = int(gateway.stdout.readline())
        assert psutil.pid_exists(child_pid)
    finally:
        gateway.kill()   # only our own PID
        gateway.wait(timeout=10)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            if psutil.Process(child_pid).status() == psutil.STATUS_ZOMBIE:
                break
        except psutil.NoSuchProcess:
            break
        time.sleep(0.2)
    else:
        psutil.Process(child_pid).kill()   # our own grandchild: do not leak it, then fail
        pytest.fail("workspace process outlived the gateway")


def test_assign_failure_kills_the_started_process(monkeypatch, tmp_path):
    class K32:
        def AssignProcessToJobObject(self, job, handle):  # noqa: N802 - Win32 name
            return 0

    monkeypatch.setattr(ch, "_kill_on_close_job", lambda: (K32(), 1))
    seen = []
    real_popen = ch.subprocess.Popen

    def popen(*a, **k):
        proc = real_popen(*a, **k)
        seen.append(proc)
        return proc

    monkeypatch.setattr(ch.subprocess, "Popen", popen)
    with pytest.raises(OSError):
        ch._default_spawn([sys.executable, "-c", "import time; time.sleep(60)"], _env(tmp_path), ".")
    assert len(seen) == 1
    seen[0].wait(timeout=10)
    # Windows can still list an ended process for a moment after wait() returned: wait until it is gone.
    deadline = time.monotonic() + 10
    while psutil.pid_exists(seen[0].pid):
        try:
            if psutil.Process(seen[0].pid).status() == psutil.STATUS_ZOMBIE:
                break
        except psutil.NoSuchProcess:
            break
        assert time.monotonic() < deadline, "the started process is still running"
        time.sleep(0.05)


def test_child_starts_suspended_and_is_resumed_only_inside_the_job(monkeypatch, tmp_path):
    flags = []
    real_popen = ch.subprocess.Popen

    def popen(*a, **k):
        flags.append(k.get("creationflags", 0))
        return real_popen(*a, **k)

    monkeypatch.setattr(ch.subprocess, "Popen", popen)
    proc = ch._default_spawn([sys.executable, "-c", "print('ran')"], _env(tmp_path), ".")
    assert proc.wait(timeout=30) == 0                      # resumed after assignment: it ran to the end
    assert flags[0] & ch.CREATE_SUSPENDED
    assert "ran" in (tmp_path / "logs" / "workspace.log").read_text(encoding="utf-8")

"""Run an update's `git fetch` with a time limit (ACL-3222).

git has no network timeout of its own: on a silent network a restart or update
would wait for ever. Used by start_dashboard.bat, enable_stable_updates.bat,
scripts/acl_launcher_git_fetch.sh and the dashboard's update check. The whole
process tree is stopped, so git's helper (git-remote-https, ssh) does not stay.

As a script: `python scripts/acl_git_fetch.py <git arguments>`; exit code is
git's, or 124 on timeout. ACL_GIT_FETCH_TIMEOUT_S changes the limit.
"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys

TIMEOUT_ENV = "ACL_GIT_FETCH_TIMEOUT_S"
DEFAULT_TIMEOUT_S = 180
TIMED_OUT = 124


def _kill_tree(process: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True, check=False)
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    process.kill()


def run_bounded(cmd: list[str], *, timeout: float, **popen) -> subprocess.CompletedProcess:
    """subprocess.run with a limit that also stops the children.

    subprocess.run(timeout=...) stops only git itself and, on Windows, then waits
    for the helper that still holds the output pipes.
    """
    cmd = [shutil.which(cmd[0]) or cmd[0], *cmd[1:]]
    process = subprocess.Popen(cmd, start_new_session=os.name != "nt", **popen)
    try:
        out, err = process.communicate(timeout=timeout)
    except BaseException:  # timeout, Ctrl+C or a closed window
        _kill_tree(process)
        try:
            process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        raise
    return subprocess.CompletedProcess(cmd, process.returncode, out, err)


def _limit() -> float:
    try:
        value = float(os.environ.get(TIMEOUT_ENV) or DEFAULT_TIMEOUT_S)
    except ValueError:
        return DEFAULT_TIMEOUT_S
    return value if value > 0 else DEFAULT_TIMEOUT_S


def _stop(signum, frame) -> None:
    raise SystemExit(128 + signum)


def main(args: list[str]) -> int:
    for name in ("SIGHUP", "SIGTERM"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), _stop)
    limit = _limit()
    try:
        return run_bounded(["git", *args], timeout=limit).returncode
    except subprocess.TimeoutExpired:
        print(f"  GitHub did not answer within {limit:g} seconds.", flush=True)
        return TIMED_OUT


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

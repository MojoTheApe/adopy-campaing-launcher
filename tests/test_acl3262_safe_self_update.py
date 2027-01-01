"""A launcher change that moves bytes no longer breaks the update (ACL-3262).

start_dashboard.bat runs from a copy of itself and start_dashboard.sh is parsed
as a whole before its first command, so the update can replace the file with
any other length. The "previous release" here is this branch's launcher and the
new one is the same file with bytes added or removed before the update step.
The sh file is rewritten in place (git itself gives a new inode, which bash
never sees); cmd.exe re-opens a .bat by name, so real git is enough there.
The update from the last release tag's launcher is in
test_acl3211_launcher_offsets.py and test_acl3211_launcher_swap_windows.py;
the in-place variant of the sh one is below.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.acl3211_launcher_harness import base_env
from tests.acl3211_launcher_swap import (
    HELPER, PORT_BUSY, ROOT, UPDATED, current, make_update, release_tag, released, released_launcher,
)

_BASH = shutil.which("bash")

_FAKE_PY = """#!/bin/sh
case "$*" in
*acl_git_fetch.py*) exec "$REAL_PY" "$@" ;;
*get_local_config_dir*) printf '%s\\n' "$SIM_CONFIG" ;;
*check-active*) exit 1 ;;
esac
exit 0
"""

def _sh_files() -> dict[str, bytes]:
    """The launcher and the scripts it runs before and during an update."""
    names = ("start_dashboard.sh", HELPER, "scripts/acl_git_fetch.py")
    return {name: current(name) for name in names if (ROOT / name).exists()}


# `merge` overwrites the running launcher in place, then moves HEAD.
_IN_PLACE_GIT = """#!/bin/sh
if [ "$1" = merge ]; then
    "$REAL_GIT" show origin/main:start_dashboard.sh >"$TMPDIR/incoming.sh" || exit 1
    cat "$TMPDIR/incoming.sh" >start_dashboard.sh
    exec "$REAL_GIT" update-ref HEAD origin/main
fi
exec "$REAL_GIT" "$@"
"""


def _executable(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    path.chmod(0o755)


def _update_in_place(tmp_path: Path, old: dict[str, bytes], new: dict[str, bytes]) -> tuple[str, str, bool]:
    env = base_env(tmp_path)
    checkout, before, after = make_update(tmp_path, env, old, new)
    config = tmp_path / "config"
    config.mkdir()
    (config / "update_once").write_text("", encoding="utf-8")
    _executable(checkout / ".venv" / "bin" / "python", _FAKE_PY)
    _executable(config / "runtimes" / after / "bin" / "python", _FAKE_PY)
    bin_dir = tmp_path / "bin"
    _executable(bin_dir / "curl", "#!/bin/sh\nexit 7\n")
    _executable(bin_dir / "lsof", "#!/bin/sh\nexit 0\n")  # port "busy": end of the run
    _executable(bin_dir / "git", _IN_PLACE_GIT)
    env.update({"PATH": str(bin_dir) + os.pathsep + env["PATH"], "SIM_CONFIG": config.as_posix(),
                "TMPDIR": tmp_path.as_posix(), "REAL_PY": Path(sys.executable).as_posix(), "REAL_GIT": Path(shutil.which("git")).as_posix()})
    result = subprocess.run([_BASH, "start_dashboard.sh"], cwd=checkout, env=env, stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, timeout=120)
    assert (checkout / "start_dashboard.sh").read_bytes() == new["start_dashboard.sh"], "the file was not rewritten"
    return result.stdout, result.stderr, result.returncode


def _shifted(data: bytes, mode: str) -> bytes:
    """The same launcher with more or fewer bytes above the update step."""
    head, _, tail = data.partition(b"\n")
    if mode == "longer":
        return head + b"\n# " + b"x" * 200 + b"\n" + tail
    cut = data.index(b"\nrun_update() {")
    lines = data[:cut].split(b"\n")
    kept = [line for number, line in enumerate(lines) if not (number and line.startswith(b"# "))]
    return b"\n".join(kept) + data[cut:]


@pytest.mark.skipif(not _BASH, reason="bash is required to run start_dashboard.sh")
@pytest.mark.parametrize("mode", ("longer", "shorter"))
def test_a_shifted_sh_launcher_does_not_break_the_update(mode, tmp_path):
    files = _sh_files()
    stdout, stderr, code = _update_in_place(
        tmp_path, files, {**files, "start_dashboard.sh": _shifted(files["start_dashboard.sh"], mode)})

    assert stderr == ""
    assert UPDATED in stdout and PORT_BUSY in stdout, stdout
    assert stdout.count("Checking for updates...") == 1
    assert code == 1


@pytest.mark.skipif(not _BASH, reason="bash is required to run start_dashboard.sh")
def test_the_last_releases_sh_launcher_survives_an_in_place_update_to_this_one(tmp_path):
    tag = release_tag()
    installed = released_launcher("start_dashboard.sh", tag)
    new = {**installed, **_sh_files()}
    stdout, stderr, _ = _update_in_place(tmp_path, installed, new)

    assert stderr == ""
    assert UPDATED in stdout and PORT_BUSY in stdout, stdout


@pytest.mark.parametrize("name", ("start_dashboard.sh", "Install ACL.command"))
def test_bash_parses_the_whole_script_before_running_it(name):
    lines = current(name).decode("utf-8").splitlines()
    code = [line for line in lines if line.strip() and not line.startswith("#")]
    assert code[0] == "{" and code[-1] == "}; exit $?", (code[0], code[-1])


def test_the_bat_launcher_restarts_the_checkouts_file_not_its_copy():
    text = current("start_dashboard.bat").decode("utf-8")
    assert text.count('start "" "%CD%\\start_dashboard.bat"') == 2  # linux-ok: text of the .bat, not a path
    assert 'start "" "%~f0"' not in text


def test_the_windows_installers_batch_lines_did_not_move():
    """"Install ACL.bat" run from the checkout is replaced by its own checkout step and
    cmd.exe reads on at the old offset; PowerShell already holds the rest in memory."""
    marker = b"# ACL_POWERSHELL_BEGIN"
    preamble = lambda data: data[:data.index(marker, data.index(b"\nset \"ACL_INSTALL_RC"))]  # noqa: E731
    assert preamble(current("Install ACL.bat")) == preamble(released("Install ACL.bat", release_tag()))

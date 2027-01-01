"""ACL-3222: a git that never answers a fetch, with a helper process like git-remote-https."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

LIMIT = 3  # seconds given to the fetch in tests

_HANGING_GIT_PY = r'''import os, subprocess, sys, time

BEAT = "import sys, time\nfor _ in range(600):\n    open(sys.argv[1], 'a').write('.')\n    time.sleep(0.1)\n"

def main():
    args = " " + " ".join(sys.argv[1:]) + " "
    if " fetch " in args:
        subprocess.Popen([sys.executable, "-c", BEAT, os.environ["HANG_BEAT"]])
        time.sleep(60)
    return 1 if " config " in args else (0 if " --git-dir " in args else 128)

if __name__ == "__main__":
    sys.exit(main())
'''


def make_exe(folder: Path, name: str, module: str) -> None:
    """A real .exe over a Python module (Windows: CreateProcess cannot run a script)."""
    scripts = pytest.importorskip("pip._vendor.distlib.scripts")
    maker = scripts.ScriptMaker(None, str(folder))
    maker.executable = sys.executable
    maker.variants = {""}
    made = maker.make(f"{name} = {module}:main")
    assert any(m.endswith(name + ".exe") for m in made), made


def shim(path: Path, *target: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    command = " ".join(f'"{t}"' for t in (Path(sys.executable).as_posix(), *target))
    path.write_text(f'#!/bin/sh\nexec {command} "$@"\n', encoding="utf-8", newline="\n")
    path.chmod(0o755)


def make_hanging_git(tmp_path: Path) -> tuple[Path, Path]:
    bin_dir = tmp_path / "hang-bin"
    bin_dir.mkdir()
    module = bin_dir / "hanggit.py"
    module.write_text(_HANGING_GIT_PY, encoding="utf-8")
    shim(bin_dir / "git", module.as_posix())
    shim(bin_dir / "python3")
    if os.name == "nt":
        make_exe(bin_dir, "git", "hanggit")
    return bin_dir, tmp_path / "beat.txt"


def assert_helper_stopped(beat: Path) -> None:
    assert beat.exists(), "the fake helper never started - the test checked nothing"
    time.sleep(0.5)
    before = beat.stat().st_size
    time.sleep(1.0)
    assert beat.stat().st_size == before, "git's helper process is still running after the timeout"

"""cmd.exe: start_dashboard.bat последнего выпуска обновляется до этой ветки на ходу (ACL-3211, F1).

Настоящий start_dashboard.bat выпуска запускается в клоне с настоящим git и
локальным origin, где ждёт эта ветка. `git merge --ff-only` заменяет файл, а cmd
читает дальше со старого байтового смещения уже в новом файле. Итог сравнивается
с контрольным прогоном, где выпуск обновляется до самого себя. Сдвинутый на
несколько байт запускатель тот же прогон ломает — так видно, что симуляция ловит
ровно эту ошибку. Помощники — tests/acl3211_launcher_swap.py; почему так —
test_acl3211_launcher_offsets.py.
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
    PORT_BUSY, RUNNER, UPDATED, crlf, current, make_update, normalized, pre_helper_release_tag, release_tag, released,
    released_launcher,
)

# ACL-1582: файл идёт только в Windows-задание CI; причина — в маркере.
pytestmark = pytest.mark.windows_only(reason="runs start_dashboard.bat in cmd.exe while git replaces it")

_FAKE_PY = r"""import os, subprocess, sys

def main():
    args = " ".join(sys.argv[1:])
    with open(os.environ["SIM_LOG"], "a", encoding="utf-8") as log:
        log.write("PY " + args + chr(10))
    if "acl_git_fetch.py" in args:  # the real fetch limiter (ACL-3222)
        return subprocess.call([os.environ["REAL_PY"], *sys.argv[1:]])
    return 1 if "check-active" in args else 0
"""
_FAKE_CURL = "import sys\n\ndef main():\n    return 7\n"
# Порт «занят»: на этом прогон заканчивается (pause без консоли не ждёт).
_FAKE_NETSTAT = ("def main():\n    print('  TCP    0.0.0.0:9090    0.0.0.0:0    LISTENING    4242')\n"
                 "    return 0\n")


def _exe(scripts, folder: Path, name: str, module: str) -> Path:
    maker = scripts.ScriptMaker(None, str(folder))
    maker.executable = sys.executable
    maker.variants = {""}
    made = maker.make(f"{name} = {module}:main")
    exe = [m for m in made if m.endswith(name + ".exe")]
    assert exe, made
    return Path(exe[0])


@pytest.fixture(scope="module")
def newest():
    """Последний выпуск — то, что сейчас запущено у машин."""
    return release_tag()


@pytest.fixture(scope="module", params=("newest", "pre-helper"))
def swap_base(request):
    """Обновление «на ходу» проверяется и с последнего выпуска, и с выпуска до ACL-3211."""
    return release_tag() if request.param == "newest" else pre_helper_release_tag()


@pytest.fixture
def fakes(tmp_path):
    """python.exe (журнал вызовов), curl.exe (дашборд не отвечает), netstat.exe (порт занят)."""
    scripts = pytest.importorskip("pip._vendor.distlib.scripts")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for module, text in (("fakepy", _FAKE_PY), ("fakecurl", _FAKE_CURL), ("fakenetstat", _FAKE_NETSTAT)):
        (bin_dir / f"{module}.py").write_text(text, encoding="utf-8")
    _exe(scripts, bin_dir, "curl", "fakecurl")
    _exe(scripts, bin_dir, "netstat", "fakenetstat")
    python_dir = tmp_path / "python"
    python_dir.mkdir()
    return bin_dir, _exe(scripts, python_dir, "python", "fakepy")


def _simulate(root: Path, fakes, old: bytes, new: bytes, tag: str = "") -> dict[str, str]:
    """`tag` — the installed release, so its helper files are present; else this branch's."""
    extra = released_launcher("start_dashboard.bat", tag) if tag else {RUNNER: current(RUNNER)}
    installed = {name: data for name, data in extra.items() if name != "start_dashboard.bat"}
    root.mkdir(parents=True)
    bin_dir, python = fakes
    env = base_env(root)
    checkout, before, after = make_update(root, env, {**installed, "start_dashboard.bat": old},
                                          {**installed, "start_dashboard.bat": new, RUNNER: current(RUNNER)})
    local = root / "localappdata"
    (local / "ACL").mkdir(parents=True)
    (local / "ACL" / "update_once").write_text("", encoding="utf-8")
    for target in (checkout / ".venv" / "Scripts" / "python.exe",
                   local / "ACL" / "runtimes" / after / "Scripts" / "python.exe"):
        target.parent.mkdir(parents=True)
        shutil.copyfile(python, target)
    log = root / "sim.log"
    env.update({"PATH": str(bin_dir) + os.pathsep + env["PATH"], "PYTHONPATH": str(bin_dir),
                "SIM_LOG": str(log), "REAL_PY": sys.executable, "LOCALAPPDATA": str(local), "TEMP": str(root), "TMP": str(root)})
    result = subprocess.run(["cmd.exe", "/d", "/c", str(checkout / "start_dashboard.bat")], cwd=checkout,
                            env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=checkout, env=env, capture_output=True,
                          text=True).stdout.strip()
    calls = log.read_text(encoding="utf-8").replace(str(root), "<tmp>") if log.exists() else ""
    return {"stdout": normalized(result.stdout, before, after),
            "stderr": result.stderr,
            "rc": str(result.returncode),
            "calls": normalized(calls, before, after),
            "updated": str(head == after)}


def test_the_released_bat_launcher_updates_to_this_branch_and_goes_on(swap_base, fakes, tmp_path):
    old = released("start_dashboard.bat", swap_base)
    swap = _simulate(tmp_path / "swap", fakes, old, current("start_dashboard.bat"), swap_base)
    control = _simulate(tmp_path / "control", fakes, old, old, swap_base)

    assert control["updated"] == "True" and UPDATED in control["stdout"], control
    assert PORT_BUSY in control["stdout"], control
    assert swap == control, "after the update the launcher must reach the same end as the control run"


def test_a_launcher_shifted_by_a_few_bytes_breaks_the_same_run(newest, fakes, tmp_path):
    """Контроль самой симуляции: сдвиг байтов (как в первой версии PR, −11 Б) ломает прогон."""
    old = released("start_dashboard.bat", newest)
    shifted = crlf(current("start_dashboard.bat").replace(b"title Adopy Campaign Manager", b"title ACL", 1))
    assert len(shifted) != len(current("start_dashboard.bat"))
    broken = _simulate(tmp_path / "shifted", fakes, old, shifted, newest)
    control = _simulate(tmp_path / "control", fakes, old, old, newest)

    assert broken != control
    assert UPDATED not in broken["stdout"], broken


def test_this_branchs_bat_launcher_runs_the_update_itself(fakes, tmp_path):
    new = current("start_dashboard.bat")
    run = _simulate(tmp_path / "run", fakes, new, new + b"REM next\r\n")
    assert run["updated"] == "True", run
    assert UPDATED in run["stdout"] and PORT_BUSY in run["stdout"], run

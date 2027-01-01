"""Запускатель последнего выпуска обновляется до этой ветки на ходу (ACL-3211, F1).

`git merge --ff-only` в обновлении заменяет start_dashboard.bat/.sh, который сейчас
выполняется. cmd.exe перечитывает .bat по имени и продолжает со старого байтового
смещения уже в новом файле: если что-то выше точки продолжения стало короче или
длиннее, он попадает в середину строки, а дальше — в ветку отката, которая
откатывает и помещает в карантин каждый новый выпуск. Поэтому все байты до точек
продолжения стоят там же, где в последнем выпуске, а сами точки продолжаются той
же строкой. Проверка — по тегу выпуска (в CI его отсутствие — ошибка) и симуляцией:
настоящий запускатель выпуска с настоящим git обновляется до этой ветки и
доходит до того же конца, что и контрольный прогон без изменений.

Помощники и симуляция — tests/acl3211_launcher_swap.py; cmd —
test_acl3211_launcher_swap_windows.py. Общее исправление (запуск из копии) — ACL-3262.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.acl3211_launcher_harness import base_env
from tests.acl3211_launcher_swap import is_safe
from tests.acl3211_launcher_swap import (
    HELPER, PORT_BUSY, RUNNER, UPDATED, continuation_points, current, make_update, normalized, pick_pre_helper,
    pre_helper_release_tag, release_tag, released, released_launcher,
)

LAUNCHERS = ("start_dashboard.bat", "start_dashboard.sh")  # linux-ok: read as bytes, never run here


@pytest.fixture(scope="module")
def newest():
    """Последний выпуск — то, что сейчас запущено у машин: точки продолжения сверяются с ним."""
    return release_tag()


@pytest.fixture(scope="module")
def tag():
    """Выпуск до ACL-3211: только для проверок самого 3211 (помощник, прежний fetch)."""
    return pre_helper_release_tag()


@pytest.fixture(scope="module", params=("newest", "pre-helper"))
def swap_base(request):
    """Обновление «на ходу» проверяется и с последнего выпуска, и с выпуска до 3211."""
    return release_tag() if request.param == "newest" else pre_helper_release_tag()


@pytest.mark.parametrize("name", LAUNCHERS)
def test_continuation_points_stay_on_the_released_bytes(newest, name):
    tag = newest
    old, new = released(name, tag), current(name)
    if is_safe(name, old):  # ACL-3262: that release no longer depends on byte offsets
        assert is_safe(name, new), f"{name}: the protection against its own update was removed"
        return
    old_points, new_points = continuation_points(name, old), continuation_points(name, new)

    assert new_points == old_points, (
        f"{name}: bytes before a continuation point moved compared with {tag}; a running "
        f"launcher of that release would read the new file from the wrong offset")
    for where, offset in old_points.items():
        old_line = old[offset:old.index(b"\n", offset) + 1]
        new_line = new[offset:new.index(b"\n", offset) + 1]
        assert new_line == old_line, f"{name}: {where} must go on with the released line {old_line!r}"


def test_the_fetch_call_lines_keep_the_old_fetch_lines_length():
    """Сама замена fetch не двигает байты: строка вызова той же длины, что прежний fetch."""
    fetch = b"git fetch --quiet origin main --tags"
    for name, call in (("start_dashboard.bat", b"call :git_fetch_origin_main_noprompt"),  # linux-ok: bytes only
                       ("start_dashboard.sh", b"sh " + HELPER.encode())):
        assert call in current(name)
        assert len(call) == len(fetch)


# ── bash: настоящий запускатель выпуска обновляется до этой ветки ─────────────

_BASH = shutil.which("bash")

_FAKE_PY = """#!/bin/sh
printf 'PY %s\\n' "$*" >> "$SIM_LOG"
case "$*" in
*acl_git_fetch.py*) exec "$REAL_PY" "$@" ;;
*get_local_config_dir*) printf '%s\\n' "$SIM_CONFIG" ;;
*check-active*) exit 1 ;;
esac
exit 0
"""


def _executable(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    path.chmod(0o755)


def _simulate_sh(tmp_path: Path, old: dict[str, bytes], new: dict[str, bytes]) -> dict[str, str]:
    """Запуск установленного `old` с просьбой обновиться; origin/main несёт файлы `new`."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    env = base_env(tmp_path)
    checkout, before, after = make_update(tmp_path, env, old, new)
    config = tmp_path / "config"
    config.mkdir()
    (config / "update_once").write_text("", encoding="utf-8")
    log = tmp_path / "sim.log"
    _executable(checkout / ".venv" / "bin" / "python", _FAKE_PY)
    _executable(config / "runtimes" / after / "bin" / "python", _FAKE_PY)
    bin_dir = tmp_path / "bin"
    _executable(bin_dir / "curl", "#!/bin/sh\nexit 7\n")
    _executable(bin_dir / "lsof", "#!/bin/sh\nexit 0\n")  # порт «занят»: конец прогона
    env.update({"PATH": str(bin_dir) + os.pathsep + env["PATH"], "SIM_LOG": str(log),
                "SIM_CONFIG": config.as_posix(), "REAL_PY": Path(sys.executable).as_posix(), "TMPDIR": tmp_path.as_posix()})
    result = subprocess.run([_BASH, "start_dashboard.sh"], cwd=checkout, env=env, stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, timeout=120)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=checkout, env=env, capture_output=True,
                          text=True).stdout.strip()
    # Временный requirements — случайное имя в своей папке прогона.
    calls = re.sub(r"--requirements .*$", "--requirements <tmp>", log.read_text(encoding="utf-8"),
                   flags=re.MULTILINE)
    return {"stdout": normalized(result.stdout, before, after),
            "stderr": result.stderr,
            "rc": str(result.returncode),
            "calls": normalized(calls, before, after),
            "updated": str(head == after)}


@pytest.mark.skipif(not _BASH, reason="bash is required to run start_dashboard.sh")
def test_the_released_sh_launcher_updates_to_this_branch_and_goes_on(swap_base, tmp_path):
    installed = released_launcher("start_dashboard.sh", swap_base)
    swap = _simulate_sh(tmp_path / "swap", installed,
                        {name: current(name) for name in ("start_dashboard.sh", HELPER, RUNNER)})
    control = _simulate_sh(tmp_path / "control", installed, dict(installed))

    assert control["updated"] == "True" and UPDATED in control["stdout"], control
    assert PORT_BUSY in control["stdout"], control
    assert swap == control, "after the update the launcher must reach the same end as the control run"


@pytest.mark.skipif(not _BASH, reason="bash is required to run start_dashboard.sh")
def test_this_branchs_sh_launcher_runs_the_update_with_its_helper(tmp_path):
    """Новый запускатель сам обновляется дальше: помощник вызывается и fetch проходит."""
    files = {name: current(name) for name in ("start_dashboard.sh", HELPER, RUNNER)}
    run = _simulate_sh(tmp_path, files, {**files, "README.txt": b"next\n"})
    assert run["updated"] == "True", run
    assert UPDATED in run["stdout"] and PORT_BUSY in run["stdout"], run


def test_the_baseline_is_the_newest_release_without_the_helper(tag):
    """База — самый новый выпуск без помощника, а не просто последний тег."""
    assert HELPER.encode() not in released("start_dashboard.sh", tag)
    tags = subprocess.run(["git", "tag", "--merged", "HEAD", "-l", "acl-release-*", "--sort=-creatordate"],
                          cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True,
                          check=True).stdout.split()
    for newer in tags[:tags.index(tag)]:
        assert HELPER.encode() in released("start_dashboard.sh", newer), newer


def test_a_later_release_with_the_helper_does_not_move_the_baseline():
    """Выбор не зависит от последнего тега: новые выпуски с помощником лишь пропускаются."""
    with_helper = b"if ! sh " + HELPER.encode() + b"; then\n"
    without = b"git fetch --quiet origin main --tags\n"
    launchers = {"r5": with_helper, "r4": with_helper, "r3": without, "r2": without}
    pick = lambda tags: pick_pre_helper(tags, launchers.__getitem__)  # noqa: E731

    assert pick(["r4", "r3", "r2"]) == "r3"
    assert pick(["r5", "r4", "r3", "r2"]) == "r3"
    assert pick(["r3", "r2"]) == "r3"
    assert pick(["r5", "r4"]) is None


def test_the_helper_is_called_only_by_this_branchs_launcher(tag):
    """Запускатель выпуска помощника не знает, так что вызвать его «до появления» нельзя."""
    assert HELPER.encode() not in released("start_dashboard.sh", tag)
    assert HELPER.encode() in current("start_dashboard.sh")

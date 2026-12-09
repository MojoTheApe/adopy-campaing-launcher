"""Install a downloaded release and fall back to the previous version (ACL-1240).

Started by the dashboard as ``ACL.exe --apply-update <Setup.exe>
--expect-version <v> --previous-exe <old ACL.exe>`` right before the server
exits. Runs from the OLD version's directory, so the installer never has to
replace a file that is in use: every version lives in its own
``Programs\\ACL\\versions\\<version>`` folder.

The installer always writes into the CURRENT user's own
``%LOCALAPPDATA%\\Programs\\ACL``. The running copy may be somewhere else (a
taskbar pin to another Windows profile's copy), so the new version is looked
for there, never next to the running exe (ACL-3145).

1. wait until the old server has stopped (health gone, port free);
2. run the installer silently and wait for it;
3. start the new version and wait until ``/health`` answers with its version;
4. if any step fails, start the previous version again, put the shortcuts and
   ``current.json`` back, and record why.

Every outcome is written to ``%LOCALAPPDATA%\\ACL\\updates\\last_update.json``;
the dashboard shows it once after the restart.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from config.paths import classify_running_copy, display_exe_path, own_programs_dir

STOP_TIMEOUT_S = 90
INSTALL_TIMEOUT_S = 15 * 60
START_TIMEOUT_S = 180
VERSION_RE = re.compile(r"[0-9A-Za-z][0-9A-Za-z._-]{0,63}")
NO_OWN_FOLDER = "Windows did not say where your own ACL folder is, so nothing was installed."
_WHERE = {"other_profile": "another Windows profile", "custom_location": "outside your own install folder"}


class InstallationStillRunning(RuntimeError):
    """Do not launch another version while an installer may still be writing."""


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def own_health(local_acl_dir: Path) -> Callable[[], dict | None]:
    """`/health` МОЕГО дешборда, где бы он ни стоял; None — если он не работает.

    Раньше обновление спрашивало порт 9090. На машине с двумя людьми там мог
    отвечать дешборд соседа: обновление ждало бы, пока остановится чужой, и
    откатывалось по таймауту, а после установки могло принять чужой запуск
    за свой (ACL-1309).
    """
    import local_dashboard

    def probe() -> dict | None:
        found = local_dashboard.find_own(local_acl_dir)
        return found[1] if found else None

    return probe


def _no_health() -> dict | None:
    # Среда без настоящего `health` — ошибка сборки теста, а не «дешборд
    # остановлен»: иначе обновление решило бы, что ждать нечего.
    raise RuntimeError("Environment.health must be provided")


@dataclass
class Environment:
    """Everything the helper touches, replaceable in tests."""

    # Своя папка Programs\ACL текущего пользователя; None — Windows не сказала, где она.
    programs_dir: Path | None
    updates_dir: Path
    health: Callable[[], dict | None] = _no_health
    run: Callable[..., int] = lambda cmd, timeout: run_command(cmd, timeout)
    start: Callable[[list[str]], object] = lambda cmd: subprocess.Popen(
        cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
        env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    shortcuts: Callable[[Path], None] = lambda exe: repoint_shortcuts(exe)
    # Кто ещё держит дешборд, когда он не остановился: {"pid": int, "exe": str} или None.
    holder: Callable[[], dict | None] = lambda: None
    log: list[str] = field(default_factory=list)
    # Где лежит запущенная копия (config.paths.classify_running_copy) и её путь без имён профилей.
    running_copy: str = "own"
    running_display: str = ""
    # Версия сборки запущенного exe (тот же exe, что и помощник); "" — неизвестна.
    running_version: str = ""


def own_holder(local_acl_dir: Path) -> Callable[[], dict | None]:
    """pid и имя exe процесса, который слушает порт моего дешборда. Никогда не бросает."""
    import local_dashboard

    def probe() -> dict | None:
        try:
            import psutil
            found = local_dashboard.find_own(local_acl_dir)
            if not found:
                return None
            for conn in psutil.net_connections(kind="inet"):
                if conn.status == psutil.CONN_LISTEN and conn.laddr and conn.laddr.port == found[0] and conn.pid:
                    return {"pid": conn.pid, "exe": psutil.Process(conn.pid).name()}
        except Exception:
            pass
        return None

    return probe


def _wait(env: Environment, condition: Callable[[], bool], timeout: float) -> bool:
    deadline = env.clock() + timeout
    while env.clock() < deadline:
        if condition():
            return True
        env.sleep(1.0)
    return condition()


def _is_acl(env: Environment, version: str | None = None) -> bool:
    h = env.health()
    return bool(h and h.get("app") == "ACL" and h.get("ok") is True
                and (version is None or h.get("version") == version))


def _record(env: Environment, payload: dict) -> dict:
    env.updates_dir.mkdir(parents=True, exist_ok=True)
    path = env.updates_dir / "last_update.json"
    tmp = path.with_name(".last_update.json.tmp")
    tmp.write_text(json.dumps({**payload, "finished_at": _now(), "log": env.log[-20:]}, indent=2) + "\n",
                   encoding="utf-8")
    os.replace(tmp, path)
    (env.updates_dir / "pending.json").unlink(missing_ok=True)
    return payload


def _health_version(env: Environment) -> str | None:
    """Версия, которую называет работающий дешборд, или None."""
    try:
        h = env.health()
    except Exception as exc:
        env.log.append(f"health did not answer before the stop wait: {exc}")
        return None
    version = h.get("version") if isinstance(h, dict) and h.get("app") == "ACL" else None
    return version if isinstance(version, str) and VERSION_RE.fullmatch(version) else None


def _saved_version(saved_current: bytes | None) -> str | None:
    try:
        version = json.loads(saved_current)["version"]
    except Exception:
        return None
    return version if isinstance(version, str) and VERSION_RE.fullmatch(version) else None


def apply_update(env: Environment, setup: Path, expect_version: str, previous_exe: Path) -> dict:
    # Папка копии может называться не версией (…\tools\ACL\ACL.exe): сначала верим
    # /health, затем версии сборки самого exe, и только потом имени папки.
    previous_version = _health_version(env)
    if not previous_version and env.running_version and VERSION_RE.fullmatch(env.running_version):
        previous_version = env.running_version
        env.log.append("previous version from the running build")
    if not previous_version:
        previous_version = previous_exe.parent.name
        env.log.append("previous version from the folder name")
    own = env.programs_dir
    current_json = own / "current.json" if own is not None else None
    saved_current = current_json.read_bytes() if current_json is not None and current_json.is_file() else None
    base = {"from": previous_version, "to": expect_version, "running_copy": env.running_copy}

    def shortcut_target() -> Path:
        """Своя рабочая копия, если она есть; иначе — запущенная, чтобы ярлыки не вели в никуда."""
        if own is not None:
            for version in (previous_version, _saved_version(saved_current)):
                if version and VERSION_RE.fullmatch(version):
                    candidate = own / "versions" / version / "ACL.exe"
                    if candidate.is_file():
                        return candidate
        if env.running_copy != "own":
            env.log.append("shortcuts point at the running copy outside your own folder")
        return previous_exe

    def restart_previous() -> bool:
        try:
            if not _is_acl(env, previous_version) and env.health() is None:
                env.start([str(previous_exe), "--launcher-test"])
            return _wait(env, lambda: _is_acl(env, previous_version), START_TIMEOUT_S)
        except Exception as exc:
            env.log.append(f"previous version could not start: {exc}")
            return False

    def roll_back(reason: str) -> dict:
        env.log.append(f"rolling back: {reason}")
        restored = True
        try:
            if saved_current is not None:
                current_json.write_bytes(saved_current)
            elif current_json is not None:
                current_json.unlink(missing_ok=True)
            env.shortcuts(shortcut_target())
        except Exception as exc:
            env.log.append(f"version pointer or shortcuts not restored: {exc}")
            restored = False
        back = restart_previous()
        return _record(env, {**base, "result": "rolled_back" if back and restored else "rollback_failed",
                             "reason": reason, "previous_running": back})

    env.log.append("waiting for the dashboard to stop")
    waiting_since = env.clock()
    if not _wait(env, lambda: env.health() is None, STOP_TIMEOUT_S):
        waited = round(env.clock() - waiting_since)
        try:
            held = env.holder()
        except Exception:
            held = None
        holder = ({"pid": held.get("pid"), "exe": held.get("exe")} if isinstance(held, dict) else None)
        env.log.append(f"dashboard still running after {waited} s"
                       + (f"; held by pid {holder['pid']} ({holder['exe']})" if holder else ""))
        return _record(env, {**base, "result": "not_started", "waited_seconds": waited, "holder": holder,
                             "reason": "The dashboard did not stop, so nothing was installed."})

    if own is None:
        # Угадывать папку нельзя (ACL-3145 D1). Сервер уже вышел ради обновления:
        # прежнюю копию запускаем снова, ярлыки и current.json не трогаем.
        env.log.append("own ACL folder is unknown")
        return _record(env, {**base, "result": "not_started", "reason": NO_OWN_FOLDER,
                             "previous_running": restart_previous()})

    command = [str(setup), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/NOCANCEL",
               f"/LOG={env.updates_dir / f'setup-{expect_version}.log'}"]
    env.log.append(f"installing {setup.name}")
    try:
        code = env.run(command, timeout=INSTALL_TIMEOUT_S)
    except InstallationStillRunning:
        return _record(env, {**base, "result": "rollback_failed", "previous_running": False,
                             "reason": "The installer could not be stopped. Contact support before starting ACL again."})
    except Exception as exc:
        return roll_back(f"The installer could not run: {exc}")
    if code != 0:
        return roll_back(f"The installer stopped with code {code}.")

    new_exe = own / "versions" / expect_version / "ACL.exe"
    if not new_exe.is_file():
        where = _WHERE.get(env.running_copy)
        if where:
            return roll_back(
                f"The installer finished but {new_exe.name} of {expect_version} is missing in your own folder "
                f"(%LOCALAPPDATA%\\Programs\\ACL\\versions\\{expect_version}\\{new_exe.name}). "
                f"ACM was running from {env.running_display or 'ACL.exe'}, which is {where}.")
        return roll_back(f"The installer finished but {new_exe.name} of {expect_version} is missing.")
    env.log.append(f"starting {expect_version}")
    try:
        env.start([str(new_exe), "--launcher-test"])
    except Exception as exc:
        return roll_back(f"The new version could not start: {exc}")
    if not _wait(env, lambda: _is_acl(env, expect_version), START_TIMEOUT_S):
        stop = [str(new_exe), "--stop-server"]
        try:
            env.run(stop, timeout=30)
        except Exception as exc:
            env.log.append(f"stop of the new version failed: {exc}")
        _wait(env, lambda: env.health() is None, 30)
        return roll_back(f"Version {expect_version} did not start within {START_TIMEOUT_S // 60} minutes.")
    # Все ярлыки, закреплённые на панели задач тоже, открывают теперь новую свою
    # копию. Сбой здесь не откат: новая версия уже работает (ACL-3145 D4).
    extra = {}
    try:
        env.shortcuts(new_exe)
    except Exception as exc:
        env.log.append(f"shortcuts not repointed: {exc}")
        extra = {"shortcuts": "not_repointed"}
    return _record(env, {**base, "result": "updated", **extra})


# Только ярлыки на панели задач, которые ведут в какую-нибудь установку ACL
# (любого профиля): чужой закреплённый ACL.exe не переписываем.
TASKBAR_TARGET_RE = r"(?i)\\AppData\\Local\\Programs\\ACL\\versions\\[^\\]+\\ACL\.exe$"


def shortcut_script(exe: Path, *, menu: Path | None = None, desktop: Path | None = None,
                    taskbar: Path | None = None) -> str:
    """PowerShell that points ACL's desktop, Start Menu and pinned taskbar shortcuts at ``exe``.

    ``menu`` / ``desktop`` / ``taskbar`` replace the Windows known folders; only tests pass them.
    """
    # Windows known folders include redirected / OneDrive desktops. All ACL
    # launch shortcuts must return to the old executable, not only "Open".
    def quote(value):
        return "'" + str(value).replace("'", "''") + "'"
    menu_and_desktop = (
        (f"$menu = {quote(menu)}; " if menu is not None else
         "$menu = Join-Path ([Environment]::GetFolderPath('Programs')) 'Adopy Campaign Launcher'; ")
        + (f"$desktop = {quote(desktop)}; " if desktop is not None else
           "$desktop = Join-Path ([Environment]::GetFolderPath('DesktopDirectory')) 'Adopy Campaign Launcher.lnk'; ")
        + "$links = @($desktop); if (Test-Path -LiteralPath $menu) { "
        "$links += @(Get-ChildItem -LiteralPath $menu -Filter '*.lnk' | ForEach-Object { $_.FullName }) }; "
        "foreach ($link in $links) { try { if (Test-Path -LiteralPath $link) { "
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($link); "
        "if ([IO.Path]::GetFileName($s.TargetPath) -eq 'ACL.exe') { "
        f"$s.TargetPath = {quote(exe)}; $s.Save() " + "} } } catch { $global:aclFailed++ } }")
    # ACL-3145: закреплённый ярлык установщик не пересоздаёт, поэтому без этого он
    # вечно открывал бы старую (или чужую) копию. Explorer может показывать
    # старую цель до перезапуска или нового входа в Windows.
    pins = (
        (f"; $bar = {quote(taskbar)}; " if taskbar is not None else
         "; $bar = Join-Path ([Environment]::GetFolderPath('ApplicationData')) "
         "'Microsoft\\Internet Explorer\\Quick Launch\\User Pinned\\TaskBar'; ")
        + "if (Test-Path -LiteralPath $bar) { "
        "foreach ($link in @(Get-ChildItem -LiteralPath $bar -Filter '*.lnk' | ForEach-Object { $_.FullName })) { "
        "try { $s = (New-Object -ComObject WScript.Shell).CreateShortcut($link); "
        f"if ($s.TargetPath -match {quote(TASKBAR_TARGET_RE)}) {{ "
        f"$s.TargetPath = {quote(exe)}; $s.WorkingDirectory = {quote(exe.parent)}; $s.Save() "
        "} } catch { $global:aclFailed++ } } }")
    # Ошибка одного ярлыка (только для чтения, занят OneDrive) ловит его try/catch:
    # остальные ярлыки всё равно переписываются, а код выхода 1 даёт запись
    # «shortcuts not repointed». trap — только для строк вне циклов (Get-ChildItem):
    # в PowerShell 5.1 его continue продолжает ПОСЛЕ всего цикла.
    guard = "$ErrorActionPreference = 'Stop'; $global:aclFailed = 0; trap { $global:aclFailed++; continue }; "
    return guard + menu_and_desktop + pins + "; if ($global:aclFailed) { exit 1 }"


def repoint_shortcuts(exe: Path) -> None:
    """Point the desktop, Start Menu and pinned taskbar ACL shortcuts at ``exe`` (Windows only)."""
    if sys.platform != "win32":
        return
    code = run_command(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", shortcut_script(exe)], 60)
    if code:
        raise OSError("Windows could not restore the ACL shortcuts")


def run_command(command: list[str], timeout: float) -> int:
    """Run outside the frozen bundle; stop the installer tree on timeout."""
    import psutil
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.kernel32.SetDllDirectoryW(None)
    try:
        process = psutil.Popen(command, env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"},
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            return process.wait(timeout=timeout)
        except psutil.TimeoutExpired:
            try:
                children = process.children(recursive=True)
                for child in reversed(children):
                    try:
                        child.kill()
                    except psutil.NoSuchProcess:
                        pass
                process.kill()
                process.wait(timeout=15)
                _, alive = psutil.wait_procs(children, timeout=15)
                if alive:
                    raise InstallationStillRunning()
            except Exception as exc:
                raise InstallationStillRunning() from exc
            raise TimeoutError("The installer exceeded its time limit and was stopped")
    finally:
        if sys.platform == "win32" and getattr(sys, "_MEIPASS", None):
            ctypes.windll.kernel32.SetDllDirectoryW(str(sys._MEIPASS))


def main(args: list[str], local_acl_dir: Path) -> int:
    try:
        setup = Path(args[args.index("--apply-update") + 1])
        expect = args[args.index("--expect-version") + 1]
        previous = Path(args[args.index("--previous-exe") + 1])
    except (ValueError, IndexError):
        return 2
    if (not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z._-]{0,63}", expect)
            or previous.resolve() != Path(sys.executable).resolve()
            or setup.resolve().parent != (local_acl_dir / "updates").resolve()
            or not setup.is_file()):
        return 2
    # Не папка запущенного exe: он мог прийти из чужого профиля (ACL-3145).
    programs = own_programs_dir()
    copy = classify_running_copy(previous, programs)
    try:
        from src.packaged_runtime import build_identity
        running_version = build_identity().get("tag", "")
    except Exception:
        running_version = ""
    env = Environment(programs_dir=programs, updates_dir=local_acl_dir / "updates",
                      health=own_health(local_acl_dir), holder=own_holder(local_acl_dir),
                      running_copy=copy.kind, running_display=display_exe_path(copy),
                      running_version=running_version)
    # Браузер не открываем: открытая страница сама ждёт /health и перезагружается.
    result = apply_update(env, setup, expect, previous)
    return 0 if result["result"] == "updated" else 1

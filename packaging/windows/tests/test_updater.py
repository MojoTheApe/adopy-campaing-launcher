"""The update helper: install, start the new version, or fall back (ACL-1240)."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

PACKAGING_DIR = Path(__file__).resolve().parents[1]
if str(PACKAGING_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGING_DIR))

import build_manifest  # noqa: E402
import updater  # noqa: E402


class Machine:
    """A fake Windows machine: which ACL answers on /health, what Setup does.

    ``own_root`` is the current user's AppData/Local (the installer always writes
    there); ``running_exe`` is the ACL.exe that started the update, by default
    the own previous version (ACL-3145).
    """

    def __init__(self, root: Path, *, setup_code=0, new_starts=True, old_stops=True,
                 own_root: Path | None = None, running_exe: Path | None = None, running_copy="own",
                 running_display=""):
        self.programs = (own_root or root) / "Programs" / "ACL"
        self.old_exe = running_exe or self.programs / "versions" / "2026-09-03e" / "ACL.exe"
        self.old_exe.parent.mkdir(parents=True, exist_ok=True)
        self.old_exe.write_text("old")
        self.programs.mkdir(parents=True, exist_ok=True)
        (self.programs / "current.json").write_text('{"version": "2026-09-03e"}')
        self.running = "2026-09-03e"
        self.setup_code, self.new_starts, self.old_stops = setup_code, new_starts, old_stops
        self.running_copy, self.running_display = running_copy, running_display
        self.commands: list[list[str]] = []
        self.shortcuts: list[Path] = []
        self.t = 0.0

    @property
    def new_exe(self) -> Path:
        return self.programs / "versions" / "2026-09-20" / "ACL.exe"

    def health(self):
        if self.running == "2026-09-03e" and self.old_stops and self.t > 3:
            self.running = None  # старый сервер вышел сам
        return {"app": "ACL", "ok": True, "version": self.running} if self.running else None

    def run(self, cmd, timeout):
        self.commands.append(cmd)
        if cmd[1] == "/VERYSILENT":
            if self.setup_code == 0:
                self.new_exe.parent.mkdir(parents=True, exist_ok=True)
                self.new_exe.write_text("new")
                (self.programs / "current.json").write_text('{"version": "2026-09-20"}')
            return self.setup_code
        if cmd[1] == "--stop-server":
            self.running = None
        return 0

    def start(self, cmd):
        self.commands.append(cmd)
        if "2026-09-20" in cmd[0]:
            self.running = "2026-09-20" if self.new_starts else None
        else:
            self.old_stops = False
            self.running = "2026-09-03e"

    def env(self, updates: Path) -> updater.Environment:
        def sleep(s):
            self.t += s
        return updater.Environment(programs_dir=self.programs, updates_dir=updates, health=self.health,
                                   run=self.run, start=self.start, sleep=sleep, clock=lambda: self.t,
                                   shortcuts=self.shortcuts.append, running_copy=self.running_copy,
                                   running_display=self.running_display)


def _tree(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


class UpdaterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.updates = self.root / "ACL" / "updates"
        self.updates.mkdir(parents=True)
        (self.updates / "pending.json").write_text("{}")
        self.setup = self.updates / "Setup.exe"

    def tearDown(self):
        self.tmp.cleanup()

    def apply(self, machine: Machine) -> dict:
        return updater.apply_update(machine.env(self.updates), self.setup, "2026-09-20", machine.old_exe)

    def last(self) -> dict:
        return json.loads((self.updates / "last_update.json").read_text(encoding="utf-8"))

    def test_a_working_release_is_installed_silently_and_started(self):
        m = Machine(self.root)
        self.assertEqual(self.apply(m)["result"], "updated")
        setup = next(c for c in m.commands if c[0] == str(self.setup))
        self.assertIn("/VERYSILENT", setup)
        self.assertTrue(any("/LOG=" in a for a in setup))
        self.assertEqual(m.running, "2026-09-20")
        self.assertEqual(self.last()["result"], "updated")
        self.assertFalse((self.updates / "pending.json").exists())
        # ACL-3145 D4: after every successful update all shortcuts open the new own copy.
        self.assertEqual(m.shortcuts, [m.new_exe])
        self.assertEqual(self.last()["running_copy"], "own")
        self.assertNotIn("shortcuts", self.last())

    def test_a_dashboard_that_never_stops_records_wait_and_holder(self):
        m = Machine(self.root, old_stops=False)
        env = m.env(self.updates)
        env.holder = lambda: {"pid": 4321, "exe": "ACL.exe", "token": "must-not-be-copied"}
        result = updater.apply_update(env, self.setup, "2026-09-20", m.old_exe)
        self.assertEqual(result["result"], "not_started")
        last = self.last()
        self.assertEqual(last["result"], "not_started")
        self.assertEqual(last["waited_seconds"], updater.STOP_TIMEOUT_S)
        self.assertEqual(last["holder"], {"pid": 4321, "exe": "ACL.exe"})
        self.assertNotIn("must-not-be-copied", json.dumps(last))
        self.assertEqual(m.commands, [])

    def test_unknown_holder_is_recorded_as_none(self):
        m = Machine(self.root, old_stops=False)
        env = m.env(self.updates)
        env.holder = lambda: (_ for _ in ()).throw(RuntimeError("psutil failed"))
        updater.apply_update(env, self.setup, "2026-09-20", m.old_exe)
        self.assertIsNone(self.last()["holder"])
        self.assertIn("waited_seconds", self.last())

    def test_a_failed_installer_brings_the_previous_version_back(self):
        m = Machine(self.root, setup_code=5)
        result = self.apply(m)
        self.assertEqual(result["result"], "rolled_back")
        self.assertIn("code 5", result["reason"])
        self.assertEqual(m.running, "2026-09-03e")
        self.assertEqual(m.shortcuts, [m.old_exe])
        self.assertTrue(self.last()["previous_running"])

    def test_a_new_version_that_never_answers_is_stopped_and_rolled_back(self):
        m = Machine(self.root, new_starts=False)
        result = self.apply(m)
        self.assertEqual(result["result"], "rolled_back")
        self.assertIn("did not start", result["reason"])
        self.assertIn([str(self.root / "Programs/ACL/versions/2026-09-20/ACL.exe"), "--stop-server"], m.commands)
        self.assertEqual(json.loads((m.programs / "current.json").read_text())["version"], "2026-09-03e")
        self.assertEqual(m.running, "2026-09-03e")

    def test_nothing_is_installed_while_the_old_dashboard_keeps_running(self):
        m = Machine(self.root, old_stops=False)
        self.assertEqual(self.apply(m)["result"], "not_started")
        self.assertFalse(any(c[0] == str(self.setup) for c in m.commands))
        self.assertEqual(m.running, "2026-09-03e")

    def test_bad_arguments_do_nothing(self):
        self.assertEqual(updater.main(["--apply-update"], self.root), 2)

    def test_starting_new_executable_can_fail_without_losing_old_version(self):
        m = Machine(self.root)
        env = m.env(self.updates)
        def start(cmd):
            if "2026-09-20" in cmd[0]:
                raise OSError("executable is blocked")
            return m.start(cmd)
        env.start = start
        result = updater.apply_update(env, self.setup, "2026-09-20", m.old_exe)
        self.assertEqual(result["result"], "rolled_back")
        self.assertEqual(m.running, "2026-09-03e")

    def test_failed_rollback_is_not_reported_as_restored(self):
        m = Machine(self.root, setup_code=5)
        env = m.env(self.updates)
        env.start = lambda cmd: None
        result = updater.apply_update(env, self.setup, "2026-09-20", m.old_exe)
        self.assertEqual(result["result"], "rollback_failed")
        self.assertFalse(result["previous_running"])

    def test_uncertain_installer_shutdown_does_not_launch_another_version(self):
        m = Machine(self.root)
        env = m.env(self.updates)
        def run(*args, **kwargs):
            raise updater.InstallationStillRunning()
        env.run = run
        result = updater.apply_update(env, self.setup, "2026-09-20", m.old_exe)
        self.assertEqual(result["result"], "rollback_failed")
        self.assertEqual(m.commands, [])

    def test_failed_shortcut_restore_is_not_a_successful_rollback(self):
        m = Machine(self.root, setup_code=5)
        env = m.env(self.updates)
        def fail(exe): raise OSError("shortcut is locked")
        env.shortcuts = fail
        result = updater.apply_update(env, self.setup, "2026-09-20", m.old_exe)
        self.assertEqual(result["result"], "rollback_failed")
        self.assertTrue(result["previous_running"])


class OwnProgramsTests(unittest.TestCase):
    """ACL-3145: the running ACL.exe belongs to another Windows profile (a taskbar pin)."""

    MASKED = r"…\Users\<other profile>\AppData\Local\Programs\ACL\versions\2026-09-03e\ACL.exe"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.own_local = self.root / "Users" / "anna" / "AppData" / "Local"
        self.other_local = self.root / "Users" / "olduser" / "AppData" / "Local"
        self.updates = self.own_local / "ACL" / "updates"
        self.updates.mkdir(parents=True)
        (self.updates / "pending.json").write_text("{}")
        self.setup = self.updates / "Setup.exe"
        self.setup.write_text("setup")

    def tearDown(self):
        self.tmp.cleanup()

    def foreign(self, **kw) -> Machine:
        foreign_exe = self.other_local / "Programs" / "ACL" / "versions" / "2026-09-03e" / "ACL.exe"
        return Machine(self.root, own_root=self.own_local, running_exe=foreign_exe,
                       running_copy="other_profile", running_display=self.MASKED, **kw)

    def apply(self, machine: Machine, env: updater.Environment | None = None) -> dict:
        return updater.apply_update(env or machine.env(self.updates), self.setup, "2026-09-20", machine.old_exe)

    def last(self) -> dict:
        return json.loads((self.updates / "last_update.json").read_text(encoding="utf-8"))

    def assert_no_private_paths(self, record: dict):
        text = json.dumps(record, ensure_ascii=False).replace("\\\\", "\\")
        for private in ("olduser", "anna", str(self.root), self.root.as_posix()):
            self.assertNotIn(private, text)

    def test_foreign_running_copy_updates_into_own_folder(self):
        m = self.foreign()
        before = _tree(self.other_local)
        self.assertEqual(self.apply(m)["result"], "updated")
        self.assertEqual(m.running, "2026-09-20")
        self.assertIn([str(m.new_exe), "--launcher-test"], m.commands)
        self.assertEqual(m.shortcuts, [m.new_exe])
        self.assertEqual(self.last()["running_copy"], "other_profile")
        self.assertEqual(_tree(self.other_local), before, "the other profile's copy is never changed")
        self.assert_no_private_paths(self.last())

    def test_missing_new_exe_names_both_places_without_profile_names(self):
        m = self.foreign()
        before = _tree(self.other_local)
        env = m.env(self.updates)
        env.run = lambda cmd, timeout: (m.commands.append(cmd), 0)[1]  # «успешный» установщик ничего не положил
        result = self.apply(m, env)
        self.assertEqual(result["result"], "rolled_back")
        self.assertIn(r"%LOCALAPPDATA%\Programs\ACL\versions\2026-09-20\ACL.exe", result["reason"])
        self.assertIn("another Windows profile", result["reason"])
        self.assertIn(self.MASKED, result["reason"])
        self.assertEqual(self.last()["running_copy"], "other_profile")
        self.assert_no_private_paths(self.last())
        self.assertEqual(_tree(self.other_local), before)

    def test_missing_new_exe_of_a_custom_copy_says_outside_own_folder(self):
        exe = self.root / "D" / "tools" / "ACL" / "ACL.exe"
        m = Machine(self.root, own_root=self.own_local, running_exe=exe, running_copy="custom_location",
                    running_display=r"…\ACL.exe")
        env = m.env(self.updates)
        env.run = lambda cmd, timeout: (m.commands.append(cmd), 0)[1]
        result = self.apply(m, env)
        self.assertIn("outside your own install folder", result["reason"])
        self.assertIn(r"ACM was running from …\ACL.exe,", result["reason"])
        self.assertEqual(self.last()["running_copy"], "custom_location")

    def test_missing_display_falls_back_to_the_file_name(self):
        m = self.foreign()
        m.running_display = ""
        env = m.env(self.updates)
        env.run = lambda cmd, timeout: (m.commands.append(cmd), 0)[1]
        self.assertIn("ACM was running from ACL.exe, which is another Windows profile", self.apply(m, env)["reason"])

    def test_rollback_without_own_previous_copy_keeps_a_working_launcher(self):
        m = self.foreign(new_starts=False)
        before = _tree(self.other_local)
        result = self.apply(m)
        self.assertEqual(result["result"], "rolled_back")
        self.assertTrue(result["previous_running"])
        self.assertEqual(m.shortcuts, [m.old_exe])
        self.assertEqual(json.loads((m.programs / "current.json").read_text())["version"], "2026-09-03e")
        self.assertEqual(_tree(self.other_local), before, "a rollback never changes the other profile's copy")
        self.assertIn("shortcuts point at the running copy outside your own folder", self.last()["log"])
        self.assert_no_private_paths(self.last())

    def test_rollback_prefers_own_previous_copy_for_shortcuts(self):
        m = self.foreign(setup_code=5)
        own_previous = m.programs / "versions" / "2026-09-03e" / "ACL.exe"
        own_previous.parent.mkdir(parents=True)
        own_previous.write_text("own old")
        result = self.apply(m)
        self.assertEqual(result["result"], "rolled_back")
        self.assertEqual(m.shortcuts, [own_previous])
        # Перезапускаем ту копию, что работала минуту назад.
        self.assertIn([str(m.old_exe), "--launcher-test"], m.commands)

    def test_rollback_uses_saved_current_json_version_when_previous_is_absent(self):
        m = self.foreign(setup_code=5)
        (m.programs / "current.json").write_text('{"version": "2026-09-10"}')
        own_saved = m.programs / "versions" / "2026-09-10" / "ACL.exe"
        own_saved.parent.mkdir(parents=True)
        own_saved.write_text("own 09-10")
        self.assertEqual(self.apply(m)["result"], "rolled_back")
        self.assertEqual(m.shortcuts, [own_saved])
        self.assertEqual(json.loads((m.programs / "current.json").read_text())["version"], "2026-09-10")

    def test_a_bad_saved_current_json_falls_back_to_the_running_copy(self):
        for content in ('{"version": "..\\\\..\\\\x"}', "not json", '{"version": 5}', "{}", "[]"):
            with self.subTest(content=content):
                m = self.foreign(setup_code=5)
                (m.programs / "current.json").write_text(content)
                self.updates.joinpath("last_update.json").unlink(missing_ok=True)
                self.assertEqual(self.apply(m)["result"], "rolled_back")
                self.assertEqual(m.shortcuts, [m.old_exe])
                self.assertEqual((m.programs / "current.json").read_text(), content, "restored byte for byte")

    def test_rollback_without_own_current_json_leaves_none(self):
        m = self.foreign(new_starts=False)
        (m.programs / "current.json").unlink()
        self.assertEqual(self.apply(m)["result"], "rolled_back")
        self.assertFalse((m.programs / "current.json").exists(), "the installer's pointer is removed again")
        self.assertEqual(m.shortcuts, [m.old_exe])

    def test_a_first_health_that_raises_falls_back_to_the_folder_name(self):
        m = self.foreign(setup_code=5)
        env = m.env(self.updates)
        calls = []

        def health():
            calls.append(1)
            if len(calls) == 1:
                raise ConnectionError("probe failed")
            return m.health()

        env.health = health
        result = self.apply(m, env)
        self.assertEqual(result["result"], "rolled_back")
        self.assertEqual(result["from"], "2026-09-03e")
        self.assertIn("health did not answer before the stop wait: probe failed", self.last()["log"])
        self.assertIn("previous version from the folder name", self.last()["log"])

    def test_every_outcome_records_the_running_copy(self):
        m = self.foreign(old_stops=False)
        self.assertEqual(self.apply(m)["result"], "not_started")
        self.assertEqual(self.last()["running_copy"], "other_profile")
        m = self.foreign(setup_code=5)
        env = m.env(self.updates)
        env.start = lambda cmd: None  # прежняя копия не поднимается
        self.assertEqual(self.apply(m, env)["result"], "rollback_failed")
        self.assertEqual(self.last()["running_copy"], "other_profile")

    def test_an_own_copy_keeps_the_short_missing_reason(self):
        m = Machine(self.root, own_root=self.own_local)
        env = m.env(self.updates)
        env.run = lambda cmd, timeout: (m.commands.append(cmd), 0)[1]
        result = self.apply(m, env)
        self.assertEqual(result["reason"], "The installer finished but ACL.exe of 2026-09-20 is missing.")
        self.assertEqual(self.last()["running_copy"], "own")

    def test_custom_location_rollback_uses_health_version(self):
        exe = self.root / "D" / "tools" / "ACL" / "ACL.exe"
        m = Machine(self.root, own_root=self.own_local, running_exe=exe, setup_code=5,
                    running_copy="custom_location", running_display=r"…\ACL.exe")
        result = self.apply(m)
        self.assertEqual(result["result"], "rolled_back")
        self.assertEqual(result["from"], "2026-09-03e")
        self.assertTrue(result["previous_running"])

    def test_custom_location_without_health_uses_the_build_version(self):
        # /health уже пропал, пока помощник стартовал: версия — из сборки самого exe.
        exe = self.root / "D" / "tools" / "ACL" / "ACL.exe"
        m = Machine(self.root, own_root=self.own_local, running_exe=exe, setup_code=5,
                    running_copy="custom_location", running_display=r"…\ACL.exe")
        m.running = None
        env = m.env(self.updates)
        env.running_version = "2026-09-03e"
        result = self.apply(m, env)
        self.assertEqual(result["result"], "rolled_back")
        self.assertEqual(result["from"], "2026-09-03e")
        self.assertTrue(result["previous_running"])
        self.assertIn("previous version from the running build", self.last()["log"])

    def test_untrusted_health_versions_are_ignored(self):
        for answer in ({"app": "Other", "ok": True, "version": "2026-09-10"},
                       {"app": "ACL", "ok": True, "version": "..\\..\\x"},
                       {"app": "ACL", "ok": True, "version": 7}):
            with self.subTest(answer=answer):
                m = self.foreign(setup_code=5)
                env = m.env(self.updates)
                first = [answer]
                env.health = lambda: first.pop() if first else m.health()
                self.updates.joinpath("last_update.json").unlink(missing_ok=True)
                result = self.apply(m, env)
                self.assertEqual(result["from"], "2026-09-03e")
                self.assertIn("previous version from the folder name", self.last()["log"])

    def test_rollback_tries_the_previous_version_before_the_saved_current_json(self):
        m = self.foreign(setup_code=5)
        (m.programs / "current.json").write_text('{"version": "2026-09-10"}')
        for version in ("2026-09-03e", "2026-09-10"):
            exe = m.programs / "versions" / version / "ACL.exe"
            exe.parent.mkdir(parents=True)
            exe.write_text(version)
        self.assertEqual(self.apply(m)["result"], "rolled_back")
        self.assertEqual(m.shortcuts, [m.programs / "versions" / "2026-09-03e" / "ACL.exe"])

    def test_unknown_own_folder_installs_nothing(self):
        m = self.foreign()
        env = m.env(self.updates)
        env.programs_dir = None
        result = self.apply(m, env)
        self.assertEqual(result["result"], "not_started")
        self.assertEqual(result["reason"], "Windows did not say where your own ACL folder is, so nothing was installed.")
        self.assertFalse(any(c[0] == str(self.setup) for c in m.commands))
        self.assertEqual(json.loads((m.programs / "current.json").read_text())["version"], "2026-09-03e")
        self.assertEqual(m.shortcuts, [])
        # Сервер уже вышел ради обновления: прежняя копия снова запущена.
        self.assertEqual(m.running, "2026-09-03e")
        self.assertTrue(result["previous_running"])

    def _main(self, own_programs):
        from unittest import mock
        exe = self.other_local / "Programs" / "ACL" / "versions" / "2026-09-03e" / "ACL.exe"
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_text("old")
        seen = []
        args = ["--apply-update", str(self.setup), "--expect-version", "2026-09-20", "--previous-exe", str(exe)]
        with mock.patch.object(updater, "own_programs_dir", lambda: own_programs), \
                mock.patch.object(updater.sys, "executable", str(exe)), \
                mock.patch.object(updater, "apply_update",
                                  lambda env, setup, expect, previous: seen.append(env) or {"result": "updated"}):
            code = updater.main(args, self.own_local / "ACL")
        self.assertEqual(code, 0)
        return seen[0]

    def test_main_uses_own_programs_not_running_exe_folder(self):
        own = self.own_local / "Programs" / "ACL"
        env = self._main(own)
        self.assertEqual(env.programs_dir, own)
        self.assertEqual(env.running_copy, "other_profile")
        self.assertEqual(env.running_display, self.MASKED)
        self.assertEqual(env.running_version, "")  # не замороженная сборка

    def test_main_passes_the_build_version(self):
        from unittest import mock
        with mock.patch("src.packaged_runtime.build_identity", lambda: {"tag": "2026-09-03e"}):
            env = self._main(self.own_local / "Programs" / "ACL")
        self.assertEqual(env.running_version, "2026-09-03e")

    def test_main_without_own_folder_passes_none(self):
        env = self._main(None)
        self.assertIsNone(env.programs_dir)

    def test_shortcut_failure_after_success_is_not_a_rollback(self):
        m = self.foreign()
        env = m.env(self.updates)
        def fail(exe): raise OSError("shortcut is locked")
        env.shortcuts = fail
        self.assertEqual(self.apply(m, env)["result"], "updated")
        self.assertEqual(self.last()["shortcuts"], "not_repointed")
        self.assertIn("shortcuts not repointed: shortcut is locked", self.last()["log"])
        self.assertEqual(m.running, "2026-09-20")

    def test_any_shortcut_error_after_success_is_not_a_rollback(self):
        m = self.foreign()
        env = m.env(self.updates)
        def fail(exe): raise RuntimeError("COM is broken")
        env.shortcuts = fail
        self.assertEqual(self.apply(m, env)["result"], "updated")
        self.assertEqual(self.last()["shortcuts"], "not_repointed")


class ShortcutScriptTests(unittest.TestCase):
    def test_taskbar_rule_matches_only_acl_versions_of_any_profile(self):
        import re
        rule = re.compile(updater.TASKBAR_TARGET_RE)  # тот же синтаксис в .NET для этого выражения
        for target in (r"C:\Users\a\AppData\Local\Programs\ACL\versions\2026-09-20\ACL.exe",
                       r"C:\USERS\B\APPDATA\LOCAL\PROGRAMS\ACL\VERSIONS\x\acl.EXE"):
            self.assertTrue(rule.search(target), target)
        for target in (r"D:\tools\ACL\ACL.exe",
                       r"C:\Users\a\AppData\Local\Programs\ACL\ACL.exe",
                       r"C:\Users\a\AppData\Local\Programs\ACL\versions\v\sub\ACL.exe",
                       r"C:\Users\a\AppData\Local\Programs\ACL\versions\v\ACL.exe.bak",
                       r"C:\Users\a\AppData\Local\Programs\Other\versions\v\ACL.exe"):
            self.assertFalse(rule.search(target), target)

    # Те же папки и то же правило, что до ACL-3145; тело цикла — в try/catch на каждый ярлык.
    TODAY_MENU_AND_DESKTOP = (
        "$menu = Join-Path ([Environment]::GetFolderPath('Programs')) 'Adopy Campaign Launcher'; "
        "$desktop = Join-Path ([Environment]::GetFolderPath('DesktopDirectory')) 'Adopy Campaign Launcher.lnk'; "
        "$links = @($desktop); if (Test-Path -LiteralPath $menu) { "
        "$links += @(Get-ChildItem -LiteralPath $menu -Filter '*.lnk' | ForEach-Object { $_.FullName }) }; "
        "foreach ($link in $links) { try { if (Test-Path -LiteralPath $link) { "
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($link); "
        "if ([IO.Path]::GetFileName($s.TargetPath) -eq 'ACL.exe') { "
        "$s.TargetPath = 'C:\\x\\versions\\v\\ACL.exe'; $s.Save() } } } catch { $global:aclFailed++ } }")

    def test_shortcut_script_covers_taskbar_pins_only_for_acl_versions(self):
        script = updater.shortcut_script(Path(r"C:\x\versions\v\ACL.exe"))
        self.assertIn(self.TODAY_MENU_AND_DESKTOP, script)
        self.assertIn("Join-Path ([Environment]::GetFolderPath('ApplicationData')) "
                      "'Microsoft\\Internet Explorer\\Quick Launch\\User Pinned\\TaskBar'", script)
        self.assertIn("$s.TargetPath -match '(?i)\\\\AppData\\\\Local\\\\Programs\\\\ACL\\\\versions\\\\[^\\\\]+"
                      "\\\\ACL\\.exe$'", script)
        taskbar = script[script.index("User Pinned"):]
        self.assertIn("$s.TargetPath = 'C:\\x\\versions\\v\\ACL.exe'; "
                      "$s.WorkingDirectory = 'C:\\x\\versions\\v'; $s.Save()", taskbar)

    def test_a_failed_link_does_not_stop_the_others_but_fails_the_script(self):
        script = updater.shortcut_script(Path(r"C:\x\versions\v\ACL.exe"))
        self.assertTrue(script.startswith(
            "$ErrorActionPreference = 'Stop'; $global:aclFailed = 0; trap { $global:aclFailed++; continue }; "))
        self.assertTrue(script.endswith("; if ($global:aclFailed) { exit 1 }"))

    @unittest.skipUnless(sys.platform == "win32", "WScript.Shell shortcuts exist only on Windows")
    def test_a_read_only_link_does_not_stop_the_links_after_it(self):
        # Только временные папки: настоящие рабочий стол, Пуск и панель задач не трогаются.
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = root / "Users" / "u" / "AppData" / "Local" / "Programs" / "ACL" / "versions" / "old" / "ACL.exe"
            new = root / "own" / "versions" / "new" / "ACL.exe"
            for exe in (old, new):
                exe.parent.mkdir(parents=True)
                exe.write_text("exe")
            menu, bar, desktop = root / "menu", root / "bar", root / "desk.lnk"
            menu.mkdir()
            bar.mkdir()
            links = [desktop, menu / "A.lnk", menu / "B.lnk", bar / "A.lnk", bar / "B.lnk"]
            read_only = [desktop, menu / "A.lnk", bar / "A.lnk"]

            def ps(script: str) -> subprocess.CompletedProcess:
                return subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                                      capture_output=True, text=True, timeout=120)

            def q(path):
                return "'" + str(path).replace("'", "''") + "'"

            make = "; ".join(
                f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut({q(link)}); "
                f"$s.TargetPath = {q(old)}; $s.Save()" for link in links)
            make += "; " + "; ".join(f"(Get-Item -LiteralPath {q(link)}).IsReadOnly = $true" for link in read_only)
            self.assertEqual(ps(make).returncode, 0)
            try:
                run = ps(updater.shortcut_script(new, menu=menu, desktop=desktop, taskbar=bar))
                targets = ps("; ".join(
                    f"(New-Object -ComObject WScript.Shell).CreateShortcut({q(link)}).TargetPath" for link in links))
            finally:
                ps("; ".join(f"(Get-Item -LiteralPath {q(link)}).IsReadOnly = $false" for link in read_only))
            import os
            same = os.path.realpath  # WScript отдаёт длинные имена, tempfile — иногда 8.3
            got = dict(zip(links, (same(t) for t in targets.stdout.strip().splitlines())))
            self.assertEqual(run.returncode, 1, "a link that could not be saved fails the script")
            self.assertEqual(got[menu / "B.lnk"], same(new), "the Start Menu link after the locked one")
            self.assertEqual(got[bar / "B.lnk"], same(new), "the taskbar pin after the locked one")
            for link in read_only:
                self.assertEqual(got[link], same(old))

    @unittest.skipUnless(sys.platform == "win32", "PowerShell parser is on Windows")
    def test_the_script_parses_as_powershell(self):
        # Только разбор, без выполнения: настоящие ярлыки не трогаются.
        import base64
        import subprocess
        script = updater.shortcut_script(Path(r"C:\it's\versions\v\ACL.exe"))
        encoded = base64.b64encode(script.encode("utf-8")).decode("ascii")
        check = ("$t = $null; $e = $null; [void][System.Management.Automation.Language.Parser]::ParseInput("
                 f"[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{encoded}')), [ref]$t, [ref]$e); "
                 "$e.Count")
        out = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", check],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual((out.returncode, out.stdout.strip()), (0, "0"), out.stderr)

    def test_quotes_in_the_path_are_escaped(self):
        script = updater.shortcut_script(Path(r"C:\it's\versions\v\ACL.exe"))
        self.assertIn("'C:\\it''s\\versions\\v\\ACL.exe'", script)
        self.assertNotIn("'C:\\it's", script)

    def test_repoint_runs_the_script_and_reports_failure(self):
        from unittest import mock
        calls = []
        with mock.patch.object(updater.sys, "platform", "win32"), \
                mock.patch.object(updater, "run_command", lambda cmd, timeout: calls.append(cmd) or 1):
            with self.assertRaises(OSError):
                updater.repoint_shortcuts(Path(r"C:\x\versions\v\ACL.exe"))
        self.assertEqual(calls[0][-1], updater.shortcut_script(Path(r"C:\x\versions\v\ACL.exe")))


class UpdateChannelTests(unittest.TestCase):
    def test_channel_is_all_or_nothing(self):
        self.assertEqual(build_manifest.build_update_channel({}), {"schema": 1, "repo": "", "token": ""})
        self.assertEqual(build_manifest.build_update_channel({"ACL_RELEASES_REPO": "adopy/acl-releases",
                                                               "ACL_UPDATE_TOKEN": "t"})["repo"], "adopy/acl-releases")
        with self.assertRaises(ValueError):
            build_manifest.build_update_channel({"ACL_RELEASES_REPO": "adopy/acl-releases"})

    def test_signature_enforcement_is_opt_in_per_build(self):
        self.assertNotIn("signatures", build_manifest.build_update_channel({}))
        for value in ("true", "1", "enforce"):
            self.assertEqual(build_manifest.build_update_channel(
                {"ACL_ENFORCE_RELEASE_SIGNATURES": value})["signatures"], "enforce")
        self.assertNotIn("signatures", build_manifest.build_update_channel({"ACL_ENFORCE_RELEASE_SIGNATURES": "no"}))


if __name__ == "__main__":
    unittest.main()

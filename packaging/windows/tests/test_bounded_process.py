"""ACL-3090: the bounded process helper of the installer test fails fast on a hang.

These tests run the real helper (installer_test_common.ps1) through a small harness on
Windows. They never install anything and never touch %LOCALAPPDATA%\\Programs\\ACL or
%LOCALAPPDATA%\\ACL: the stub is a sleeping pwsh with a sleeping grandchild, and the
diagnostics file goes to a temporary directory (ACL_INSTALLER_TEST_LOGS).
"""
from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
HARNESS = HERE / "bounded_process_harness.ps1"
PWSH = shutil.which("pwsh")


WORKFLOW = HERE.parents[2] / ".github/workflows/release.yml"


def setUpModule():
    # On CI a missing pwsh must fail loudly, not turn every test below into a skip.
    if os.environ.get("GITHUB_ACTIONS") == "true" and os.name == "nt" and not PWSH:
        raise RuntimeError("pwsh (PowerShell 7) is required on the Windows CI runner")


HARNESS_TIMEOUT = 120


def run_bounded(command: list[str], *, marker: str | None = None, timeout: int = HARNESS_TIMEOUT,
                **kwargs) -> subprocess.CompletedProcess:
    """subprocess.run(capture_output=True, text=True) that ends within ``timeout`` even when
    a stub outlives the call.

    The output goes to files, not pipes: a stub that inherited them cannot keep the call
    open, and on a timeout the whole tree (and anything carrying ``marker``) is killed and
    the test fails with its own name and the output so far."""
    problems: list[str] = []
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        process = subprocess.Popen(command, stdout=out, stderr=err, **kwargs)
        try:
            code = process.wait(timeout)
        except subprocess.TimeoutExpired:
            code = None
            # A failing cleanup must not replace the named failure below.
            cleanup = [lambda: subprocess.run(["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                                              capture_output=True, timeout=30),
                       lambda: kill_marked(marker) if marker else None,
                       lambda: process.wait(30)]
            for step in cleanup:
                try:
                    step()
                except Exception as error:  # noqa: BLE001 - reported with the failure
                    problems.append(f"cleanup: {error!r}")
        texts = []
        for stream in (out, err):
            stream.seek(0)
            texts.append(stream.read().decode("utf-8", errors="replace"))
    if code is None:
        raise AssertionError(f"{command[-1]!r} did not finish within {timeout} s:\n{texts[0]}{texts[1]}"
                             + "".join(f"\n{problem}" for problem in problems))
    return subprocess.CompletedProcess(command, code, texts[0], texts[1])


def run_harness(mode: str, marker: str, timeout_seconds: int, log_dir: str, *extra: str,
                env_extra: dict | None = None, timeout: int = HARNESS_TIMEOUT) -> subprocess.CompletedProcess:
    env = dict(os.environ, ACL_INSTALLER_TEST_LOGS=log_dir)
    # Settings of the CI step that runs these tests must not leak into the harness.
    for name in ("ACL_EVIDENCE_COPY_MACHINE_LOGS", "ACL_INSTALLER_TEST_DEADLINE"):
        env.pop(name, None)
    env.update(env_extra or {})
    return run_bounded(
        [PWSH, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(HARNESS),
         "-Mode", mode, "-Marker", marker, "-TimeoutSeconds", str(timeout_seconds), *extra],
        marker=marker if marker.startswith("acl3090-") else None, timeout=timeout, env=env,
    )


def assert_harness_started(test, result):
    test.assertIn("HARNESS-START", result.stdout, result.stdout + result.stderr)


def processes_with(marker: str) -> list[str]:
    """Process ids whose command line contains the marker, other than this query itself.

    The query builds the marker from two halves, so its own command line never matches."""
    head, tail = marker[:8], marker[8:]
    query = (
        f"$m = '{head}' + '{tail}'; "
        "Get-CimInstance Win32_Process -OperationTimeoutSec 15 | "
        "Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -like \"*$m*\" } | "
        "ForEach-Object { $_.ProcessId }"
    )
    result = subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-Command", query],
                            capture_output=True, text=True, timeout=60)
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def kill_marked(marker: str) -> None:
    for pid in processes_with(marker):
        subprocess.run(["taskkill.exe", "/PID", pid, "/T", "/F"], capture_output=True, timeout=30)


@unittest.skipUnless(os.name == "nt" and PWSH, "needs Windows and PowerShell 7 (pwsh)")
class BoundedProcessTest(unittest.TestCase):
    def setUp(self):
        self.log_dir = tempfile.mkdtemp(prefix="acl3090-logs-")
        self.addCleanup(shutil.rmtree, self.log_dir, True)

    def test_timeout_reports_and_kills_tree(self):
        self._check_timeout_path()

    def test_timeout_kills_a_tree_started_without_no_new_window(self):
        # The installer, the uninstaller and ACL.exe are started this way (ShellExecute).
        self._check_timeout_path("-Windowed")

    def test_step_deadline_cuts_a_longer_call_timeout(self):
        # The call allows 600 s, but the step budget has 5 s left: the TIMEOUT comes then.
        self._check_timeout_path("-DeadlineSeconds", "5", timeout=600,
                                 message=r"TIMEOUT: hang stub did not finish within [1-5] s \(the step's time budget ran out")

    def _check_timeout_path(self, *extra, timeout=5, message=r"TIMEOUT: hang stub did not finish within 5 s(?! \()"):
        marker = "acl3090-" + uuid.uuid4().hex
        self.addCleanup(self._kill_leftovers, marker)
        started = time.monotonic()
        result = run_harness("Hang", marker, timeout, self.log_dir, *extra)
        assert_harness_started(self, result)
        elapsed = time.monotonic() - started
        out = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, out)
        self.assertLess(elapsed, 60, out)
        error = re.search(message, out)
        self.assertIsNotNone(error, out)
        for text in ("=== ACL DIAGNOSTICS: hang stub timeout ===",
                     "--- process tree ---", "--- disk ---", "--- memory and cpu ---", marker):
            self.assertIn(text, out)
        # The diagnostics come before the error, so a failing section cannot hide it.
        self.assertLess(out.index("=== ACL DIAGNOSTICS: hang stub timeout ==="), error.start())
        diagnostics = Path(self.log_dir, "diagnostics.txt").read_text(encoding="utf-8")
        self.assertIn("=== ACL DIAGNOSTICS: hang stub timeout ===", diagnostics)
        self.assertIn("--- process tree ---", diagnostics)
        # Both the stub and its grandchild are gone: the whole tree was killed.
        self.assertEqual(self._wait_gone(marker), [])

    def test_the_marker_query_sees_a_live_process(self):
        # Guards the check above: an empty answer must mean "no process", not a broken query.
        marker = "acl3090-" + uuid.uuid4().hex
        sleeper = subprocess.Popen([PWSH, "-NoProfile", "-NonInteractive", "-Command",
                                    f"Start-Sleep 60 # {marker}"])
        try:
            deadline = time.monotonic() + 30
            found = processes_with(marker)
            while not found and time.monotonic() < deadline:
                time.sleep(1)
                found = processes_with(marker)
            self.assertEqual(found, [str(sleeper.pid)])
        finally:
            sleeper.kill()
            sleeper.wait(30)

    def test_exit_code_is_propagated(self):
        for extra in ((), ("-Windowed",)):
            with self.subTest(extra=extra):
                result = run_harness("Exit", "unused", 30, self.log_dir, *extra)
                assert_harness_started(self, result)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("EXIT=3 TYPE=System.Int32", result.stdout)
                self.assertNotIn("ACL DIAGNOSTICS", result.stdout + result.stderr)

    def test_arguments_with_spaces_and_quotes_arrive_intact(self):
        result = run_harness("Args", "unused", 60, self.log_dir)
        assert_harness_started(self, result)
        self.assertIn("EXIT=0", result.stdout, result.stdout + result.stderr)
        printed = Path(self.log_dir, "args.txt").read_text(encoding="utf-8-sig").splitlines()
        self.assertEqual([line for line in printed if line.startswith("ARG=")],
                         ["ARG=[a b]", 'ARG=[x"y]', "ARG=[C:\\d e\\]", "ARG=[plain]"])

    def test_a_hung_diagnostic_section_is_abandoned_and_killed(self):
        marker = "acl3090-" + uuid.uuid4().hex
        self.addCleanup(self._kill_leftovers, marker)
        started = time.monotonic()
        result = run_harness("SectionHang", marker, 3, self.log_dir)
        assert_harness_started(self, result)
        self.assertLess(time.monotonic() - started, 30, result.stdout + result.stderr)
        self.assertIn("SECTION=(section did not finish within 3 s)", result.stdout)
        self.assertEqual(self._wait_gone(marker), [])

    def test_machine_logs_stay_out_of_the_kept_file_unless_allowed(self):
        local = tempfile.mkdtemp(prefix="acl3090-localappdata-")
        self.addCleanup(shutil.rmtree, local, True)
        logs = Path(local, "ACL", "logs")
        logs.mkdir(parents=True)
        marker = "acl3090-machine-" + uuid.uuid4().hex
        (logs / "acl.log").write_bytes(f"line {marker}\n".encode())
        Path(local, "ACL", ".env").write_bytes(b"SECRET=acl3090-not-copied\n")
        report = Path(self.log_dir, "diagnostics.txt")

        result = run_harness("MachineLogs", "unused", 30, self.log_dir, env_extra={"LOCALAPPDATA": local})
        assert_harness_started(self, result)
        self.assertIn("DIAGNOSTICS-RETURNED", result.stdout, result.stdout + result.stderr)
        self.assertIn(marker, result.stdout)                      # printed to the (masked) job log
        self.assertNotIn(marker, report.read_text(encoding="utf-8-sig"))  # never kept in the artifact
        self.assertNotIn("--- skipped: diagnostics budget used ---", result.stdout)

        report.unlink()
        result = run_harness("MachineLogs", "unused", 30, self.log_dir,
                             env_extra={"LOCALAPPDATA": local, "ACL_EVIDENCE_COPY_MACHINE_LOGS": "1"})
        self.assertIn(marker, report.read_text(encoding="utf-8-sig"), result.stdout + result.stderr)

    def test_evidence_copies_machine_logs_only_when_allowed(self):
        local = tempfile.mkdtemp(prefix="acl3090-localappdata-")
        self.addCleanup(shutil.rmtree, local, True)
        logs = Path(local, "ACL", "logs")
        logs.mkdir(parents=True)
        (logs / "acl.log").write_bytes(b"app log\n")
        Path(local, "ACL", ".env").write_bytes(b"SECRET=acl3090-not-copied\n")
        script = HERE.parent / "installer_test_evidence.ps1"
        copied = Path(self.log_dir, "acl-machine-logs")
        for allowed in (False, True):
            with self.subTest(allowed=allowed):
                env = dict(os.environ, ACL_INSTALLER_TEST_LOGS=self.log_dir, LOCALAPPDATA=local)
                env.pop("ACL_EVIDENCE_COPY_MACHINE_LOGS", None)
                if allowed:
                    env["ACL_EVIDENCE_COPY_MACHINE_LOGS"] = "1"
                result = run_bounded([PWSH, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                      "-File", str(script)], env=env)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("=== ACL DIAGNOSTICS: evidence snapshot ===", result.stdout)
                self.assertEqual(copied.exists(), allowed)
        self.assertEqual(sorted(p.name for p in copied.iterdir()), ["acl.log"])
        self.assertNotIn("acl3090-not-copied", Path(self.log_dir, "diagnostics.txt").read_text(encoding="utf-8-sig"))

    def test_release_detect_step_tells_phased_and_old_scripts_apart(self):
        import yaml  # packaging tests run with requirements.txt installed

        steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["publish"]["steps"]
        run = next(s["run"] for s in steps if s.get("name") == "Detect installer test layout")
        current = (HERE.parent / "test_installer.ps1").read_bytes()
        old = (b'[CmdletBinding()]\r\nparam(\r\n    [Parameter(Mandatory = $true)]\r\n    [string]$Version,\r\n'
               b'    [string]$InstallerPath = ""\r\n)\r\nthrow "the detect step must not run the script"\r\n')
        for name, text, expected in (("phased", current, "true"), ("old", old, "false"), ("missing", None, "false")):
            with self.subTest(layout=name):
                root = Path(tempfile.mkdtemp(prefix="acl3090-detect-"))
                self.addCleanup(shutil.rmtree, root, True)
                if text is not None:
                    (root / "packaging/windows").mkdir(parents=True)
                    (root / "packaging/windows/test_installer.ps1").write_bytes(text)
                github_env = root / "github_env.txt"
                result = run_bounded([PWSH, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                      "-Command", run], cwd=root, timeout=60,
                                     env=dict(os.environ, GITHUB_ENV=str(github_env)))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                raw = github_env.read_bytes()
                # pwsh 7 writes UTF-8; Windows PowerShell 5.1 would write UTF-16.
                text_out = raw.decode("utf-16") if raw[:2] == b"\xff\xfe" else raw.decode("utf-8-sig")
                self.assertEqual(text_out.split(),
                                 [f"ACL_INSTALLER_TEST_PHASES={expected}"])

    def test_output_file_is_captured_and_printed(self):
        result = run_harness("Output", "acl3090-output-text", 30, self.log_dir)
        assert_harness_started(self, result)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("EXIT=0 TYPE=System.Int32", result.stdout)
        self.assertIn("FILE=acl3090-output-text", result.stdout)
        # The helper also prints the captured text to the step log.
        self.assertGreaterEqual(result.stdout.count("acl3090-output-text"), 2)

    def test_missing_executable_fails_without_diagnostics(self):
        result = run_harness("Missing", "unused", 30, self.log_dir)
        assert_harness_started(self, result)
        out = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, out)
        self.assertNotIn("EXIT=", result.stdout)
        self.assertIn("no-such-program.exe", out)
        self.assertNotIn("ACL DIAGNOSTICS", out)

    def test_diagnostics_report_a_missing_log_and_finish(self):
        result = run_harness("Diagnostics", "unused", 30, self.log_dir, "-BudgetSeconds", "60")
        out = result.stdout + result.stderr
        assert_harness_started(self, result)
        self.assertEqual(result.returncode, 0, out)
        self.assertIn("(no such file)", out)
        # Only what does not depend on the runner's health: the release runs these tests
        # too, and a slow WMI or Defender query there must not block a release. A section
        # that fails is reported in its place and the snapshot goes on.
        self.assertIn("=== END ACL DIAGNOSTICS", out)
        self.assertIn("DIAGNOSTICS-RETURNED", result.stdout)

    def test_a_progress_record_is_not_a_failed_section_but_an_error_is(self):
        result = run_harness("SectionStreams", "unused", 30, self.log_dir)
        assert_harness_started(self, result)
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, out)
        self.assertIn("PROGRESS=[progress-done]", result.stdout, out)
        error = re.search(r"ERROR=\[before-error\s*\(section failed with exit code 1: .*acl3090-boom", result.stdout, re.S)
        self.assertIsNotNone(error, out)

    def test_port_check_sees_a_listener_and_a_free_port(self):
        with socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen()
            port = str(server.getsockname()[1])
            result = run_harness("Port", port, 30, self.log_dir)
            assert_harness_started(self, result)
            self.assertIn("LISTENING=True", result.stdout, result.stdout + result.stderr)
        result = run_harness("Port", port, 30, self.log_dir)
        self.assertIn("LISTENING=False", result.stdout, result.stdout + result.stderr)

    def test_the_runner_ends_when_an_orphan_holds_the_output(self):
        # If the timeout path ever breaks, a stub that inherited the output must not hang
        # the suite: the call fails by its own bound, names itself and kills the tree.
        marker = "acl3090-" + uuid.uuid4().hex
        self.addCleanup(kill_marked, marker)
        command = ("Start-Process -NoNewWindow -FilePath (Get-Process -Id $PID).Path -ArgumentList "
                   f"'-NoProfile', '-Command', 'Start-Sleep 90 # {marker}'; 'ORPHAN-STARTED'; Start-Sleep 90")
        started = time.monotonic()
        with self.assertRaisesRegex(AssertionError, r"did not finish within 5 s:"):
            run_bounded([PWSH, "-NoProfile", "-NonInteractive", "-Command", command], marker=marker, timeout=5)
        self.assertLess(time.monotonic() - started, 60)
        self.assertEqual(self._wait_gone(marker), [])

    def test_diagnostics_never_throw_and_respect_the_budget(self):
        started = time.monotonic()
        # 20 s: one section fits (its timeout plus 15 s to kill it), the rest are skipped.
        result = run_harness("Diagnostics", "unused", 30, self.log_dir, "-BudgetSeconds", "20")
        assert_harness_started(self, result)
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, out)
        self.assertLess(time.monotonic() - started, 60, out)
        self.assertIn("=== ACL DIAGNOSTICS: budget check ===", out)
        self.assertIn("--- process tree ---", out)
        self.assertIn("--- skipped: diagnostics budget used ---", out)
        self.assertIn("DIAGNOSTICS-RETURNED", result.stdout)

    def _wait_gone(self, marker):
        deadline = time.monotonic() + 15
        left = processes_with(marker)
        while left and time.monotonic() < deadline:
            time.sleep(1)
            left = processes_with(marker)
        return left

    def _kill_leftovers(self, marker):
        kill_marked(marker)


if __name__ == "__main__":
    unittest.main()

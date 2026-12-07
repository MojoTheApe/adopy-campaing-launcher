"""ACL-3090: the bounded process helper of the installer test fails fast on a hang.

These tests run the real helper (installer_test_common.ps1) through a small harness on
Windows. They never install anything and never touch %LOCALAPPDATA%\\Programs\\ACL or
%LOCALAPPDATA%\\ACL: the stub is a sleeping pwsh with a sleeping grandchild, and the
diagnostics file goes to a temporary directory (ACL_INSTALLER_TEST_LOGS).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
import unittest
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
HARNESS = HERE / "bounded_process_harness.ps1"
PWSH = shutil.which("pwsh")


def run_harness(mode: str, marker: str, timeout_seconds: int, log_dir: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, ACL_INSTALLER_TEST_LOGS=log_dir)
    return subprocess.run(
        [PWSH, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(HARNESS),
         "-Mode", mode, "-Marker", marker, "-TimeoutSeconds", str(timeout_seconds)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, env=env,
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


@unittest.skipUnless(os.name == "nt" and PWSH, "needs Windows and PowerShell 7 (pwsh)")
class BoundedProcessTest(unittest.TestCase):
    def setUp(self):
        self.log_dir = tempfile.mkdtemp(prefix="acl3090-logs-")
        self.addCleanup(shutil.rmtree, self.log_dir, True)

    def test_timeout_reports_and_kills_tree(self):
        marker = "acl3090-" + uuid.uuid4().hex
        self.addCleanup(self._kill_leftovers, marker)
        started = time.monotonic()
        result = run_harness("Hang", marker, 5, self.log_dir)
        assert_harness_started(self, result)
        elapsed = time.monotonic() - started
        out = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, out)
        self.assertLess(elapsed, 60, out)
        for text in ("TIMEOUT: hang stub did not finish within 5 s",
                     "=== ACL DIAGNOSTICS: hang stub timeout ===",
                     "--- process tree ---", "--- disk ---", "--- memory and cpu ---", marker):
            self.assertIn(text, out)
        # The diagnostics come before the error, so a failing section cannot hide it.
        self.assertLess(out.index("=== ACL DIAGNOSTICS: hang stub timeout ==="),
                        out.index("TIMEOUT: hang stub did not finish within 5 s"))
        diagnostics = Path(self.log_dir, "diagnostics.txt").read_text(encoding="utf-8")
        self.assertIn("=== ACL DIAGNOSTICS: hang stub timeout ===", diagnostics)
        self.assertIn("--- process tree ---", diagnostics)
        # Both the stub and its grandchild are gone: the whole tree was killed.
        deadline = time.monotonic() + 15
        left = processes_with(marker)
        while left and time.monotonic() < deadline:
            time.sleep(1)
            left = processes_with(marker)
        self.assertEqual(left, [])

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
        result = run_harness("Exit", "unused", 30, self.log_dir)
        assert_harness_started(self, result)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("EXIT=3 TYPE=System.Int32", result.stdout)
        self.assertNotIn("ACL DIAGNOSTICS", result.stdout + result.stderr)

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

    def test_diagnostics_never_throw_and_respect_the_budget(self):
        started = time.monotonic()
        result = run_harness("Diagnostics", "unused", 30, self.log_dir)
        assert_harness_started(self, result)
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, out)
        self.assertLess(time.monotonic() - started, 60, out)
        self.assertIn("=== ACL DIAGNOSTICS: budget check ===", out)
        self.assertIn("--- skipped: diagnostics budget used ---", out)
        self.assertIn("DIAGNOSTICS-RETURNED", result.stdout)

    def _kill_leftovers(self, marker):
        for pid in processes_with(marker):
            subprocess.run(["taskkill.exe", "/PID", pid, "/T", "/F"], capture_output=True, timeout=30)


if __name__ == "__main__":
    unittest.main()

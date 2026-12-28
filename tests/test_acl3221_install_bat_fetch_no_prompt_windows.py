"""Install ACL.bat: the release download never asks for a login (ACL-3221).

The PowerShell payload of the bootstrap is loaded without its final Install-Acl
call. Tools, the running-server check and the install folder are replaced by
scratch ones, and git is a real .exe (pip/distlib wrapper) that records its
arguments and environment and fails like a private repository without a stored
login. Nothing here touches the real ACL install or the network.
"""
from __future__ import annotations

import os
import re
import subprocess
import shutil
import sys
from pathlib import Path

import pytest

from tests.acl3211_launcher_harness import LOGGED, PROJECT_URL, ROOT, base_env, prompting_env, read_log

pytestmark = pytest.mark.windows_only(reason="runs the PowerShell payload of Install ACL.bat")

_FAKE_GIT_PY = r'''import os, sys

LOGGED = %r

def main():
    args = sys.argv[1:]
    joined = " " + " ".join(args) + " "
    with open(os.environ["FAKE_GIT_LOG"], "a", encoding="utf-8") as log:
        log.write("CALL" + chr(10))
        log.write("ARGS=" + " ".join(args) + chr(10))
        for name in LOGGED:
            log.write(name + "=" + os.environ.get(name, "") + chr(10))
    if " remote get-url origin " in joined:
        print(os.environ["FAKE_ORIGIN"])
        return 0
    if " status --porcelain " in joined:
        return 0
    if " config --get core.sshCommand " in joined:
        if os.environ.get("FAKE_CORE_SSH"):
            print(os.environ["FAKE_CORE_SSH"])
            return 0
        return 1
    if " fetch " in joined or " clone " in joined:
        sys.stderr.write("fatal: Authentication failed for 'https://github.com/x.git/'" + chr(10))
        return 128
    return 0

if __name__ == "__main__":
    sys.exit(main())
''' % (LOGGED,)

_DRIVER = r'''
param([string]$Bat, [string]$Git, [string]$Folder)
$source = Get-Content -LiteralPath $Bat -Raw
$payload = ($source -split '(?m)^# ACL_POWERSHELL_BEGIN\r?$', 2)[1]
# Everything but the final "try { Install-Acl ... }" entry point.
$payload = $payload.Substring(0, $payload.LastIndexOf("`ntry {"))
. ([ScriptBlock]::Create($payload))
function Get-AclTools { @{ Python = 'python'; Git = $Git } }
function Assert-AclStopped {}
function Get-AclInstallFolder { $Folder }
try { Install-Acl; Write-Output 'INSTALL-RETURNED' ; exit 0 }
catch { Write-Output ('ERROR: ' + $_.Exception.Message); exit 1 }
'''


@pytest.fixture
def scene(tmp_path):
    scripts = pytest.importorskip("pip._vendor.distlib.scripts")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "fakegit.py").write_text(_FAKE_GIT_PY, encoding="utf-8")
    maker = scripts.ScriptMaker(None, str(bin_dir))
    maker.executable = sys.executable
    maker.variants = {""}
    maker.make("git = fakegit:main")
    (tmp_path / "driver.ps1").write_text(_DRIVER, encoding="utf-8")
    return tmp_path


def _run(scene: Path, folder: Path, **extra: str):
    env = base_env(scene)
    env["PYTHONPATH"] = str(scene / "bin")
    env["FAKE_GIT_LOG"] = str(scene / "git.log")
    env["FAKE_ORIGIN"] = PROJECT_URL
    env.update(extra)
    powershell = shutil.which("powershell.exe")
    assert powershell
    result = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(scene / "driver.ps1"),
         "-Bat", str(ROOT / "Install ACL.bat"), "-Git", str(scene / "bin" / "git.exe"), "-Folder", str(folder)],
        env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
    return result, read_log(scene / "git.log")


def _network(calls):
    return [c for c in calls if re.search(r"(^| )(clone|fetch) ", c["ARGS"])]


def _assert_no_prompt(call):
    assert call["GIT_TERMINAL_PROMPT"] == "0"
    assert call["GCM_INTERACTIVE"] == "never"
    assert call["GIT_ASKPASS"] == "", "an inherited askpass would open a window"
    assert call["SSH_ASKPASS"] == "", "an inherited askpass would open a window"
    assert "-c core.askPass= " in call["ARGS"]
    assert call["GIT_SSH_COMMAND"].endswith(" -o BatchMode=yes")


def test_fresh_install_clone_cannot_prompt_and_leaves_nothing(scene):
    folder = scene / "Documents" / "ACL"
    result, calls = _run(scene, folder, **prompting_env())
    assert result.returncode == 1, result.stdout + result.stderr
    net = _network(calls)
    assert len(net) == 1, calls
    clone = net[0]
    _assert_no_prompt(clone)
    assert re.match(r"-c core\.askPass= clone --quiet --no-checkout --branch main " + re.escape(PROJECT_URL) + " ", clone["ARGS"])
    assert clone["GIT_SSH_COMMAND"] == "ssh -o BatchMode=yes"
    message = result.stdout
    assert "ERROR: Could not download the ACL release from GitHub" in message
    assert "No sign-in window was opened" in message
    assert not folder.exists()
    assert not any(" checkout " in " " + c["ARGS"] + " " for c in calls)


def test_existing_install_fetch_cannot_prompt_and_stays_untouched(scene):
    folder = scene / "Documents" / "ACL"
    (folder / ".git").mkdir(parents=True)
    sentinel = folder / "start_dashboard.bat"
    sentinel.write_text("current version\n", encoding="utf-8")
    result, calls = _run(scene, folder, **prompting_env())
    assert result.returncode == 1, result.stdout + result.stderr
    net = _network(calls)
    assert len(net) == 1, calls
    fetch = net[0]
    _assert_no_prompt(fetch)
    assert fetch["ARGS"] == f"-C {folder} -c core.askPass= fetch --quiet origin main:refs/remotes/origin/main --tags"
    assert "Could not download the ACL release from GitHub" in result.stdout
    assert "an existing ACL install is untouched" in result.stdout
    assert sentinel.read_text(encoding="utf-8") == "current version\n"
    assert sorted(p.name for p in folder.iterdir()) == [".git", "start_dashboard.bat"]
    # Nothing moved the checkout: no checkout, merge, reset or clean.
    for verb in ("checkout", "merge", "reset", "clean"):
        assert not any(f" {verb} " in " " + c["ARGS"] + " " for c in calls), verb


@pytest.mark.parametrize("extra, expected", [
    ({}, "ssh -o BatchMode=yes"),
    ({"GIT_SSH_COMMAND": "ssh -i acl_key"}, "ssh -i acl_key -o BatchMode=yes"),
    ({"FAKE_CORE_SSH": "ssh -p 2222"}, "ssh -p 2222 -o BatchMode=yes"),
    ({"GIT_SSH": "plink.exe"}, ""),
    ({"GIT_SSH": "plink.exe", "GIT_SSH_COMMAND": "ssh -i acl_key"}, "ssh -i acl_key -o BatchMode=yes"),
], ids=["default", "own_command", "core_ssh_command", "git_ssh_only", "git_ssh_and_command"])
def test_ssh_command_keeps_the_users_choice_and_adds_batch_mode(scene, extra, expected):
    result, calls = _run(scene, scene / "Documents" / "ACL", **extra)
    assert result.returncode == 1
    assert _network(calls)[0]["GIT_SSH_COMMAND"] == expected


def test_helper_restores_the_process_environment(scene):
    # The settings live for one git call only: a later step of the installer
    # (and its children) sees the user's own environment again.
    probe = _DRIVER.replace(
        "try { Install-Acl;",
        "$env:GIT_ASKPASS = 'mine.exe'; $env:GIT_TERMINAL_PROMPT = '1'\n"
        "try { Install-Acl } catch {}\n"
        "Write-Output \"AFTER [$env:GIT_ASKPASS] [$env:GIT_TERMINAL_PROMPT] [$env:GIT_SSH_COMMAND]\"\n"
        "try { ")
    (scene / "driver.ps1").write_text(probe, encoding="utf-8")
    result, _ = _run(scene, scene / "Documents" / "ACL")
    assert "AFTER [mine.exe] [1] []" in result.stdout, result.stdout


def test_the_bat_has_no_unguarded_network_git_call():
    text = (ROOT / "Install ACL.bat").read_text(encoding="ascii")
    payload = re.split(r"(?m)^# ACL_POWERSHELL_BEGIN\r?$", text, maxsplit=1)[1]
    assert not re.search(r"&\s*\$\S*Git\S*\s+(clone|fetch|pull|ls-remote)\b", payload)
    assert not re.search(r"Invoke-AclGit\s+\S+\s+\S+\s+@\('(clone|fetch|pull|ls-remote)'", payload)
    assert "Invoke-AclGitNoPrompt $tools.Git $null @('clone'" in payload
    assert "Invoke-AclGitNoPrompt $tools.Git $checkout @('fetch'" in payload

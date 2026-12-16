"""ACL-3098: автозапуск шлюза — одна задача «при входе» и ничего больше. Только dry-run."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "packaging" / "windows" / "acl_web_task.ps1"
NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
pytestmark = pytest.mark.windows_only(reason="Task Scheduler XML from a PowerShell script with Windows paths")


def _shell() -> str | None:
    return shutil.which("powershell") or shutil.which("pwsh")


def test_script_never_names_the_desktop_settings_folder_or_other_autostarts():
    text = SCRIPT.read_text(encoding="utf-8")
    assert not re.search(r"LOCALAPPDATA%?[\\/]+ACL(?!-Web)", text, re.IGNORECASE)
    code = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))
    for forbidden in ("Startup", "selected_cm", ".lnk", "8765", "9090"):
        assert forbidden not in code, forbidden
    assert text.count("Register-ScheduledTask") == 1 and text.count("Unregister-ScheduledTask") == 1
    assert 'Default = "dryrun"' in text.replace("$Mode = ", "Default = ")


@pytest.mark.skipif(_shell() is None, reason="PowerShell is not available")
def test_dry_run_prints_the_logon_task_for_the_web_install(tmp_path):
    install = r"C:\ACL-Web\app"
    proc = subprocess.run([_shell(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                           str(SCRIPT), "-Mode", "dryrun", "-WebInstall", install, "-WebRoot", r"D:\acl-web"],
                          capture_output=True, text=True, timeout=120, env={**os.environ})
    assert proc.returncode == 0, proc.stderr
    xml = proc.stdout.strip()
    root = ET.fromstring(xml.split("?>", 1)[1])
    assert root.find("t:RegistrationInfo/t:URI", NS).text == r"\ACL Web Gateway"
    trigger = root.find("t:Triggers/t:LogonTrigger", NS)
    assert trigger is not None and trigger.find("t:UserId", NS).text
    assert root.find("t:Principals/t:Principal/t:RunLevel", NS).text == "LeastPrivilege"
    exec_ = root.find("t:Actions/t:Exec", NS)
    assert exec_.find("t:Command", NS).text == install + r"\.venv\Scripts\pythonw.exe"
    assert exec_.find("t:Arguments", NS).text == f'"{install}\\serve_gateway.py" --web-root "D:\\acl-web"'
    assert exec_.find("t:WorkingDirectory", NS).text == install
    assert len(root.findall("t:Actions/t:Exec", NS)) == 1
    assert not re.search(r"\\ACL(\\|<|\")", xml.replace("ACL-Web", "")), "desktop ACL folder in the task"

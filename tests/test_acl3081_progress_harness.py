"""ACL-3081: the shared Limited_QA progress module (steps, timer, poll slots) in node."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "src" / "web" / "static" / "lqa_progress.js"


def test_progress_module_in_node():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is not installed")
    run = subprocess.run([node, str(ROOT / "tests" / "acl3081_lqa_progress_harness.cjs"), str(MODULE)],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert run.returncode == 0, run.stderr + run.stdout
    assert run.stdout.strip().endswith("ok")


def test_both_pages_load_the_module_before_their_own_script():
    report = (ROOT / "src/web/templates/report.html").read_text(encoding="utf-8")
    page = (ROOT / "src/web/templates/limited_qa.html").read_text(encoding="utf-8")
    assert report.index('src="/static/lqa_progress.js"') < report.index('src="/static/account_limited_qa.js"')
    assert page.index('src="/static/lqa_progress.js"') < page.index('src="/static/limited_qa.js"')


def test_the_module_never_writes_html():
    code = MODULE.read_text(encoding="utf-8")
    assert "innerHTML" not in code and "insertAdjacentHTML" not in code

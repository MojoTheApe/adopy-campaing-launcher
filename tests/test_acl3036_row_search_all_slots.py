"""ACL-3036: поиск профиля на строке аккаунта (Accounts) идёт по всем пространствам Multilogin, слот — у находки."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_row_search_covers_every_slot():
    out = subprocess.run(
        [shutil.which("node"), str(ROOT / "tests" / "acl_3036_row_search_all_harness.cjs"),
         str(ROOT / "src" / "web" / "templates" / "report.html")],
        capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert out.returncode == 0 and "ok" in out.stdout, out.stdout + out.stderr

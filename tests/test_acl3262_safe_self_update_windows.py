"""cmd.exe: a start_dashboard.bat shifted by its own update still finishes it (ACL-3262).

See test_acl3262_safe_self_update.py.
"""
from __future__ import annotations

import pytest

from tests.acl3211_launcher_swap import PORT_BUSY, UPDATED, current
from tests.test_acl3211_launcher_swap_windows import _simulate, fakes  # noqa: F401 — fakes: fixture

# ACL-1582: runs only in the Windows CI job; the reason is in the marker.
pytestmark = pytest.mark.windows_only(reason="runs start_dashboard.bat in cmd.exe while git replaces it")


@pytest.mark.parametrize("mode", ("longer", "shorter"))
def test_a_shifted_bat_launcher_does_not_break_the_update(mode, fakes, tmp_path):
    old = current("start_dashboard.bat")
    title = b"title Adopy Campaign Manager"
    assert title in old
    new = old.replace(title, title + b"\r\nREM " + b"x" * 200 if mode == "longer" else b"title ACL", 1)
    run = _simulate(tmp_path / "run", fakes, old, new)

    assert run["updated"] == "True", run
    assert UPDATED in run["stdout"] and PORT_BUSY in run["stdout"], run
    assert run["stderr"] == "", run
    assert run["stdout"].count("Checking for updates...") == 1

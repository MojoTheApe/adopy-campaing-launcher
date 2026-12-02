"""ACL-3034: Multilogin 403 «Wrong permissions» на старте профиля — понятный текст на строке аккаунта.

Только фейки: без Multilogin, сети и живых аккаунтов.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.fb_api import mlx_session as m  # noqa: E402


class _Err(Exception):
    def __init__(self, text: str, status: int | None = None):
        super().__init__(text)
        self.status = status


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for s in "AB":
        monkeypatch.delenv(f"MULTILOGIN_WORKSPACE_{s}", raising=False)
        monkeypatch.delenv(f"MULTILOGIN_WORKSPACE_ID_{s}", raising=False)
        monkeypatch.delenv(f"MULTILOGIN_AUTOMATION_TOKEN_{s}", raising=False)
    events: list = []
    monkeypatch.setattr(m, "record_event", lambda *a, **k: events.append(a))
    m._BATCHES.clear()
    yield events
    m._BATCHES.clear()


@pytest.mark.parametrize("slot", ["A", "B", ""])
def test_wrong_permissions_403_on_start_is_named(slot):
    err = _Err("Start profile failed HTTP 403: Wrong permissions", status=403)
    assert m.classify(err, slot) == m.NO_PERMISSION


def test_message_names_the_slot_workspace():
    text, code = m.humanize(_Err("Start profile failed HTTP 403: Wrong permissions", 403), "B", "KLD1")
    assert code == m.NO_PERMISSION
    assert text == ("Multilogin refused to start this profile (no permission). Sign in again in the "
                    "Multilogin app on this computer; if it repeats, reconnect KLD with a user that "
                    "has access to it.")
    assert "Inhouse" in m.message_for(m.NO_PERMISSION, "A")
    assert "this Multilogin connection" in m.message_for(m.NO_PERMISSION, "")


def test_no_permission_does_not_stop_the_slot_for_other_accounts():
    m.begin_batch("batch-1")
    for _ in range(3):
        m.humanize(_Err("Start profile failed HTTP 403: Wrong permissions", 403), "B", "KLD1")
    assert m.NO_PERMISSION not in m.BATCH_STOPS
    assert not m._BATCHES["batch-1"]["stopped"] and not m._BATCHES["batch-1"]["suspect"]


def test_known_403_and_other_errors_keep_their_codes():
    restricted = _Err("Start profile failed HTTP 403: restricted permission", 403)
    assert m.classify(restricted, "B") == m.SESSION_LOST
    assert m.classify(restricted, "A") == m.WORKSPACE_MISMATCH
    assert m.classify(_Err("Start profile failed HTTP 401: unauthorized", 401), "A") == m.TOKEN_EXPIRED
    assert m.classify(_Err("Start profile failed HTTP 500: boom", 500), "A") == ""
    assert m.classify(_Err("Get profiles failed HTTP 403: Wrong permissions", 403), "A") == ""

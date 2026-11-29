"""ACL-2977: the Open profile line tells already-open, attached, opened (with seconds) and opened-by-hand apart.

Pure unit tests: no Multilogin, no Meta, no browser.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.fb_api import open_timing, warm  # noqa: E402
from src.web import warm_api  # noqa: E402


def test_open_timer_elapsed_matches_the_event_clock():
    now = [100.0]
    timer = open_timing.OpenTimer("Acc", "A", "warm", clock=lambda: now[0])
    now[0] = 107.44
    assert timer.elapsed_s() == 7.4
    assert timer.payload("started")["total_s"] == 7.44


def test_hand_opened_refusal_keeps_its_sentence_and_says_nothing_changed(monkeypatch):
    seen = {}
    monkeypatch.setattr(warm_api, "_set_result", lambda job, label, res: seen.update(res))
    warm_api._on_open_result("job", "Acc", {"ok": False, "code": "open_by_hand", "message": warm.HAND_MESSAGE})
    assert seen["message"].startswith(warm.HAND_MESSAGE) and seen["message"].endswith("Nothing was changed.")
    assert seen["code"] == "open_by_hand" and seen["status_read"] == "n/a"


def test_other_refusals_are_not_touched(monkeypatch):
    seen = {}
    monkeypatch.setattr(warm_api, "_set_result", lambda job, label, res: seen.update(res))
    warm_api._on_open_result("job", "Acc", {"ok": False, "code": "busy", "message": "An action is using this profile."})
    assert seen["message"] == "An action is using this profile."


def test_adopted_counts_as_a_successful_open_for_auto_warm():
    assert "adopted" in warm_api._OK_CODES and "already_open" in warm_api._OK_CODES and "started" in warm_api._OK_CODES

"""ACL-2973: failed MLX start records the slot, HTTP status and MLX error code; no ids reach the log."""
from __future__ import annotations

import json

import pytest

from src.fb_ads_rpa import profile_proxy_gate as gate
from src.fb_api import launch, mlx_session, open_timing, stop_log, warm
from src.fb_api import profile as prof
from src.meta_campaign_agent.multilogin_launcher import MultiloginLauncherError

# Поддельные id собираются на лету: в исходнике нет UUID-литералов (секрет-скан CI).
PID = "-".join(["1" * 8, "2" * 4, "3" * 4, "4" * 4, "5" * 12])
FOLDER = "-".join(["9" * 8, "8" * 4, "7" * 4, "6" * 4, "5" * 12])


@pytest.fixture
def rows(monkeypatch):
    got = []
    monkeypatch.setattr(launch, "_record", lambda e: got.append(e))
    monkeypatch.setattr(gate, "ensure_profile_has_proxy", lambda *a, **k: None)
    monkeypatch.setattr(prof, "running_state", lambda l, p: ("not_running", None))
    monkeypatch.setattr(stop_log, "wait_or_refusal", lambda *a, **k: "")
    monkeypatch.setattr(launch, "_PACER", launch.StartPacer(limit=lambda: 0))
    monkeypatch.setattr(mlx_session, "note_failure", lambda *a, **k: None)
    monkeypatch.setattr(warm, "_proxy_refusal", lambda *a: "")
    return got


class _Launcher:
    def __init__(self, err):
        self.err = err

    def start_profile(self, folder_id, profile_id, *, headless=False):
        raise self.err


def _open(err, slot="B"):
    with mlx_session.scope(account="Doc1"):
        return prof.open_profile(PID, FOLDER, slot, launcher_factory=lambda i: _Launcher(err),
                                 local_probe=lambda p: ("none", None), sleep=lambda s: None)


def test_failed_start_row_has_slot_status_and_code(rows):
    err = MultiloginLauncherError("Start failed", status=403, error_code="FORBIDDEN_REQUEST")
    with pytest.raises(Exception):
        _open(err, "B")
    (row,) = [r for r in rows if r["event"] == "fb_api_mlx_start"]
    assert row["ok"] is False and row["slot"] == "B"
    assert row["mlx_status"] == 403 and row["mlx_error"] == "FORBIDDEN_REQUEST"


def test_free_text_code_and_ids_never_reach_the_row(rows):
    err = MultiloginLauncherError(f"bad {PID} {FOLDER}", status=500,
                                  error_code=f"profile {PID} not found in {FOLDER}")
    with pytest.raises(Exception):
        _open(err, "A")
    (row,) = [r for r in rows if r["event"] == "fb_api_mlx_start"]
    assert row["mlx_error"] == "OTHER" and row["mlx_status"] == 500
    text = json.dumps(row)
    assert PID not in text and FOLDER not in text and "token" not in text.lower()


def test_open_event_note_is_scrubbed_too(rows):
    err = MultiloginLauncherError("x", status=500, error_code=f"id {PID}")
    timer = open_timing.OpenTimer("Doc1", "B", "warm")
    with open_timing.activate(timer):
        with pytest.raises(Exception):
            _open(err)
    assert timer.notes["mlx_error"] == "OTHER" and timer.notes["mlx_status"] == 500
    assert PID not in json.dumps(timer.notes)


def test_success_row_has_slot_and_no_error_fields(rows):
    launch.record_start(ok=True, took_s=1.0, attempt=1, slot="a")
    assert rows[0]["slot"] == "A" and "mlx_status" not in rows[0] and "mlx_error" not in rows[0]


def test_behaviour_unchanged_error_still_raised(rows):
    err = MultiloginLauncherError("Start failed", status=500, error_code="SERVER_BUSY")
    with pytest.raises(MultiloginLauncherError) as info:
        _open(err)
    assert info.value is err


def test_failures_sum_by_slot(tmp_path):
    lines = [
        {"event": "fb_api_mlx_start", "ok": False, "slot": "A", "mlx_status": 403, "mlx_error": "FORBIDDEN_REQUEST"},
        {"event": "fb_api_mlx_start", "ok": False, "slot": "A", "mlx_status": 403, "mlx_error": "FORBIDDEN_REQUEST"},
        {"event": "fb_api_mlx_start", "ok": False, "slot": "B", "error": "TimeoutError"},
        {"event": "fb_api_mlx_start", "ok": True, "slot": "B"},
        {"event": "fb_api_mlx_start", "ok": False, "mlx_status": 500},
        {"event": "other", "ok": False},
    ]
    path = tmp_path / "j.jsonl"
    path.write_text("\n".join(json.dumps(x) for x in lines) + "\nnot json\n", encoding="utf-8")
    assert launch.read_start_failures(path) == {
        "A": {"403/FORBIDDEN_REQUEST": 2}, "B": {"TimeoutError": 1}, "?": {"500": 1}}
    assert launch.read_start_failures(tmp_path / "missing.jsonl") == {}


def test_dashless_hex_code_is_not_kept():
    for raw in ("A" * 32, "0123456789ABCDEF0123456789ABCDEF", "DEADBEEF12345678"):
        err = MultiloginLauncherError("x", status=500, error_code=raw)
        assert launch.mlx_failure_fields(err)["mlx_error"] == "OTHER"
    err = MultiloginLauncherError("x", status=500, error_code="FORBIDDEN_REQUEST")
    assert launch.mlx_failure_fields(err)["mlx_error"] == "FORBIDDEN_REQUEST"

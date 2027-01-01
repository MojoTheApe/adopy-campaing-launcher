"""Two Multilogin slots must never be the same workspace, and can be logged out.

A buyer typed the KLD login while the Inhouse slot was selected: both slots then
pointed at KLD and the page still said "Connected (Inhouse)". Only fakes here —
no Multilogin, no network; tokens are JWTs built in the test.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import secrets
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.web import mlx_slots  # noqa: E402
from src.web.app import app  # noqa: E402

LABELS = {"A": "Inhouse", "B": "KLD"}
KEYS = [f"MULTILOGIN_{k}_{s}" for s in "AB" for k in ("AUTOMATION_TOKEN", "WORKSPACE", "WORKSPACE_ID")]


def _token(workspace: str | None) -> str:
    def part(obj):
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")

    claims = {"nonce": secrets.token_hex(6)}
    if workspace:
        claims["workspaceID"] = workspace
    return f"{part({'alg': 'none'})}.{part(claims)}.fake{secrets.token_hex(8)}"


@pytest.fixture
def machine(monkeypatch):
    """Clean slot env + a recorder standing in for the machine .env."""
    for k in KEYS:
        monkeypatch.delenv(k, raising=False)
    written: list[dict] = []
    recorder = lambda values: written.append(values) or "C:/fake/.env"  # noqa: E731
    monkeypatch.setattr("config.paths.update_machine_env", recorder)
    monkeypatch.setattr("src.web.app.update_machine_env", recorder)
    return written


def _both(monkeypatch, a_ws: str, b_ws: str, name: str = "") -> None:
    monkeypatch.setenv("MULTILOGIN_AUTOMATION_TOKEN_A", _token(a_ws))
    monkeypatch.setenv("MULTILOGIN_AUTOMATION_TOKEN_B", _token(b_ws))
    if name:
        # A name is trusted only next to an id equal to the token's claim.
        monkeypatch.setenv("MULTILOGIN_WORKSPACE_A", name)
        monkeypatch.setenv("MULTILOGIN_WORKSPACE_B", name)
        monkeypatch.setenv("MULTILOGIN_WORKSPACE_ID_A", a_ws)
        monkeypatch.setenv("MULTILOGIN_WORKSPACE_ID_B", b_ws)


def test_the_same_workspace_in_both_slots_is_found_from_the_tokens(machine, monkeypatch):
    _both(monkeypatch, "ws-kld", "ws-kld")
    assert mlx_slots.duplicate()["workspace_id"] == "ws-kld"


def test_two_different_workspaces_are_left_alone(machine, monkeypatch):
    _both(monkeypatch, "ws-inhouse", "ws-kld")
    assert mlx_slots.duplicate() is None
    assert mlx_slots.repair(LABELS) == {"repaired": False, "cleared": [], "kept": "", "message": ""}
    assert machine == []


def test_an_unreadable_token_is_never_reported_as_a_duplicate(machine, monkeypatch):
    # No workspace in either token and nothing remembered: nothing to compare.
    _both(monkeypatch, "", "")
    assert mlx_slots.duplicate() is None
    monkeypatch.setenv("MULTILOGIN_AUTOMATION_TOKEN_A", "opaque-token")
    monkeypatch.setenv("MULTILOGIN_AUTOMATION_TOKEN_B", "opaque-token-2")
    assert mlx_slots.repair(LABELS)["repaired"] is False


def test_a_single_connected_slot_is_not_a_conflict(machine, monkeypatch):
    monkeypatch.setenv("MULTILOGIN_AUTOMATION_TOKEN_B", _token("ws-kld"))
    assert mlx_slots.duplicate() is None


def test_repair_keeps_the_slot_the_workspace_name_belongs_to(machine, monkeypatch):
    _both(monkeypatch, "ws-kld", "ws-kld", name="KLD Media")
    out = mlx_slots.repair(LABELS)
    assert out["repaired"] and out["kept"] == "B" and out["cleared"] == ["A"]
    assert "Inhouse" in out["message"] and "disconnected" in out["message"]
    # Only the wrong slot's three keys were blanked.
    assert machine == [{"MULTILOGIN_AUTOMATION_TOKEN_A": "", "MULTILOGIN_WORKSPACE_A": "",
                        "MULTILOGIN_WORKSPACE_ID_A": ""}]


def test_repair_disconnects_both_when_the_name_settles_nothing(machine, monkeypatch):
    _both(monkeypatch, "ws-x", "ws-x", name="Some Workspace")
    out = mlx_slots.repair(LABELS)
    assert out["repaired"] and out["kept"] == "" and out["cleared"] == ["A", "B"]
    assert machine == [dict.fromkeys(KEYS, "")]   # ACL-3591: one write, all or nothing
    assert "unclear" in out["message"]


def test_remembered_id_is_used_when_the_token_does_not_carry_one(machine, monkeypatch):
    monkeypatch.setenv("MULTILOGIN_AUTOMATION_TOKEN_A", "opaque-1")
    monkeypatch.setenv("MULTILOGIN_AUTOMATION_TOKEN_B", "opaque-2")
    monkeypatch.setenv("MULTILOGIN_WORKSPACE_ID_A", "WS-KLD")
    monkeypatch.setenv("MULTILOGIN_WORKSPACE_ID_B", "ws-kld")
    assert mlx_slots.duplicate()["workspace_id"] == "ws-kld"


def test_repair_ignores_the_remembered_id_fallback(machine, monkeypatch):
    # Opaque tokens + equal remembered ids: good enough for the save guard,
    # never enough to wipe a connection.
    monkeypatch.setenv("MULTILOGIN_AUTOMATION_TOKEN_A", "opaque-1")
    monkeypatch.setenv("MULTILOGIN_AUTOMATION_TOKEN_B", "opaque-2")
    monkeypatch.setenv("MULTILOGIN_WORKSPACE_ID_A", "ws-kld")
    monkeypatch.setenv("MULTILOGIN_WORKSPACE_ID_B", "ws-kld")
    assert mlx_slots.duplicate() is not None
    assert mlx_slots.repair(LABELS)["repaired"] is False
    assert machine == []


def test_a_stale_name_disconnects_both_slots(machine, monkeypatch):
    # Slot B's token is the KLD one, but the name "KLD Media" was written by an
    # older sign-in (its id is not the token's workspace): not trusted.
    _both(monkeypatch, "ws-kld", "ws-kld")
    monkeypatch.setenv("MULTILOGIN_WORKSPACE_B", "KLD Media")
    monkeypatch.setenv("MULTILOGIN_WORKSPACE_ID_B", "ws-older")
    out = mlx_slots.repair(LABELS)
    assert out["repaired"] and out["kept"] == "" and out["cleared"] == ["A", "B"]


def _jwt_with_payload(raw: bytes) -> str:
    return "a." + base64.urlsafe_b64encode(raw).decode().rstrip("=") + ".c"


@pytest.mark.parametrize("bad", [
    "a.!!!notbase64.c",
    "a.\u00e9\u00e9.c",
    _jwt_with_payload(b'["workspaceID", "x"]'),
    "only-one-part",
    "x",
])
def test_malformed_tokens_never_make_a_duplicate(machine, monkeypatch, bad):
    monkeypatch.setenv("MULTILOGIN_AUTOMATION_TOKEN_A", bad)
    monkeypatch.setenv("MULTILOGIN_AUTOMATION_TOKEN_B", bad)
    assert mlx_slots.token_workspace(bad) == ""
    assert mlx_slots.duplicate(claims_only=True) is None
    assert mlx_slots.duplicate() is None
    assert mlx_slots.repair(LABELS)["repaired"] is False


def test_disconnect_blanks_the_slot_and_the_process_environment(machine, monkeypatch):
    _both(monkeypatch, "ws-inhouse", "ws-kld", name="x")
    mlx_slots.disconnect("a")
    assert not mlx_slots.has_token("A") and mlx_slots.has_token("B")
    assert os.environ.get("MULTILOGIN_WORKSPACE_A") is None
    with pytest.raises(ValueError):
        mlx_slots.disconnect("C")


# ── HTTP ────────────────────────────────────────────────────────────────────

def _call(method: str, path: str, body: dict | None = None):
    async def run():
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            r = await client.request(method, path, content=json.dumps(body or {}),
                                     headers={"Content-Type": "application/json"})
            return r.status_code, r.json()

    return asyncio.run(run())


def test_repair_endpoint_fixes_the_state_and_says_what_it_did(machine, monkeypatch):
    _both(monkeypatch, "ws-kld", "ws-kld", name="KLD")
    code, body = _call("POST", "/multilogin-slots-repair")
    assert code == 200 and body["ok"] and body["repaired"] and body["cleared"] == ["A"]
    # Idempotent: the page may call it on every load.
    code, again = _call("POST", "/multilogin-slots-repair")
    assert again["repaired"] is False


def test_logout_endpoint_disconnects_one_slot(machine, monkeypatch):
    _both(monkeypatch, "ws-inhouse", "ws-kld")
    code, body = _call("POST", "/multilogin-logout", {"instance": "A"})
    assert code == 200 and body == {"ok": True, "instance": "A"}
    assert not mlx_slots.has_token("A") and mlx_slots.has_token("B")


def _work(monkeypatch, busy=None, kept=None, closed=None, close_result=None):
    """Fake per-slot work: busy/kept are {slot: [...]}; closed records closed windows."""
    busy, kept = busy or {}, kept or {}
    monkeypatch.setattr("src.web.publish_jobs.slot_work",
                        lambda slot: (list(busy.get(slot, [])), list(kept.get(slot, []))))
    monkeypatch.setattr("src.web.warm_api.running_labels", lambda: [])

    def close(label):
        if closed is not None:
            closed.append(label)
        return close_result or {"ok": True}

    monkeypatch.setattr("src.web.publish_jobs.close_kept_window", close)


def test_repair_waits_while_work_is_running(machine, monkeypatch):
    _both(monkeypatch, "ws-kld", "ws-kld", name="KLD")
    _work(monkeypatch, busy={"A": ["UL1 (publish)"]})
    code, body = _call("POST", "/multilogin-slots-repair")
    assert code == 200 and body["ok"] and body["repaired"] is False and body["deferred"] is True
    assert "fixed when the running jobs finish" in body["message"]
    assert mlx_slots.has_token("A") and mlx_slots.has_token("B") and machine == []


def test_repair_ignores_work_on_the_slot_it_keeps(machine, monkeypatch):
    _both(monkeypatch, "ws-kld", "ws-kld", name="KLD")
    _work(monkeypatch, busy={"B": ["KLD1 (publish)"]})
    _, body = _call("POST", "/multilogin-slots-repair")
    assert body["repaired"] and body["cleared"] == ["A"]


def test_repair_with_busy_work_but_no_conflict_is_a_plain_no_op(machine, monkeypatch):
    _both(monkeypatch, "ws-inhouse", "ws-kld")
    _work(monkeypatch, busy={"A": ["UL1 (publish)"], "B": ["KLD1 (publish)"]})
    _, body = _call("POST", "/multilogin-slots-repair")
    assert body["repaired"] is False and not body.get("deferred")


def test_logout_closes_kept_windows_of_that_slot_then_disconnects(machine, monkeypatch):
    _both(monkeypatch, "ws-inhouse", "ws-kld")
    closed: list[str] = []
    _work(monkeypatch, kept={"B": ["KLD1", "KLD2"], "A": ["UL1"]}, closed=closed)
    code, body = _call("POST", "/multilogin-logout", {"instance": "B"})
    assert code == 200 and body == {"ok": True, "instance": "B"}
    assert closed == ["KLD1", "KLD2"]
    assert not mlx_slots.has_token("B") and mlx_slots.has_token("A")


def test_logout_says_which_window_could_not_be_closed(machine, monkeypatch):
    _both(monkeypatch, "ws-inhouse", "ws-kld")
    _work(monkeypatch, kept={"B": ["KLD1"]},
          close_result={"ok": False, "code": "failed", "error": "Multilogin did not answer"})
    code, body = _call("POST", "/multilogin-logout", {"instance": "B"})
    assert code == 409 and "KLD1" in body["error"] and "Multilogin did not answer" in body["error"]
    assert mlx_slots.has_token("B")


def test_logout_ignores_work_on_the_other_slot(machine, monkeypatch):
    _both(monkeypatch, "ws-inhouse", "ws-kld")
    _work(monkeypatch, busy={"A": ["UL1 (publish)"]}, kept={"A": ["UL2"]})
    code, body = _call("POST", "/multilogin-logout", {"instance": "B"})
    assert code == 200 and body["ok"]
    assert not mlx_slots.has_token("B") and mlx_slots.has_token("A")


def test_logout_needs_a_slot(machine):
    code, body = _call("POST", "/multilogin-logout", {})
    assert code == 400 and not body["ok"]


def test_logout_waits_for_running_work_on_that_slot_and_names_it(machine, monkeypatch):
    _both(monkeypatch, "ws-inhouse", "ws-kld")
    _work(monkeypatch, busy={"B": ["KLD1 (publish)", "KLD2 (Check with Meta)"]})
    code, body = _call("POST", "/multilogin-logout", {"instance": "B"})
    assert code == 409 and "KLD1 (publish)" in body["error"] and "KLD2 (Check with Meta)" in body["error"]
    assert mlx_slots.has_token("B")


def test_a_pasted_token_for_the_other_slots_workspace_is_refused(machine, monkeypatch):
    monkeypatch.setenv("MULTILOGIN_AUTOMATION_TOKEN_B", _token("ws-kld"))
    code, body = _call("POST", "/multilogin-save-token", {"token": _token("ws-kld"), "instance": "A"})
    assert not body["ok"] and "KLD" in body["error"] and "nothing was saved" in body["error"]
    assert machine == []


def test_a_pasted_token_for_a_new_workspace_is_saved(machine, monkeypatch):
    monkeypatch.setattr("src.web.app.update_machine_env", lambda v: machine.append(v) or "C:/fake/.env")
    monkeypatch.setenv("MULTILOGIN_AUTOMATION_TOKEN_B", _token("ws-kld"))
    code, body = _call("POST", "/multilogin-save-token", {"token": _token("ws-inhouse"), "instance": "A"})
    assert body["ok"] and len(machine) == 1


def test_save_token_writes_the_id_from_the_claim_and_drops_a_stale_name(machine, monkeypatch):
    monkeypatch.setenv("MULTILOGIN_WORKSPACE_A", "Old Name")
    monkeypatch.setenv("MULTILOGIN_WORKSPACE_ID_A", "ws-old")
    token = _token("WS-New")
    _, body = _call("POST", "/multilogin-save-token", {"token": token, "instance": "A"})
    assert body["ok"]
    assert machine == [{"MULTILOGIN_AUTOMATION_TOKEN_A": token, "MULTILOGIN_WORKSPACE_ID_A": "ws-new",
                        "MULTILOGIN_WORKSPACE_A": ""}]


def test_save_token_without_a_claim_blanks_name_and_id(machine, monkeypatch):
    monkeypatch.setenv("MULTILOGIN_WORKSPACE_A", "Old Name")
    monkeypatch.setenv("MULTILOGIN_WORKSPACE_ID_A", "ws-old")
    _, body = _call("POST", "/multilogin-save-token", {"token": "opaque", "instance": "A"})
    assert body["ok"]
    assert machine[0]["MULTILOGIN_WORKSPACE_ID_A"] == "" and machine[0]["MULTILOGIN_WORKSPACE_A"] == ""


class _Signed:
    ok = True
    needs_choice = False
    token_error = ""
    workspaces: list = []
    bearer = "bearer-secret-value"
    workspace_name = "KLD Media"

    def __init__(self, token: str, workspace_id: str):
        self.automation_token = token
        self.workspace_id = workspace_id


def test_signin_for_the_other_slots_workspace_is_refused(machine, monkeypatch):
    monkeypatch.setenv("MULTILOGIN_AUTOMATION_TOKEN_B", _token("ws-kld"))
    signed = _Signed(_token("ws-kld"), "ws-kld")
    monkeypatch.setattr("src.web.multilogin_auth.sign_in", lambda *a, **k: signed)
    code, body = _call("POST", "/multilogin-signin",
                       {"email": "a@example.com", "password": "pw-not-real", "instance": "A"})
    assert not body["ok"] and "nothing was saved" in body["error"] and "KLD" in body["error"]
    assert machine == []


def test_no_token_value_appears_in_any_response(machine, monkeypatch):
    ta, tb = _token("ws-kld"), _token("ws-kld")
    pasted = _token("ws-kld")
    seen = []
    monkeypatch.setenv("MULTILOGIN_AUTOMATION_TOKEN_A", ta)
    monkeypatch.setenv("MULTILOGIN_AUTOMATION_TOKEN_B", tb)
    seen.append(json.dumps(_call("POST", "/multilogin-save-token", {"token": pasted, "instance": "A"})[1]))
    seen.append(json.dumps(_call("POST", "/multilogin-slots-repair", {})[1]))
    monkeypatch.setenv("MULTILOGIN_AUTOMATION_TOKEN_A", ta)
    monkeypatch.setenv("MULTILOGIN_AUTOMATION_TOKEN_B", tb)
    seen.append(json.dumps(_call("POST", "/multilogin-logout", {"instance": "B"})[1]))
    monkeypatch.setenv("MULTILOGIN_AUTOMATION_TOKEN_A", ta)
    monkeypatch.setenv("MULTILOGIN_AUTOMATION_TOKEN_B", tb)
    _work(monkeypatch, busy={"A": ["UL1 (publish)"]})
    seen.append(json.dumps(_call("POST", "/multilogin-slots-repair", {})[1]))
    seen.append(json.dumps(_call("POST", "/multilogin-logout", {"instance": "A"})[1]))
    for token in (ta, tb, pasted):
        for text in seen:
            assert token not in text and token.split(".")[2] not in text


def test_repair_and_logout_wait_for_warm_ups_on_that_slot(machine, monkeypatch):
    _both(monkeypatch, "ws-kld", "ws-kld", name="KLD")
    _work(monkeypatch)
    monkeypatch.setattr("src.web.warm_api.running_labels", lambda: ["UL1", "KLD1"])
    monkeypatch.setattr("src.fb_api.mlx_session.instance_of",
                        lambda label: {"UL1": "A", "KLD1": "B"}.get(label, ""))
    _, body = _call("POST", "/multilogin-slots-repair")
    assert body["deferred"] is True and machine == []
    code, out = _call("POST", "/multilogin-logout", {"instance": "A"})
    assert code == 409 and "UL1 (profile warm-up)" in out["error"] and "KLD1" not in out["error"]
    assert machine == []


def test_slot_work_counts_only_that_slots_jobs_and_windows(monkeypatch):
    from src.web import publish_jobs

    jobs = {
        "j1": {"account_label": "UL1", "status": "running", "dry_run": False},
        "j2": {"account_label": "KLD1", "status": "queued", "dry_run": True},
        "j3": {"account_label": "KLD2", "status": "done", "dry_run": False},
    }
    monkeypatch.setattr(publish_jobs, "_jobs", jobs)
    monkeypatch.setattr(publish_jobs._slots, "kept_labels", lambda: ["UL9", "KLD3"])
    slots = {"UL1": "A", "UL9": "A", "KLD1": "B", "KLD2": "B", "KLD3": "B"}
    monkeypatch.setattr("src.fb_api.mlx_session.instance_of", lambda label: slots.get(label, ""))
    assert publish_jobs.slot_work("B") == (["KLD1 (Check with Meta)"], ["KLD3"])
    assert publish_jobs.slot_work("A") == (["UL1 (publish)"], ["UL9"])


def test_running_labels_lists_unfinished_warm_ups(monkeypatch):
    from src.web import warm_api

    monkeypatch.setattr(warm_api, "_JOBS", {"x": {"state": "running", "results": {
        "UL1": {"state": "waiting"}, "UL2": {"state": "ok"}}}})
    monkeypatch.setattr(warm_api, "_AUTO_QUEUE", ["KLD1"])
    monkeypatch.setattr(warm_api, "_AUTO", {"KLD2": {"status": "opening"}, "KLD3": {"status": "done"}})
    assert warm_api.running_labels() == ["KLD1", "KLD2", "UL1"]


def test_automatic_warm_ups_count_as_running_work(monkeypatch):
    from src.web import warm_api

    monkeypatch.setattr(warm_api, "_AUTO_QUEUE", [])
    monkeypatch.setattr(warm_api, "_JOBS", {})
    monkeypatch.setattr(warm_api, "_AUTO_RUNNING", [0])
    assert warm_api.running_job_count() == 0
    warm_api._AUTO_QUEUE.append("UL1")
    assert warm_api.running_job_count() == 1
    warm_api._AUTO_QUEUE.clear()
    warm_api._AUTO_RUNNING[0] = 1
    assert warm_api.running_job_count() == 1


def test_a_deferred_note_is_retried_from_the_60s_tick_and_cleared_one_slot_is_not_enough():
    html = (ROOT / "src" / "web" / "templates" / "report.html").read_text(encoding="utf-8")
    tick = html[html.index("function aclMlxExpiryRefresh()"):]
    tick = tick[:tick.index("function aclMlxExpiryBoot")]
    assert "AMAP_ML_NOTE_WARN" in tick and "amapMlRepair()" in tick
    assert "setInterval(aclMlxExpiryRefresh, 60000)" in html
    # Sign-in clears the note only through the both-slots check.
    assert "amapMlNoteClearIfConnected();" in html
    assert "['A', 'B'].every(" in html

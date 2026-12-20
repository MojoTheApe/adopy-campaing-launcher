"""ACL-3173 Task 2: a profile with a buyer is refused at every chokepoint (lease, starts, callers)."""
from __future__ import annotations

from uuid import NAMESPACE_URL, uuid5

from datetime import timedelta
from types import SimpleNamespace
import threading

import pytest

from src.fb_ads_rpa import profile_lease
from src.fb_ads_rpa.profile_lease import ProfileLeaseError
from src.web import buyer_holds as bh
from tests.test_acl2268_auto_warm import api, rig, run_queue, ensure  # noqa: F401  (fixtures)

PID = "550e8400-e29b-41d4-a716-446655440000"          # the Acc profile of the auto-warm rig
OTHER = str(uuid5(NAMESPACE_URL, "acl3173-test-other"))


def hold(pid=PID, **kw):
    h = bh.new_hold(profile_key=pid, account=kw.pop("account", "Acc"), email="buyer@example.com",
                    role="buyer", **kw)
    with profile_lease.profile_lock(pid), bh.bypass():
        bh.put(h)
    return h


def unhold(pid=PID):
    with bh.bypass(), profile_lease.profile_lock(pid):
        bh.delete(pid)


def skips():
    return [r.get("what") for r in bh.audit_lines() if r.get("event") == "skip"]


def in_thread(fn):
    out = []

    def run():
        try:
            out.append(fn())
        except BaseException as exc:  # noqa: BLE001
            out.append(exc)

    t = threading.Thread(target=run, name="worker-x")
    t.start()
    t.join(10)
    return out[0]


def test_outer_lease_acquire_refuses_held_profile_and_releases_the_file_lock():
    hold()
    lease = profile_lease.profile_lock(PID)
    err = in_thread(lambda: lease.acquire(blocking=False))
    assert isinstance(err, bh.ProfileHeld) and isinstance(err, ProfileLeaseError)
    assert "buyer buyer" in str(err) and skips() == ["worker-x"]
    assert lease.depth == 0 and lease._file_hold is None
    unhold()
    assert in_thread(lambda: (lease.acquire(blocking=False), lease.release())[0]) is True


def test_reentrant_acquire_not_rechecked():
    lease = profile_lease.profile_lock(PID)
    with lease:
        bh.put(bh.new_hold(profile_key=PID, account="Acc", email="b@example.com", role="buyer"))
        with lease:                                    # a running job is never stopped mid-way
            assert lease.depth == 2
    assert skips() == []


def test_bypass_allows_take_path_only_in_its_thread():
    hold()
    lease = profile_lease.profile_lock(PID)
    with bh.bypass():
        assert lease.acquire(blocking=False) is True
        lease.release()
        assert isinstance(in_thread(lambda: lease.acquire(blocking=False)), bh.ProfileHeld)


def test_other_profiles_unaffected_and_desktop_creates_nothing(tmp_path):
    lease = profile_lease.profile_lock(OTHER)
    with lease:
        pass
    assert not bh.root().exists()                      # no holds folder: nothing created, nothing changes
    hold()
    with profile_lease.profile_lock(OTHER):
        pass


def test_expired_hold_still_blocks_lease(monkeypatch):
    hold()
    later = bh.now() + timedelta(hours=9)
    monkeypatch.setattr(bh, "now", lambda: later)
    with pytest.raises(bh.ProfileHeld):
        with profile_lease.profile_lock(PID):
            pass


def test_launcher_start_refuses_held_profile_without_any_request(monkeypatch):
    from src.meta_campaign_agent import multilogin_launcher as ml
    from src.meta_campaign_agent.multilogin_config import MultiloginInstanceConfig

    calls = []
    monkeypatch.setattr(ml.requests, "get", lambda *a, **k: calls.append(a))
    launcher = ml.MultiloginLauncher(MultiloginInstanceConfig("A", "tok", "http://127.0.0.1:1/api/v2"))
    launcher._resolve_folder_id = lambda pid: calls.append(("folder", pid)) or "F"
    hold()
    with pytest.raises(bh.ProfileHeld):
        launcher.start_profile("F", PID.upper())
    assert calls == [] and skips() == ["multilogin start"]


@pytest.mark.parametrize("cls,what", [("PlaywrightProfileProvider", "playwright profile start"),
                                      ("MultiloginDirectCDPProvider", "direct start")])
def test_other_start_paths_refuse_held_profile(cls, what):
    from src.fb_ads_rpa import browser

    provider = getattr(browser, cls).__new__(getattr(browser, cls))
    hold()
    with pytest.raises(bh.ProfileHeld):
        provider.open(SimpleNamespace(profile_id=PID, folder_id="F", multilogin_instance="A"), "Acc")
    assert skips() == [what]


def test_dolphin_start_refuses_held_profile(monkeypatch):
    from src.fb_ads_rpa import browser

    key = profile_lease.physical_profile_key("42", provider="dolphin")
    hold(key)
    provider = browser.DolphinBrowserProvider.__new__(browser.DolphinBrowserProvider)
    with pytest.raises(bh.ProfileHeld):
        provider.open(SimpleNamespace(profile_id="42"), "Acc")


def test_publish_start_refused_up_front_no_job(monkeypatch):
    from src.web import publish_jobs as pj

    monkeypatch.setattr(pj, "use_rpa_publish", lambda: True)
    monkeypatch.setattr(pj, "profile_key_for", lambda label: PID)
    hold()
    before = dict(pj._jobs)
    with pytest.raises(bh.ProfileHeld):
        pj.start_job("Acc", "US", [{"name": "c1"}])
    assert pj._jobs == before and skips() == ["publish start"]


def test_publish_start_unresolved_label_is_left_to_the_old_check(monkeypatch):
    from src.web import publish_jobs as pj

    def unresolved(label):
        raise ProfileLeaseError("not in the map")

    monkeypatch.setattr(pj, "profile_key_for", unresolved)
    pj._refuse_held_account("Nobody")                  # no new refusal here


def test_publish_route_answers_409_held(monkeypatch):
    from fastapi.testclient import TestClient

    from src.web import app as web_app

    def refuse(*a, **k):
        raise bh.ProfileHeld(bh.new_hold(profile_key=PID, account="Acc", email="buyer@example.com", role="buyer"))

    monkeypatch.setattr(web_app, "_parse_build_upload_form", lambda form: ("US", "Acc", [{"name": "c1"}]))
    for name in ("_multi_adset_refusal", "_instant_form_refusal", "_api_only_fields_refusal"):
        monkeypatch.setattr(web_app, name, lambda slots: None)
    monkeypatch.setattr(web_app, "_mlx_batch_refusal", lambda form, label: None)
    monkeypatch.setattr(web_app, "known_request_job", lambda rid: "")
    monkeypatch.setattr(web_app, "start_job", refuse)
    client = TestClient(web_app.app, base_url="http://127.0.0.1")   # in-process only, no socket
    res = client.post("/publish-jobs", data={"user_confirmed": "1", "country": "US"},
                      headers={"Origin": "http://127.0.0.1"})
    assert res.status_code == 409, res.text
    assert res.json()["code"] == "held" and "buyer buyer" in res.json()["error"]


def test_requeued_publish_ends_with_the_hold_text(monkeypatch):
    from src.web import publish_jobs as pj

    h = hold()
    ended = []
    monkeypatch.setattr(pj, "_fatal", lambda job_id, msg, exc=None: ended.append((job_id, msg, type(exc))))

    def inner(job_id, slots, **kw):
        profile_lease.profile_lock(PID).acquire()      # the restart reaches the lease

    monkeypatch.setattr(pj, "_run_job_inner", inner)
    pj._run_job("j-held", [], account_label="Acc")
    assert ended == [("j-held", h.message(), bh.ProfileHeld)]


def test_background_read_skipped_and_visible():
    from src.fb_ads_rpa.operations import serialized_browser

    called = []

    @serialized_browser(reading=True, on_lease_error=lambda exc, *a, **k: ("refused", str(exc)))
    def read(profile):
        called.append(profile)
        return "read"

    hold()
    state, text = in_thread(lambda: read(PID))
    assert state == "refused" and "buyer buyer" in text and called == []
    assert skips() == ["worker-x"]


def test_spend_reading_of_held_profile_is_failed_with_code_held():
    from src.analysis_agent import account_spend

    h = hold()
    out = account_spend._spend_lease_error(bh.ProfileHeld(h), "Acc", "2026-01-01")
    assert out.state == "failed" and out.error_code == "held" and out.error == h.message()
    other = account_spend._spend_lease_error(ProfileLeaseError("busy"), "Acc", "2026-01-01")
    assert other.error_code == ""


def test_warm_auto_open_skipped_with_reason_held(api):
    hold()
    ensure()
    run_queue()
    assert warm_api_state()["Acc"]["code"] == "held"
    assert api.timers == []                           # no retry is scheduled
    assert any(w for w in skips())


def warm_api_state():
    from src.web import warm_api

    return warm_api._AUTO


def test_warm_lease_code_is_held_only_for_a_buyer_hold():
    from src.fb_api import warm

    h = hold()
    assert warm._lease_code(bh.ProfileHeld(h)) == "held"
    assert warm._lease_code(ProfileLeaseError("busy")) == "profile_lease"


def test_refresh_tick_skips_a_held_account_quietly(monkeypatch):
    from src.analysis_agent import account_refresh, account_spend

    monkeypatch.setattr(account_spend, "_profile_key", lambda account, *a, **k: PID)
    assert account_refresh._profile_held("Acc") is False
    hold()
    assert account_refresh._profile_held("Acc") is True
    assert skips() == []                              # a quiet check, not a refused operation


# ── review gaps (pr-test-analyzer) ──

def test_prepare_connection_of_held_account_is_409_held(api):
    from src.web import warm_api

    h = hold()
    body, code = warm_api.prepare_connection("Acc")
    assert code == 409 and body["code"] == "held" and body["error"] == h.message()


def test_api_read_session_and_campaign_command_refused_with_the_hold_text(monkeypatch):
    from src.analysis_agent import account_spend_api as api_read

    h = hold()
    with pytest.raises(api_read.ApiReadError) as err:
        with api_read._warm_session("Acc", "act_1", PID, PID, commands=True):
            pass
    assert err.value.code == "held" and str(err.value) == h.message()
    text, code = api_read._failure("Acc", err.value)                 # what a Rules command shows
    assert code == "held" and "buyer buyer" in text and "busy" not in text
    assert skips()


def test_refresh_execution_slot_is_not_taken_for_a_held_account(monkeypatch):
    from src.analysis_agent import account_refresh, account_spend

    monkeypatch.setattr(account_spend, "_lock_for", lambda account: profile_lease.profile_lock(PID))
    monkeypatch.setattr(account_spend, "_profile_key", lambda account, *a, **k: PID)
    hold()
    with account_refresh.RefreshQueue._execution_available(None, "Acc") as ok:
        assert ok is False
    assert profile_lease.profile_lock(PID).depth == 0


def test_remote_held_answer_without_a_hold_file_is_not_called_busy():
    from src.web.profile_slots import RemoteSlots

    rem = RemoteSlots("http://127.0.0.1:1", "t", "h", start_thread=False,
                      post=lambda path, body: (202, {"granted": False, "reason": "held", "final": True}))
    with pytest.raises(ProfileLeaseError) as err:
        rem.acquire("j", PID)
    assert "with a buyer" in str(err.value) and "busy" not in str(err.value) and "again" in str(err.value)

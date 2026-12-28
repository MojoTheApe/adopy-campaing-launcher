"""Synthetic Web execution fence. No remote provider or credentials."""
from __future__ import annotations

from uuid import NAMESPACE_URL, uuid5

import pytest

from src.web import operational_auth as auth, profile_ownership as ownership
from src.web import web_child, user_accounts, buyer_holds


PID = str(uuid5(NAMESPACE_URL, "acl3375-synthetic-profile"))
GRANT = auth.Grant("buyer@example.test", "buyer", "synthetic account", "buyer@example.test",
                   "a" * 64, "900", PID, "folder", "A")


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setenv("ACL_PROFILE_COORDINATION", "1")
    monkeypatch.setenv("ACL_PROFILE_SERVER_ID", "fixture")
    monkeypatch.setenv("ACL_PROFILE_COORDINATOR_KEY", "synthetic-capability")
    monkeypatch.setattr(web_child, "is_web_child", lambda: True)
    monkeypatch.setattr(auth, "_named_key", lambda: (GRANT.actor, "synthetic-identity"))
    monkeypatch.setattr(auth, "account", lambda *args, **kwargs: GRANT)
    monkeypatch.setattr("src.fb_ads_rpa.profile_lease.require_profile_lease", lambda key: None)
    state = {"phase": "owned", "owner": "server:fixture", "epoch": 1}
    calls = []

    def transport(method, url, headers, body):
        import json
        assert headers["X-ACL-Profile-Coordinator"] == "synthetic-capability"
        request = json.loads(body)
        calls.append(request)
        if request["operation"] == "device":
            return 200, {}, {"state": None}  # manual pilot, no enrolled agent
        if request["operation"] == "inspect":
            return 200, {}, dict(state)
        if request["operation"] == "check":
            allowed = state["phase"] == "owned" and state["owner"] == request["owner"] and (
                state["epoch"] == request["epoch"])
            return (200 if allowed else 409), {}, dict(state)
        if request["operation"] == "renew":
            import time
            state["expires_at"] = int(time.time() * 1000) + 8 * 60 * 60 * 1000
            return 200, {}, dict(state)
        raise AssertionError(request)

    monkeypatch.setattr(user_accounts, "_urllib_http", transport)
    return state, calls


def test_same_operation_cannot_adopt_epoch_granted_after_handoff(server):
    state, calls = server
    with auth.job_grant(GRANT):
        auth.verify_actual_profile(PID, "folder", "A")
        assert ownership.authorize(GRANT).epoch == 1
        state.update(phase="owned", owner="server:fixture", epoch=5)
        with pytest.raises(auth.Denied):
            auth.verify_provider_account("act_900")
    with auth.job_grant(GRANT):
        auth.verify_actual_profile(PID, "folder", "A")
        assert ownership.authorize(GRANT).epoch == 5
    assert [call["epoch"] for call in calls if call["operation"] == "check"] == [1, 1, 1, 5, 5]


def test_local_owner_network_loss_and_missing_grant_fail_closed(server, monkeypatch):
    state, calls = server
    with auth.job_grant(GRANT):
        auth.verify_provider_account("900")
        state.update(owner="device:fixture", epoch=3)
        with pytest.raises(auth.Denied):
            auth.verify_provider_account("900")
    with pytest.raises(auth.Denied):
        ownership.check_profile(PID)
    def down(*args):
        raise OSError("synthetic network offline")
    monkeypatch.setattr(user_accounts, "_urllib_http", down)
    with auth.job_grant(GRANT), pytest.raises(auth.Denied) as failed:
        auth.verify_actual_profile(PID, "folder", "A")
    assert failed.value.status == 503


def test_no_automatic_recovery_or_bootstrap_on_uncertain_state(server, monkeypatch):
    state, calls = server
    for phase in ("expired", "closing", "binding_changed", "uninitialized"):
        state.update(phase=phase)
        monkeypatch.setattr(ownership, "_closed_here", lambda grant: False)
        with auth.job_grant(GRANT), pytest.raises(auth.Denied):
            auth.verify_actual_profile(PID, "folder", "A")
    assert all(call["operation"] == "inspect" for call in calls)


def test_profile_lease_and_actual_dispatch_share_fence(server, monkeypatch):
    state, calls = server
    monkeypatch.setattr(buyer_holds, "get", lambda key: None)
    with auth.job_grant(GRANT):
        buyer_holds.check(PID)
        state.update(phase="closing", epoch=2)
        with pytest.raises(auth.Denied):
            auth.verify_actual_profile(PID, "folder", "A")


def test_desktop_and_legacy_mode_have_no_network_dependency(server, monkeypatch):
    _, calls = server
    monkeypatch.delenv("ACL_PROFILE_COORDINATION")
    with auth.job_grant(GRANT):
        auth.verify_actual_profile(PID, "folder", "A")
    monkeypatch.setenv("ACL_PROFILE_COORDINATION", "1")
    monkeypatch.setattr(web_child, "is_web_child", lambda: False)
    with auth.job_grant(None):
        auth.verify_actual_profile(PID, "folder", "A")
    assert calls == []

def test_confirmed_return_receipt_required_for_local_hold_cleanup(server):
    from src.fb_ads_rpa.profile_lease import profile_lock

    state, calls = server
    with buyer_holds.bypass(), profile_lock(PID):
        buyer_holds.put(buyer_holds.new_hold(profile_key=PID, account="synthetic account",
                                         email=GRANT.owner, role="buyer"))
    state.update(owner="device:fixture", epoch=3)
    with pytest.raises(auth.Denied):
        ownership.release_returned_hold(GRANT, 3)
    assert buyer_holds.get(PID) is not None
    state.update(owner="server:fixture", epoch=5)
    with pytest.raises(auth.Denied):
        ownership.release_returned_hold(GRANT, 3)
    assert buyer_holds.get(PID) is not None
    assert ownership.release_returned_hold(GRANT, 5)
    assert buyer_holds.get(PID) is None

def test_renew_current_epoch_only_while_still_owned(server):
    import time

    state, calls = server
    state["expires_at"] = int(time.time() * 1000) + 5000
    with auth.job_grant(GRANT):
        auth.verify_actual_profile(PID, "folder", "A")
        assert [call["operation"] for call in calls] == ["inspect", "check", "renew"]
        state.update(phase="expired")
        with pytest.raises(auth.Denied):
            auth.verify_provider_account("900")
    assert [call["operation"] for call in calls].count("renew") == 1

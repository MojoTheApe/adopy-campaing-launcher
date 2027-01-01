"""ACL-3639: folder and slot come from the profile's data on this computer; a slot is never guessed.

The Hub is the double of ACL-3603, Multilogin is never called: profile data is a temporary folder."""
from __future__ import annotations

import base64
import json
import logging
from types import SimpleNamespace

import pytest

from src.meta_campaign_agent import multilogin_launcher as launcher
from src.web import app as web, mlx_slots, operational_auth as auth, user_accounts as ua
from tests.test_acl3369_operational_auth import ACCOUNT, client_call, scoped  # noqa: F401
from tests.test_acl3603_accounts_follow_the_person import A, computer, hub, sign_in  # noqa: F401

PROFILE = "11111111-2222-3333-4444-555555555555"
FOLDER = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
WORKSPACES = {"A": "00000000-aaaa-0000-0000-000000000001", "B": "00000000-bbbb-0000-0000-000000000002"}


def _token(workspace):
    payload = base64.urlsafe_b64encode(json.dumps({"workspaceID": workspace}).encode()).decode().rstrip("=")
    return f"h.{payload}.s"


@pytest.fixture
def mlx(tmp_path, monkeypatch):
    """Both slots signed in; `mlx(slot)` puts the profile's data into that slot's workspace."""
    home = tmp_path / "mlx"
    monkeypatch.setenv("MLX_HOME", str(home))
    for slot, workspace in WORKSPACES.items():
        monkeypatch.setenv(f"MULTILOGIN_AUTOMATION_TOKEN_{slot}", _token(workspace))

    def put(slot, profile=PROFILE):
        (home / "profiles" / WORKSPACES.get(slot, slot) / FOLDER / profile).mkdir(parents=True)
    return put


def _binding(hub, name):
    row = hub.rows[A][name]
    return row["folder_id"], row["multilogin_instance"]


def test_a_profile_without_folder_gets_folder_and_slot_and_is_ready(hub, computer, mlx):
    computer()
    mlx("B")
    hub.give(A, "KLD_B1", profile_id=PROFILE, ad_account_id="act_7")
    sign_in(A)
    assert _binding(hub, "KLD_B1") == (FOLDER, "B")
    row = {**hub.rows[A]["KLD_B1"], "canonical_id": "7", "ready": True, "user_email": A, "assignment_ref": "1" * 64}
    assert auth._grant({"actor": {"email": A, "role": "buyer"}}, row).instance == "B"


@pytest.mark.parametrize("where", ["", "99999999-0000-0000-0000-000000000000"])
def test_what_cannot_be_confirmed_stays_empty(hub, computer, mlx, where):
    computer()
    if where:
        mlx(where)  # a workspace neither slot is signed in to
    known = "99999999-2222-3333-4444-555555555555"
    mlx("A", known)
    hub.give(A, "KLD_B1", profile_id=PROFILE, ad_account_id="act_7")
    hub.give(A, "Known", profile_id=known)
    sign_in(A)
    assert _binding(hub, "KLD_B1") == ("", "")
    assert _binding(hub, "Known") == (FOLDER, "A")


def test_data_that_appears_later_is_sent_at_the_next_sync(hub, computer, mlx):
    computer()
    hub.give(A, "KLD_B1", profile_id=PROFILE, ad_account_id="act_7")
    sign_in(A)
    assert _binding(hub, "KLD_B1") == ("", "")
    mlx("B")
    ua.sync()
    assert _binding(hub, "KLD_B1") == (FOLDER, "B")


def test_filled_values_are_never_replaced(hub, computer, mlx):
    computer()
    mlx("B")
    other = "99999999-2222-3333-4444-555555555555"
    mlx("B", other)
    hub.give(A, "Full", profile_id=PROFILE, folder_id="kept-folder", multilogin_instance="A")
    hub.give(A, "Contradicts", profile_id=other, multilogin_instance="A")
    empty = "88888888-2222-3333-4444-555555555555"
    mlx("A", empty)
    hub.give(A, "Empty", profile_id=empty, multilogin_instance="A")
    sign_in(A)
    assert _binding(hub, "Empty") == (FOLDER, "A")
    assert _binding(hub, "Full") == ("kept-folder", "A")
    assert _binding(hub, "Contradicts") == ("", "A")


def test_a_slot_b_profile_is_not_started_in_slot_a(mlx, monkeypatch):
    mlx("B")
    asked = []
    monkeypatch.setattr(launcher.requests, "get", lambda *a, **k: asked.append(a))
    config = SimpleNamespace(instance_id="A", automation_token="t", launcher_base_v2="https://mlx.test/api/v2")
    with pytest.raises(launcher.MultiloginLauncherError, match="belongs to slot B"):
        launcher.MultiloginLauncher(config).start_profile(FOLDER, PROFILE)
    assert asked == []
    assert mlx_slots.profile_binding(PROFILE) == (FOLDER, "B")


def test_web_names_the_missing_slot_instead_of_reading_it_as_a(scoped, monkeypatch):
    scoped["accounts"][0]["multilogin_instance"] = ""
    with pytest.raises(auth.Denied, match="Missing: Multilogin slot"):
        auth.account(ACCOUNT)
    scoped["accounts"][0].update(folder_id="", ready=False)
    row = client_call("GET", "/api/accounts-overview").json()["accounts"][0]
    assert row["connected"] is False
    assert row["missing"] == ["folder_id", "multilogin_instance"]
    assert row["missing_text"].startswith("Missing: Multilogin folder, Multilogin slot. Open ACL")
    scoped["accounts"][0].update(profile_id="")
    with pytest.raises(auth.Denied, match="Connect the Multilogin profile in Accounts"):
        auth.account(ACCOUNT)


def test_a_removed_profile_is_said_in_plain_words_and_logged(mlx, monkeypatch, caplog):
    from src.web import profile_ownership

    monkeypatch.setattr(profile_ownership, "require_dispatch_lease", lambda pid: None)
    answer = {"status": {"error_code": "NOT_FOUND", "message": "raw launcher words"}}
    monkeypatch.setattr(launcher.requests, "get", lambda *a, **k: SimpleNamespace(
        status_code=404, text=json.dumps(answer), json=lambda: answer))
    config = SimpleNamespace(instance_id="A", automation_token="t", launcher_base_v2="https://mlx.test/api/v2")
    with caplog.at_level(logging.WARNING), pytest.raises(launcher.MultiloginLauncherError) as failed:
        launcher.MultiloginLauncher(config).start_profile(FOLDER, PROFILE)
    assert str(failed.value) == ("This Multilogin profile was removed or belongs to another workspace. "
                                 "Find it by name in Accounts and connect it again.")
    assert failed.value.status == 404
    assert "raw launcher words" in caplog.text

"""ACL-3639: folder and slot come from the profile's data on this computer; a slot is never guessed.

The Hub is the double of ACL-3603, Multilogin is never called: profile data is a temporary folder."""
from __future__ import annotations

import base64
import json
import logging
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from config import paths as get_paths
from src.fb_api import mlx_session
from src.meta_campaign_agent import multilogin_launcher as launcher
from src.web import app as web, builder_access, mlx_slots, operational_auth as auth, user_accounts as ua
from tests.profile_lease_fakes import fake_profile
from tests.test_acl3369_operational_auth import ACCOUNT, client_call, scoped  # noqa: F401
from tests.test_acl3603_accounts_follow_the_person import A, computer, hub, sign_in  # noqa: F401

PROFILE = fake_profile("acl3639")
FOLDER = fake_profile("acl3639-folder")
WORKSPACES = {slot: fake_profile(f"acl3639-workspace-{slot}") for slot in ("A", "B")}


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

    def put(slot, profile=PROFILE, *, folder=FOLDER, age_days=0):
        data = home / "profiles" / WORKSPACES.get(slot, slot) / folder / profile
        data.mkdir(parents=True)
        (data / "Local State").write_text("{}", encoding="utf-8")
        then = time.time() - age_days * 86400
        os.utime(data / "Local State", (then, then))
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


@pytest.mark.parametrize("where", ["", fake_profile("acl3639-other-workspace")])
def test_what_cannot_be_confirmed_stays_empty(hub, computer, mlx, where):
    computer()
    if where:
        mlx(where)  # a workspace neither slot is signed in to
    known = fake_profile("acl3639-second")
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
    other = fake_profile("acl3639-second")
    mlx("B", other)
    hub.give(A, "Full", profile_id=PROFILE, folder_id="kept-folder", multilogin_instance="A")
    hub.give(A, "Contradicts", profile_id=other, multilogin_instance="A")
    empty = fake_profile("acl3639-third")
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


def _web_row(scoped, **fields):
    row = scoped["accounts"][0]
    row.update(profile_id=PROFILE, folder_id=FOLDER, multilogin_instance="", **fields)
    path = Path(get_paths.get_ad_account_map_path())
    path.write_text("account_name,ad_account_id,profile_id,folder_id,multilogin_instance\n"
                    f"{ACCOUNT},act_101,{PROFILE},{FOLDER},\n", encoding="utf-8")
    return row


def _overview():
    return client_call("GET", "/api/accounts-overview").json()["accounts"][0]


def test_web_without_any_evidence_works_as_before(scoped, mlx):
    _web_row(scoped)
    grant = auth.account(ACCOUNT)
    assert (grant.instance, grant.slot_missing) == ("A", True)
    assert ACCOUNT.casefold() in auth.picker_grants()
    row = _overview()
    assert row["connected"] is True and row["missing"] == []


@pytest.mark.parametrize("source", ["profile data", "folder data", "another row"])
def test_web_takes_slot_b_from_what_the_server_has(scoped, mlx, source):
    row = _web_row(scoped)
    if source == "profile data":
        mlx("B", folder=fake_profile("acl3639-moved"))
    elif source == "folder data":
        mlx("B", fake_profile("acl3639-second"))
    else:
        scoped["accounts"].append({**row, "account_name": "Neighbour", "profile_id": fake_profile("acl3639-second"),
                                   "multilogin_instance": "B", "assignment_ref": "2" * 64})
    grant = auth.account(ACCOUNT)          # the local map is brought to B too, or this would be refused
    assert (grant.instance, grant.slot_missing) == ("B", False)
    assert auth.profile(PROFILE, FOLDER, "B") == grant


def test_web_refuses_and_names_the_slot_when_the_sources_disagree(scoped, mlx):
    row = _web_row(scoped)
    mlx("B")
    scoped["accounts"].append({**row, "account_name": "Neighbour", "profile_id": fake_profile("acl3639-second"),
                               "multilogin_instance": "A", "assignment_ref": "2" * 64})
    with pytest.raises(auth.Denied, match="Missing: Multilogin slot. Find this account"):
        auth.account(ACCOUNT)
    assert ACCOUNT.casefold() not in auth.picker_grants()
    first = _overview()
    assert first["connected"] is False and first["missing"] == ["multilogin_instance"]
    builder_access._catalog()               # one unclear row does not break the Builder list


def test_web_names_a_missing_folder_or_profile(scoped, mlx):
    row = _web_row(scoped)
    row.update(folder_id="", ready=False)
    first = _overview()
    assert first["missing"] == ["folder_id", "multilogin_instance"]
    assert first["missing_text"] == ("Missing: Multilogin folder, Multilogin slot. Find this account's Multilogin "
                                     "profile by name in Accounts and connect it again.")
    row.update(profile_id="")
    with pytest.raises(auth.Denied, match="Missing: Multilogin profile"):
        auth.account(ACCOUNT)


@pytest.mark.parametrize("status", [403, 404])
def test_a_refusal_of_a_profile_with_no_slot_says_so_and_tries_nothing_else(scoped, mlx, monkeypatch, status):
    from src.web import profile_ownership

    monkeypatch.setattr(profile_ownership, "require_dispatch_lease", lambda pid: None)
    _web_row(scoped)
    asked = []
    answer = {"status": {"error_code": "FORBIDDEN_REQUEST", "message": "restricted permission"}}
    monkeypatch.setattr(launcher.requests, "get", lambda url, **k: asked.append(k["headers"]) or SimpleNamespace(
        status_code=status, text=json.dumps(answer), json=lambda: answer))
    config = SimpleNamespace(instance_id="A", automation_token="slot-a", launcher_base_v2="https://mlx.test/api/v2")
    with auth.job_grant(auth.account(ACCOUNT)), pytest.raises(launcher.MultiloginLauncherError) as failed:
        launcher.MultiloginLauncher(config).start_profile(FOLDER, PROFILE)
    assert "Missing: Multilogin slot." in str(failed.value)
    assert ("restricted permission" in str(failed.value)) is (status == 403)
    assert mlx_session.classify(failed.value, "A") == ""
    assert [h["Authorization"] for h in asked] == ["Bearer slot-a"]


def test_a_known_slot_keeps_the_refusal_text_from_before(scoped, mlx, monkeypatch):
    from src.web import profile_ownership

    monkeypatch.setattr(profile_ownership, "require_dispatch_lease", lambda pid: None)
    _web_row(scoped)
    mlx("A")                                # confirmed by the profile data
    answer = {"status": {"error_code": "FORBIDDEN_REQUEST", "message": "restricted permission"}}
    monkeypatch.setattr(launcher.requests, "get", lambda *a, **k: SimpleNamespace(
        status_code=403, text=json.dumps(answer), json=lambda: answer))
    config = SimpleNamespace(instance_id="A", automation_token="t", launcher_base_v2="https://mlx.test/api/v2")
    with auth.job_grant(auth.account(ACCOUNT)), pytest.raises(launcher.MultiloginLauncherError) as failed:
        launcher.MultiloginLauncher(config).start_profile(FOLDER, PROFILE)
    assert str(failed.value) == "Start profile failed HTTP 403: restricted permission"
    assert mlx_session.classify(failed.value, "A") == mlx_session.WORKSPACE_MISMATCH


@pytest.mark.parametrize("rows", [1, 400])
def test_the_profile_tree_is_listed_once_however_many_rows(scoped, mlx, monkeypatch, rows):
    mlx("B")
    one = _web_row(scoped)
    scoped["accounts"] = [{**one, "account_name": f"Row{i}", "profile_id": fake_profile(f"acl3639-row-{i}")}
                          for i in range(rows)]
    listed = []
    real = Path.glob
    monkeypatch.setattr(Path, "glob", lambda self, pattern, *a, **k: listed.append(pattern) or real(self, pattern, *a, **k))
    assert {r["multilogin_instance"] for r in auth.scope()["accounts"]} == {"B"}
    assert listed == ["*/*", "*/*/*"]
    listed.clear()
    for row in scoped["accounts"]:
        row["multilogin_instance"] = "A"
    auth.scope()
    assert listed == []


def test_an_old_profile_directory_gives_no_folder_to_the_hub(hub, computer, mlx):
    computer()
    mlx("B", age_days=90)
    hub.give(A, "KLD_B1", profile_id=PROFILE, ad_account_id="act_7")
    sign_in(A)
    assert _binding(hub, "KLD_B1") == ("", "B")
    data = next((Path(os.environ["MLX_HOME"]) / "profiles" / WORKSPACES["B"] / FOLDER).iterdir())
    os.utime(data / "Local State")
    ua.sync()
    assert _binding(hub, "KLD_B1") == (FOLDER, "B")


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

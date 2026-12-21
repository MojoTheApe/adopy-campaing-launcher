import pytest
from types import SimpleNamespace

from src.web import landing_workspace as ws, limited_qa_scope as qa
from src.jcloud import client


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    actor, owner = "admin@example.org", "buyer@example.org"
    path = tmp_path / "selected_cm.txt"
    path.write_text("Selected", encoding="utf-8")
    monkeypatch.setattr(ws.buyer, "_path", lambda: path)
    monkeypatch.setenv("ACL_WEB_USER", actor)
    monkeypatch.setattr(ws.user_accounts, "hub_url", lambda: "https://hub.example")
    monkeypatch.setattr(ws.user_accounts, "load_key", lambda: actor + ".123.fixture")
    monkeypatch.setattr(ws.web_bi_mapping, "load", lambda: SimpleNamespace(
        names={"123": "Selected"}, emails={owner: "123"}))
    monkeypatch.setattr(qa, "_manager", lambda email: ("Selected", "manager", "123") if email == owner else None)
    row = dict(user_email=owner, account_name="Fixture", assigned_at="2026-12-01", ready=True,
               ad_account_id="123", canonical_id="123", profile_id="1"*32, folder_id="abc",
               multilogin_instance="A", assignment_ref="b"*64)
    scope = dict(actor=dict(email=actor, role="admin"), users=[dict(email=owner, role="buyer")], accounts=[row])
    monkeypatch.setattr(ws.auth, "scope", lambda: scope)
    monkeypatch.setattr(ws.auth, "_assert_projection", lambda grant, label: None)
    return scope


def test_admin_assignment_and_revocation(workspace):
    assert client.account_access("Fixture") is None
    label, requester, binding = qa.authorize("Fixture")
    assert binding[0] == "admin@example.org" and binding[4] == "buyer@example.org"
    assert label == "Selected" and binding[-1] == "123"
    record = dict(facebook_account="Fixture", requester_id=requester, web_binding=binding)
    qa.verify(record)
    workspace["accounts"][0]["assignment_ref"] = "c"*64
    with pytest.raises(qa.ScopeDenied):
        qa.verify(record)
    workspace["accounts"].clear()
    assert client.account_access("Fixture") == "workspace_denied"
    with pytest.raises(qa.ScopeDenied):
        qa.authorize("Fixture")


@pytest.mark.parametrize("role", ["buyer", "team_lead"])
def test_only_admin_delegates(workspace, role):
    workspace["actor"]["role"] = role
    assert client.account_access("Fixture") == "workspace_denied"
    with pytest.raises(qa.ScopeDenied):
        qa.authorize("Fixture")


def test_ambiguous_account(workspace):
    workspace["accounts"] *= 2
    assert client.account_access("Fixture") == "workspace_denied"
    with pytest.raises(qa.ScopeDenied):
        qa.authorize("Fixture")

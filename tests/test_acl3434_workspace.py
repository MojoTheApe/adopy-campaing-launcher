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


def test_stale_projection(workspace, monkeypatch):
    def stale(*args):
        raise ws.auth.Denied(409, "projection mismatch")
    monkeypatch.setattr(ws.auth, "_assert_projection", stale)
    assert client.account_access("Fixture") == "workspace_denied"
    with pytest.raises(qa.ScopeDenied):
        qa.authorize("Fixture")


@pytest.mark.parametrize("change", ["workspace", "revision", "role"])
def test_search_result_fenced(workspace, monkeypatch, change):
    import asyncio
    from src.web import app

    async def form():
        return {"account_label": "Fixture", "workspace_revision": "b"*64}

    def search(*args, **kwargs):
        if change == "workspace":
            ws.buyer._path().write_text("Unknown", encoding="utf-8")
        elif change == "revision":
            workspace["accounts"][0]["assignment_ref"] = "d"*64
        else:
            workspace["actor"]["role"] = "buyer"
        return {"sensitive": True}

    monkeypatch.setattr(client, "search", search)
    response = asyncio.run(app.api_jcloud_landings_search(SimpleNamespace(form=form)))
    assert response.status_code == 403 and b"sensitive" not in response.body


def test_manager_and_link(workspace, monkeypatch):
    assert qa.manager_scope("Fixture", "b"*64)[-1] == "123"
    data = dict(account="Fixture", requester_id="123")
    monkeypatch.delitem(qa.keitaro.MANAGERS, "123", raising=False)
    with pytest.raises(qa.ScopeDenied) as missing:
        qa.validate_link(data)
    assert missing.value.status_code == 503
    monkeypatch.setitem(qa.keitaro.MANAGERS, "123", {"team": "Fixture tracking group"})
    binding = qa.validate_link(data)
    with pytest.raises(qa.ScopeDenied):
        qa.validate_link(dict(data, requester_id="456"))
    workspace["accounts"][0]["assignment_ref"] = "e"*64
    with pytest.raises(qa.ScopeDenied):
        qa.validate_link(data, binding)
    monkeypatch.setattr(ws.web_bi_mapping, "load", lambda: None)
    with pytest.raises(qa.ScopeDenied) as exc:
        qa.manager_scope("Fixture", "b"*64)
    assert exc.value.status_code == 503


def test_saved_values_scoped_to_assignment(workspace, monkeypatch, tmp_path):
    import asyncio
    import json
    from src.web import app, account_landings as store
    monkeypatch.setattr(store, "_path", lambda: tmp_path / "landings.json")
    monkeypatch.setattr(store, "_domain_path", lambda: tmp_path / "domains.json")
    data = dict(account_label="Fixture", workspace_revision="b"*64, op="add",
                landing=json.dumps({"id": 1}), domain="example.org")

    async def form():
        return data

    request = SimpleNamespace(form=form)
    assert asyncio.run(app.api_account_domain(request)).status_code == 200
    assert asyncio.run(app.api_account_landings(request)).status_code == 200
    assert store.get_domain("web:" + "b"*64) == "example.org"
    assert store.get_landings("web:" + "b"*64)
    workspace["accounts"][0]["assignment_ref"] = "c"*64
    assert asyncio.run(app.api_account_domain(request)).status_code == 403
    data["op"] = "get"
    assert asyncio.run(app.api_account_landings(request)).status_code == 403
    data["workspace_revision"] = "c"*64
    assert json.loads(asyncio.run(app.api_account_landings(request)).body)["landings"] == []
    assert not store.get_domain("web:" + "c"*64)

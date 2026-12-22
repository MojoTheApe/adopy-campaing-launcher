"""Synthetic-only Web assignment boundaries."""
import asyncio
import httpx
import pytest
from src.web import app as web, operational_auth as auth, web_child


@pytest.fixture
def request_onboarding(monkeypatch):
    email = "buyer@example.test"
    hub = "https://hub.example.test"
    monkeypatch.setenv("ACL_WEB_USER", email)
    monkeypatch.setenv("ACL_HUB_URL", hub)
    monkeypatch.setenv("WEB_ONBOARDING_ENV", "test")
    monkeypatch.setenv("WEB_ONBOARDING_HUB", hub)
    monkeypatch.setattr(auth, "_named_key", lambda: (email, "synthetic"))
    monkeypatch.setattr(auth, "scope", lambda: {"actor": {"role": state.get("role", "buyer")},
                                              "users": [{"email": "other@example.test", "role": "buyer"}]})
    monkeypatch.setattr(auth.my_buyers, "_transport", lambda: None)
    calls = []
    state = {"workspace": "synthetic", "alive": True}

    async def status(instance):
        calls.append("provider")
        return web.JSONResponse(state)

    def mock_call(http, method, path, key, body):
        assert method == "POST" and path == "/v1/web-onboarding"
        assert body["environment"] == "test"
        action = body["action"]
        calls.append(action)
        if body["query"] == "missing":
            return 404, {"error": "Ask your team lead."}
        if action == "confirm":
            return 200, {"ok": True, "assignment_ref": "assignment"}
        return 200, {"ref": "a" * 64, "target": body.get("target", email), "instance": "B", "workspace": "synthetic",
                     "account_name": "SyntheticDoc968", "country": "CL"}

    monkeypatch.setattr(auth.my_buyers, "_call", mock_call)
    monkeypatch.setattr(web, "multilogin_token_status", status)
    monkeypatch.setattr(auth, "project_account", lambda ref: calls.append(ref))

    def send(**body):
        async def post():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app),
                                         base_url="http://127.0.0.1") as client:
                return await client.post("/api/web-onboarding", json={
                    "action": "preview", "query": "968", **body})
        return asyncio.run(post())
    return send, state, calls


def test_scoped_confirmation(request_onboarding):
    send, _, calls = request_onboarding
    result = send()
    assert result.status_code == 200
    assert "workspace" not in result.json()
    assert calls == ["preview", "provider"]
    assert send(action="confirm", ref=result.json()["ref"]).json() == {"ok": True}
    assert calls[-4:] == ["check", "provider", "confirm", "assignment"]


def test_no_grant_or_wrong_workspace(request_onboarding, monkeypatch):
    send, state, calls = request_onboarding
    assert send(target="other@example.test").status_code == 403
    assert send(query="missing").status_code == 404
    assert calls == ["preview"]
    state["alive"] = False
    assert send().status_code == 503
    state.update(alive=True, workspace="other")
    assert send().status_code == 409
    monkeypatch.setenv("WEB_ONBOARDING_HUB", "https://other.example.test")
    assert send().status_code == 503
    assert "confirm" not in calls
    assert web_child.web_refusal("/multilogin-search", "POST", "admin")[0] == 403
    monkeypatch.delenv("ACL_WEB_USER")
    assert send().status_code == 403


@pytest.mark.parametrize("role", ["admin", "team_lead"])
def test_delegation_does_not_project_into_manager_workspace(request_onboarding, role):
    send, state, calls = request_onboarding
    state["role"] = role
    target = "other@example.test"
    assert send(target="out-of-scope@example.test").status_code == 403
    preview = send(target=target).json()
    assert send(target=target, action="confirm", ref=preview["ref"]).json() == {"ok": True}
    assert calls == ["preview", "provider", "check", "provider", "confirm"]


@pytest.mark.parametrize("slot", ["A", "B"])
def test_admin_resolves_connected_slot_without_disclosing_ids(request_onboarding, monkeypatch, slot):
    import json
    import uuid
    from src.web import approved_provider as ap
    send, state, calls = request_onboarding
    state["role"] = "admin"
    target = "other@example.test"
    monkeypatch.setenv("WEB_ONBOARDING_PROOF_KEY", uuid.uuid4().hex)
    for inst in ("A", "B"):
        monkeypatch.setenv("MULTILOGIN_AUTOMATION_TOKEN_" + inst, "synthetic-" + inst)
    monkeypatch.setattr(ap.mlx_slots, "claim_workspace", lambda s: workspace if s == slot else "ws-" + s)
    monkeypatch.setattr(ap.mlx_slots, "trusted_name", lambda s: "synthetic")
    monkeypatch.setattr(ap.mlx_slots, "duplicate", lambda: None)
    profile = {"name": "SyntheticDoc968 - Test", "profile_id": str(uuid.uuid4()), "folder_id": "folder"}
    profiles = {slot: [profile], ("B" if slot == "A" else "A"): []}
    folders = [{"folderID": "folder"}]
    workspace = "ws-" + slot

    def post(url, **kwargs):
        assert url == "https://api.multilogin.com/profile/search"
        assert kwargs["json"]["search_text"] == "SyntheticDoc968" and not kwargs["allow_redirects"]
        inst = kwargs["headers"]["Authorization"][-1]
        calls.append("search")
        return httpx.Response(200, json={"data": {"profiles": profiles[inst]}})

    def get(url, **kwargs):
        assert url == "https://api.multilogin.com/workspace/folders" and not kwargs["allow_redirects"]
        return httpx.Response(200, json={"data": folders})

    def hub(http, method, path, key, body):
        base = dict(workspace="synthetic", instance=slot, target=target)
        if "proof" not in body:
            assert "instance" not in body
            return 200, dict(target=target, challenge="approved", key="SyntheticDoc968")
        message = json.loads(body["proof"]["message"])
        assert message["profile_id"] == profile["profile_id"] and message["workspace_id"] == workspace
        assert message["action"] == body["action"]
        if body["action"] == "confirm":
            return 200, {"ok": True, "assignment_ref": "receipt"}
        return 200, dict(base, account_name=profile["name"], ref="a"*64, country="CL")

    monkeypatch.setattr(auth.my_buyers, "_call", hub)
    monkeypatch.setattr(ap.requests, "post", post)
    monkeypatch.setattr(ap.requests, "get", get)
    preview = send(target=target)
    assert preview.json()["account_name"] == profile["name"]
    assert profile["profile_id"] not in preview.text and "proof" not in preview.text
    assert send(target=target, action="confirm", ref="a"*64).json() == {"ok": True}
    assert calls.count("search") == 4
    assert send(target=target, proof={}).status_code == 400
    other = "B" if slot == "A" else "A"
    profiles[other].append(profile)
    assert send(target=target).status_code == 409
    profiles[other].clear()
    def partial(name, *, transport):
        return [dict(profile, instance=slot)], "Other slot unavailable"

    with monkeypatch.context() as patch:
        patch.setattr(web, "_bulk_ready_search", partial)
        assert send(target=target).status_code == 409
    folders.clear()
    assert send(target=target).status_code == 409
    workspace = ""
    assert send(target=target).status_code == 409
    assert calls.count("search") == 8
    state["role"] = "team_lead"
    assert send(target=target).status_code == 403

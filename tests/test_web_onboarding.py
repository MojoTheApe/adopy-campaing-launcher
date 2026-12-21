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
                    "action": "preview", "instance": "B", "query": "968", **body})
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

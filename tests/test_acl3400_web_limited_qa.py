"""ACL-3400: exercise the actual Builder Generate HTTP route using synthetic transports."""
import json

import httpx
import pytest

from src.web import limited_qa, web_child, user_accounts
from tests.test_limited_qa import submission
from tests.test_limited_qa_prod_3189 import CaptureAdapter, PROD_TOKEN, use_session


EMAIL = "buyer@example.org"
MANAGER = "Alex Alpha"
REQUESTER = "alex.alpha"
ACCOUNT = "Fixture 101"
URL = "/api/limited-qa/requests"


@pytest.fixture
def web_context(monkeypatch, tmp_path):
    shared = tmp_path / "shared.env"
    shared.write_text(f"ACL_LIMITED_QA_ENV=prod\nACM_PROD_TOKEN={PROD_TOKEN}\n")
    (tmp_path / "limited_qa_prod_requesters.json").write_text(json.dumps({
        "version": 1, "requesters": [{"name": MANAGER, "requester_id": REQUESTER}]
    }))
    (tmp_path / "web_bi_mapping.json").write_text(json.dumps({
        "schema_version": 1, "revision": "test", "mappings": [
            {"cm_id": "1005", "email": EMAIL, "name": MANAGER}
        ]
    }))
    monkeypatch.setenv(web_child.USER_ENV, EMAIL)
    monkeypatch.setenv("ACL_SHARED_ENV", str(shared))
    monkeypatch.setattr(user_accounts, "load_key", lambda: f"{EMAIL}.123.fixture")
    monkeypatch.setattr(user_accounts, "hub_url", lambda: "https://hub.example")
    rows = [{"user_email": EMAIL, "account_name": ACCOUNT, "ad_account_id": "123",
             "assigned_at": "2026-12-19T12:00:00Z", "removed_at": None}]

    def assigned(url, **kwargs):
        assert url == "https://hub.example/v1/my-accounts"
        assert kwargs["follow_redirects"] is False
        return httpx.Response(200, json={"accounts": rows})

    monkeypatch.setattr(httpx, "get", assigned)
    adapter = CaptureAdapter([
        (202, {"status": "running"}),
        (200, {"status": "succeeded", "result_urls": ["https://domain.com/p"]})
    ])
    client = use_session(monkeypatch, adapter)
    body = submission(facebook_account=ACCOUNT, requester_id=MANAGER)
    return client, adapter, rows, body, shared


def test_shared_prod_generate_poll_and_assignment_revocation(web_context):
    client, adapter, rows, body, _ = web_context
    assert limited_qa.load_config().environment == "prod"
    wrong = client.post(URL, json={**body, "requester_id": "Another manager"})
    assert wrong.status_code == 403 and not adapter.seen
    wrong = client.post(URL, json={**body, "facebook_account": "Unassigned"})
    assert wrong.status_code == 403 and not adapter.seen

    created = client.post(URL, json=body)
    assert created.status_code in (200, 202), created.text
    result = created.json()
    rid = result["request_id"]
    assert "web_binding" not in result and PROD_TOKEN not in created.text
    assert len(adapter.seen) == 1
    assert json.loads(adapter.seen[0].body)["requester_id"] == REQUESTER

    duplicate = client.post(URL, json=body)
    assert duplicate.json()["request_id"] == rid
    assert len(adapter.seen) == 1
    polled = client.get(f"{URL}/{rid}")
    assert polled.status_code == 200, polled.text
    assert polled.json()["result_urls"] == ["https://domain.com/p"]
    assert len(adapter.seen) == 2
    rows.clear()
    assert client.get(f"{URL}/{rid}").status_code == 403
    assert client.get(URL).json()["requests"] == []
    assert len(adapter.seen) == 2


def test_web_does_not_fall_back_to_local_environment(web_context, monkeypatch):
    client, adapter, _, body, shared = web_context
    monkeypatch.setenv("ACL_LIMITED_QA_ENV", "prod")
    monkeypatch.setenv("ACM_PROD_TOKEN", PROD_TOKEN)
    shared.write_text("ACL_LIMITED_QA_ENV=dev\n")
    assert client.post(URL, json=body).status_code == 503
    assert not adapter.seen


def test_generated_link_and_manager_choices_are_scoped(web_context, monkeypatch):
    from src.web import app as web_app
    client, adapter, rows, body, _ = web_context
    assert client.get("/api/limited-qa/managers").json() == {
        "buyers": [MANAGER], "selected": MANAGER, "default": MANAGER
    }
    manager = client.get("/api/keitaro/managers").json()
    assert manager["logged_as"] == "1005"
    assert [row["id"] for row in manager["managers"]] == ["1005"]
    creations = []
    monkeypatch.setattr(web_app._keitaro, "list_tracking_domains",
                        lambda code, scope="team": [{"id": 17, "name": "tracker.example"}])
    monkeypatch.setattr(web_app._keitaro_links, "create_link",
                        lambda value, **kwargs: creations.append(value) or {"tracking_url": "https://tracker.example/fake"})
    assert client.get("/api/keitaro/domains?all=1&requester_id=1005").status_code == 200
    assert client.get("/api/keitaro/domains?all=1&requester_id=1107").status_code == 403
    rid = client.post(URL, json=body).json()["request_id"]
    assert client.get(f"{URL}/{rid}").json()["status"] == "succeeded"
    link = {"account": ACCOUNT, "country": "Mexico", "source": "generated",
            "request_id": rid, "landing_urls": ["https://domain.com/p"],
            "requester_id": "1005", "domain_id": "17", "brand": "Fixture"}
    path = "/api/keitaro/tracking-link"
    assert client.post(path, json={**link, "landing_urls": ["https://wrong.example"]}).status_code == 403
    assert client.post(path, json={**link, "domain_id": "18"}).status_code == 403
    assert not creations
    assert client.post(path, json=link).json()["tracking_url"] == "https://tracker.example/fake"
    assert len(creations) == 1
    rows.clear()
    assert client.post(path, json=link).status_code == 403
    assert len(creations) == 1 and len(adapter.seen) == 2


def test_keitaro_uses_shared_settings_without_local_fallback(web_context, monkeypatch):
    from src.keitaro import client as keitaro
    _, _, _, _, shared = web_context
    monkeypatch.setenv("KEITARO_API_URL", "https://local.example")
    monkeypatch.setenv("KEITARO_API_KEY", "local")
    assert not keitaro.is_configured()
    with shared.open("a") as stream:
        stream.write("KEITARO_API_URL=https://shared.example/admin_api/v1\nKEITARO_API_KEY=synthetic\n")
    assert keitaro._config() == ("https://shared.example/admin_api/v1", "synthetic")


def _manual_link():
    return {"account": ACCOUNT, "country": "Mexico", "source": "manual",
            "landing_urls": ["https://domain.com/p"], "requester_id": "1005",
            "domain_id": "17", "brand": "Fixture"}


def test_reassignment_does_not_block_or_reuse_generate(web_context):
    client, adapter, rows, body, _ = web_context
    first = client.post(URL, json=body).json()["request_id"]
    rows[0]["assigned_at"] = "2026-12-19T13:00:00Z"
    rows[0]["ad_account_id"] = "456"
    second = client.post(URL, json=body).json()["request_id"]
    assert first != second and len(adapter.seen) == 2
    assert client.get(f"{URL}/{first}").status_code == 403
    assert client.post(URL, json=body).json()["request_id"] == second
    assert len(adapter.seen) == 2


def test_reassignment_does_not_reuse_saved_tracking_link(web_context, monkeypatch):
    from src.keitaro import client as keitaro
    from src.web import keitaro_links
    client, _, rows, _, _ = web_context
    calls = []
    monkeypatch.setattr(keitaro, "list_tracking_domains",
                        lambda code, scope="team": [{"id": 17, "name": "tracker.example"}])

    def create(*args, verify_current):
        verify_current()
        calls.append(args)
        return {"tracking_url": f"https://tracker.example/{len(calls)}"}

    monkeypatch.setattr(keitaro, "create_tracking_link", create)
    path = "/api/keitaro/tracking-link"
    first = client.post(path, json=_manual_link()).json()
    assert first["tracking_url"].endswith("/1") and "web_binding" not in first
    assert client.post(path, json=_manual_link()).json()["existing"]
    rows[0]["assigned_at"] = "2026-12-19T13:00:00Z"
    rows[0]["ad_account_id"] = "456"
    second = client.post(path, json=_manual_link()).json()
    assert second["tracking_url"].endswith("/2") and not second["existing"]
    assert len(calls) == 2
    stored = keitaro_links.list_links()
    assert len(stored) == 2 and stored[0]["web_binding"] != stored[1]["web_binding"]


def test_revocation_between_tracking_provider_effects_rolls_back(web_context, monkeypatch):
    from src.keitaro import client as keitaro
    client, _, rows, _, _ = web_context
    scopes = []
    effects = []

    def domains(code, scope="team"):
        scopes.append(scope)
        return [{"id": 17, "name": "tracker.example"}]

    def call(method, path, **kwargs):
        effects.append((method, path))
        if method == "POST" and path == "/offers":
            rows.clear()
            return {"id": 125}
        assert method == "PUT" and path == "/offers/125"
        return {}

    monkeypatch.setattr(keitaro, "list_tracking_domains", domains)
    monkeypatch.setattr(keitaro, "traffic_source_id", lambda *args: 30)
    monkeypatch.setattr(keitaro, "_call", call)
    response = client.post("/api/keitaro/tracking-link", json=_manual_link())
    assert response.status_code == 403, response.text
    assert effects == [("POST", "/offers"), ("PUT", "/offers/125")]
    assert scopes and set(scopes) == {"team"}


def test_keitaro_provider_error_does_not_echo_shared_token(web_context, monkeypatch):
    import requests
    from src.keitaro import client as keitaro
    _, _, _, _, shared = web_context
    with shared.open("a") as stream:
        stream.write("KEITARO_API_URL=https://shared.example/admin_api/v1\nKEITARO_API_KEY=synthetic-secret\n")
    response = requests.Response()
    response.status_code = 403
    response._content = b'{"error":"refused synthetic-secret"}'
    monkeypatch.setattr(requests, "request", lambda *args, **kwargs: response)
    with pytest.raises(keitaro.KeitaroError) as error:
        keitaro._call("GET", "/domains")
    assert "synthetic-secret" not in str(error.value)


def test_nested_provider_error_with_escaped_token_is_generic(web_context, monkeypatch):
    import requests
    from src.keitaro import client as keitaro

    token = 'synthetic"key\\secret'
    monkeypatch.setattr(keitaro, "_config", lambda: ("https://shared.example", token))
    response = requests.Response()
    response.status_code = 422
    response._content = json.dumps({"error": {"detail": token}}).encode()
    monkeypatch.setattr(requests, "request", lambda *args, **kwargs: response)
    with pytest.raises(keitaro.KeitaroError) as error:
        keitaro._call("GET", "/domains")
    assert str(error.value) == "Keitaro refused the request (HTTP 422)."

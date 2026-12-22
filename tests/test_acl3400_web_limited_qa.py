"""ACL-3400: exercise the actual Builder Generate HTTP route using synthetic transports."""
import json

import httpx
import pytest
import requests
from fastapi.testclient import TestClient

from src.web import limited_qa, web_child, user_accounts
from tests.test_limited_qa import submission
from tests.test_limited_qa_prod_3189 import CaptureAdapter, PROD_TOKEN, use_session


EMAIL = "buyer@example.org"
MANAGER = "Alex Alpha"
REQUESTER = "alex.alpha"
ACCOUNT = "Fixture 101"
URL = "/api/limited-qa/requests"
GATEWAY_SECRET = "acl3400-synthetic-gateway-secret"
GATEWAY_HEADERS = {"x-acl-gateway": GATEWAY_SECRET, "x-acl-web-user": EMAIL, "x-acl-web-role": "buyer"}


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
    desktop_client = use_session(monkeypatch, adapter)
    # The app normally installs this outer guard during Web child startup.
    # Exercise the same middleware around the actual app, not only its handlers.
    client = TestClient(web_child.WebChildGuard(desktop_client.app, secret=GATEWAY_SECRET, user=EMAIL),
                        base_url="http://127.0.0.1:9090", headers=GATEWAY_HEADERS)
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


def test_guard_allows_scoped_routes_only_after_gateway_and_user_validation(web_context):
    client, adapter, _, body, _ = web_context
    for invalid in ({"x-acl-gateway": ""}, {"x-acl-gateway": "wrong"},
                    {"x-acl-web-user": ""}, {"x-acl-web-user": "foreign@example.org", "x-acl-web-role": "admin"}):
        denied = client.post(URL, json=body, headers=invalid)
        assert denied.status_code == 403 and not adapter.seen
    rid = client.post(URL, json=body).json()["request_id"]
    assert len(adapter.seen) == 1
    for method, path in [
        ("POST", f"{URL}/{rid}/landing-check"),
        ("POST", f"{URL}/{rid}/tracking-link"),
        ("POST", f"{URL}/old/retry"),
        ("POST", f"{URL}/{rid}"),
        ("GET", f"{URL}/{rid}/retry"),
        ("DELETE", URL),
        ("GET", f"{URL}/{rid}/unexpected"),
    ]:
        denied = client.request(method, path, headers={"x-acl-web-role": "admin"})
        assert denied.status_code == 403 and denied.json()["error"] == web_child.UNSCOPED_WEB_MESSAGE
    assert len(adapter.seen) == 1


def test_guard_allows_same_assignment_retry_with_original_idempotency(web_context):
    client, adapter, _, body, _ = web_context
    adapter.answers = [requests.ReadTimeout("synthetic timeout"), (202, {"status": "running"})]
    started = client.post(URL, json=body)
    assert started.status_code == 202 and started.json()["status"] == "unknown"
    rid = started.json()["request_id"]
    denied = client.post(f"{URL}/{rid}/retry", headers={"x-acl-web-user": "foreign@example.org"})
    assert denied.status_code == 403 and len(adapter.seen) == 1
    retried = client.post(f"{URL}/{rid}/retry")
    assert retried.status_code == 202 and retried.json()["status"] == "running"
    assert len(adapter.seen) == 2
    assert json.loads(adapter.seen[0].body) == json.loads(adapter.seen[1].body)


def test_guard_rejects_retry_after_assignment_revocation(web_context):
    client, adapter, rows, body, _ = web_context
    adapter.answers = [requests.ReadTimeout("synthetic timeout")]
    started = client.post(URL, json=body)
    assert started.status_code == 202 and started.json()["status"] == "unknown"
    rid = started.json()["request_id"]
    rows.clear()
    assert client.post(f"{URL}/{rid}/retry").status_code == 403
    assert len(adapter.seen) == 1
    assert client.get(URL).json()["requests"] == []


def test_actual_web_child_startup_routes_reach_scoped_handlers(tmp_path, monkeypatch):
    # Start a fresh process with the gateway environment present BEFORE app
    # import. Shared config is absent and the isolated request store is empty:
    # handlers therefore return 503/404 without any provider or Hub calls.
    from tests import test_acl3098_child_guard as startup

    code = r"""
import asyncio, json, os
import httpx
from src.web.app import app
from src.web.web_child import SECRET_ENV
headers = {"x-acl-gateway": os.environ["T_SECRET"], "x-acl-web-user": os.environ["T_USER"], "x-acl-web-role": "buyer"}
url = "/api/limited-qa/requests"
rid = "550e8400-e29b-41d4-a716-446655440000"

async def run():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        result = {}
        cases = [
            ("missing_gateway", "GET", url, {}),
            ("foreign_user", "GET", url, {**headers, "x-acl-web-user": "other@example.org"}),
            ("history", "GET", url, headers),
            ("generate", "POST", url, headers),
            ("detail", "GET", f"{url}/{rid}", headers),
            ("retry", "POST", f"{url}/{rid}/retry", headers),
            ("legacy_tracking", "POST", f"{url}/{rid}/tracking-link", headers),
            ("legacy_landing", "POST", f"{url}/{rid}/landing-check", headers),
        ]
        for name, method, path, supplied in cases:
            response = await client.request(method, path, headers=supplied, json={})
            result[name] = response.status_code
        return result

print("RESULT " + json.dumps({"middleware": [m.cls.__name__ for m in app.user_middleware],
                            "secret_removed": SECRET_ENV not in os.environ,
                            "status": asyncio.run(run())}))
"""
    monkeypatch.setattr(startup, "CHILD_SCRIPT", code)
    result = startup.run_child(tmp_path)
    assert result["middleware"][0] == "WebChildGuard" and result["secret_removed"]
    assert result["status"] == {
        "missing_gateway": 403, "foreign_user": 403, "history": 503, "generate": 503,
        "detail": 404, "retry": 404, "legacy_tracking": 403, "legacy_landing": 403,
    }


def test_delegated_generate_http(web_context, monkeypatch, tmp_path):
    from src.web import buyer, operational_auth as auth
    client, adapter, _, body, shared = web_context
    owner = "selected@example.org"
    mapping = shared.parent / "web_bi_mapping.json"
    mapping.write_text(mapping.read_text().replace(EMAIL, owner))
    selected = tmp_path / "selected_cm.txt"
    selected.write_text(MANAGER, encoding="utf-8")
    monkeypatch.setattr(buyer, "_path", lambda: selected)
    client.headers["x-acl-web-role"] = "admin"
    row = dict(user_email=owner, account_name=ACCOUNT, assigned_at="2026-12-01", ready=True,
               ad_account_id="123", canonical_id="123", profile_id="1"*32, folder_id="abc",
               multilogin_instance="A", assignment_ref="b"*64)
    scope = dict(actor=dict(email=EMAIL, role="admin"), users=[dict(email=owner, role="buyer")], accounts=[row])
    monkeypatch.setattr(auth, "scope", lambda: scope)
    monkeypatch.setattr(auth, "_assert_projection", lambda grant, label: None)
    body["workspace_revision"] = row["assignment_ref"]
    params = dict(account=ACCOUNT, revision=row["assignment_ref"])
    assert client.get("/api/limited-qa/managers", params=params).status_code == 200
    assert client.post(URL, json=dict(body, workspace_revision="c"*64)).status_code == 403
    assert not adapter.seen
    created = client.post(URL, json=body)
    assert created.status_code in (200, 202), created.text
    rid = created.json()["request_id"]
    assert "web_binding" not in created.text
    assert json.loads(adapter.seen[0].body)["requester_id"] == REQUESTER
    binding = limited_qa.get_request(rid)["web_binding"]
    assert binding[0] == EMAIL and binding[4] == owner
    scope["accounts"].clear()
    assert client.get("/api/limited-qa/managers", params=params).status_code == 403
    assert client.get("/api/keitaro/domains", params=dict(params, requester_id="1005")).status_code == 403
    assert client.get(f"{URL}/{rid}").status_code == 403
    assert len(adapter.seen) == 1


def test_generate_keeps_exact_assignment_and_normalizes_only_payload(web_context):
    client, adapter, rows, body, _ = web_context
    name = "FacebookDoc777 - Test Fixture"
    rows[0]["account_name"] = body["facebook_account"] = name
    assert client.post(URL, json={**body, "facebook_account": "Doc777"}).status_code == 403
    assert not adapter.seen
    created = client.post(URL, json=body)
    assert created.status_code in (200, 202), created.text
    rid = created.json()["request_id"]
    assert json.loads(adapter.seen[0].body)["facebook_account"] == "Doc777"
    assert limited_qa.get_request(rid)["facebook_account"] == name
    assert client.post(URL, json=body).json()["request_id"] == rid
    assert len(adapter.seen) == 1
    assert client.get(f"{URL}/{rid}").status_code == 200
    rows.clear()
    assert client.get(f"{URL}/{rid}").status_code == 403


def test_generate_without_tracking_route(web_context, monkeypatch):
    """An approved BI and intake identity is sufficient for Generate only."""
    from src.keitaro import client as kt
    client, adapter, rows, body, shared = web_context
    mapping = shared.with_name("web_bi_mapping.json")
    data = json.loads(mapping.read_text())
    data["mappings"][0]["cm_id"] = "1106"
    mapping.write_text(json.dumps(data))
    monkeypatch.delitem(kt.MANAGERS, "1106", raising=False)
    monkeypatch.setattr(kt, "_call", lambda *a, **kw: pytest.fail("unexpected tracking call"))
    assert client.get("/api/limited-qa/managers").json()["selected"] == MANAGER
    created = client.post(URL, json=body)
    assert created.status_code in (200, 202), created.text
    rid = created.json()["request_id"]
    assert client.post(URL, json=body).json()["request_id"] == rid
    assert len(adapter.seen) == 1
    assert client.get(f"{URL}/{rid}").json()["status"] == "succeeded"
    link = {"account": ACCOUNT, "requester_id": "1106", "domain_id": "17", "source": "generated",
            "request_id": rid, "landing_urls": ["https://domain.com/p"], "brand": "Fixture", "country": "Mexico"}
    for response in (client.get("/api/keitaro/managers"),
                     client.get("/api/keitaro/domains?requester_id=1106"),
                     client.post("/api/keitaro/tracking-link", json=link)):
        assert response.status_code == 503 and "Keitaro routing" in response.text
    assert client.get("/api/keitaro/domains?requester_id=1005").status_code == 403
    rows.clear()
    assert client.get(f"{URL}/{rid}").status_code == 403
    assert len(adapter.seen) == 2


@pytest.mark.parametrize("missing", ["BI", "Limited QA"])
def test_missing_intake_mapping_does_not_blame_tracking(web_context, monkeypatch, missing):
    from src.web import limited_qa_scope as scope
    client, adapter, _, body, _ = web_context
    if missing == "BI":
        monkeypatch.setattr(scope.web_bi_mapping, "load", lambda: None)
    else:
        monkeypatch.setattr(limited_qa, "prod_requesters", lambda: {})
    response = client.get("/api/limited-qa/managers")
    assert response.status_code == 503 and missing in response.text and "Keitaro" not in response.text
    assert client.post(URL, json=body).status_code == 503
    assert not adapter.seen


def test_parallel_intake_does_not_share_tracking_authority(web_context, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from types import SimpleNamespace
    from src.web import limited_qa_scope as scope

    other = "second@example.org"
    mapping = SimpleNamespace(emails={EMAIL: "1106", other: "1005"},
                              names={"1106": MANAGER, "1005": "Second Buyer"})
    monkeypatch.setattr(scope.web_bi_mapping, "load", lambda: mapping)
    monkeypatch.setattr(limited_qa, "prod_requesters", lambda: {MANAGER: REQUESTER, "Second Buyer": "second"})
    monkeypatch.delitem(scope.keitaro.MANAGERS, "1106", raising=False)
    barrier = Barrier(2)

    def check(email):
        label, requester, code = scope._manager(email)
        barrier.wait(timeout=5)
        try:
            scope.require_tracking(code)
        except scope.ScopeDenied as exc:
            return label, requester, exc.status_code
        return label, requester, 200

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(check, [EMAIL, other])) == [(MANAGER, REQUESTER, 503), ("Second Buyer", "second", 200)]

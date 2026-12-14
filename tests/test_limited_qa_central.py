from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from config import paths, token_vault
from src.web import limited_qa as qa, limited_qa_central as central, user_accounts

TOKEN = "test-central-token-" + "x" * 40
ROWS = [{"name": "Example Buyer", "requester_id": "buyer-123"}]


@pytest.fixture
def setup(monkeypatch, tmp_path):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(paths, "get_local_config_dir", lambda: str(tmp_path))
    key = "operator@example.com." + str(int(time.time()) + 86400) + "." + "a" * 64
    monkeypatch.setattr(user_accounts, "load_key", lambda: key)
    monkeypatch.setattr(user_accounts, "hub_url", lambda: "https://hub.example")
    monkeypatch.setenv("ACL_LIMITED_QA_ENV", "dev")
    monkeypatch.setenv("ACM_LIMITED_QA_URL", "https://maragents.cloud/webhook/acm-dev-test")
    monkeypatch.setenv("ACM_DEV_TOKEN", "d" * 48)
    central._blocked.clear()
    return key


def payload(**kw):
    return dict(version=1, environment="prod", enabled=True, token=TOKEN, requesters=ROWS, **kw)


def deliver(key, data=None, status=200):
    def http(method, url, headers, body):
        assert (method, url, body) == ("GET", "https://hub.example/v1/limited-qa-config", None)
        assert headers["Authorization"] == "Bearer " + key
        return status, {}, payload() if data is None else data
    central.sync(http, key)


def test_adoption_uses_prod_for_selected_buyer_not_operator(setup):
    deliver(setup)
    config = qa.load_config()
    assert config.environment == "prod"
    assert config.intake_url == "https://maragents.cloud/webhook/acm-prod-limited-qa"
    assert config.status_base_url == config.intake_url + "-status"
    assert qa.prod_requesters() == {"Example Buyer": "buyer-123"}
    assert qa._normalize_requester("Example Buyer", ["Example Buyer"], "prod") == "buyer-123"
    assert qa._headers(config) == {"Accept": "application/json", "Content-Type": "application/json", "X-ACM-PROD-Token": TOKEN}
    assert qa._idempotency_key(config.env, "id") == "acm-prod:id"
    assert TOKEN not in repr(config)
    assert TOKEN not in json.dumps(qa.availability())
    assert not (Path(paths.get_local_config_dir()) / ".env").exists()
    assert not (Path(paths.get_local_config_dir()) / "limited_qa_prod_requesters.json").exists()


def test_rotation_and_scrubbing(setup):
    deliver(setup)
    new = payload(); new["token"] = "new-token-" + "z" * 40
    new["requesters"] = [{"name": "Another Buyer", "requester_id": "buyer-456"}]
    deliver(setup, new)
    assert qa.load_config().token == new["token"]
    assert qa.prod_requesters() == {"Another Buyer": "buyer-456"}
    assert new["token"] not in token_vault.hide_configured_secrets(new["token"])
    if token_vault.available():
        assert new["token"].encode() not in central._path().read_bytes()


@pytest.mark.parametrize("status", [401, 403, 404, 500, 503, 302])
def test_managed_errors_never_fall_back_to_dev(setup, status):
    deliver(setup)
    deliver(setup, status=status)
    with pytest.raises(qa.LimitedQaConfigError): qa.load_config()
    with pytest.raises(qa.LimitedQaConfigError): qa.prod_requesters()
    assert not qa.availability()["enabled"]


def test_first_404_preserves_legacy(setup):
    deliver(setup, status=404)
    assert central.read() is None
    assert not central._path().exists()


@pytest.mark.parametrize("bad", [None, {}, {"enabled": True}, "secret", {"version": True, "environment": "prod", "enabled": True}])
def test_malformed_config_disables_without_secret_error(setup, bad):
    central.sync(lambda *a: (200, {}, bad), setup)
    with pytest.raises(ValueError, match="central PROD"): central.read()
    assert TOKEN not in token_vault.read_secret_text(central._path())


def test_offline_snapshot_expires_and_cannot_cross_sessions_or_hubs(setup, monkeypatch):
    deliver(setup)
    def offline(*args): raise OSError(TOKEN)
    central.sync(offline, setup)
    assert qa.load_config().environment == "prod"
    with monkeypatch.context() as m:
        m.setattr(central.time, "time", lambda: int(setup.rsplit(".", 2)[1]) + 1)
        with pytest.raises(qa.LimitedQaConfigError): qa.load_config()
    with monkeypatch.context() as m:
        m.setattr(user_accounts, "load_key", lambda: "other-user")
        with pytest.raises(qa.LimitedQaConfigError): qa.load_config()
    monkeypatch.setattr(user_accounts, "hub_url", lambda: "https://other.example")
    with pytest.raises(qa.LimitedQaConfigError): qa.load_config()


def test_disk_failure_blocks_dev_without_breaking_sync(setup, monkeypatch):
    monkeypatch.setattr(token_vault, "write_secret_text", lambda *a: (_ for _ in ()).throw(OSError(TOKEN)))
    deliver(setup)
    with pytest.raises(qa.LimitedQaConfigError): qa.load_config()


def test_explicit_disable_then_enable(setup):
    deliver(setup, {"version": 1, "environment": "prod", "enabled": False})
    with pytest.raises(qa.LimitedQaConfigError): qa.load_config()
    deliver(setup)
    assert qa.load_config().environment == "prod"


def test_invalid_mapping_and_dev_payload_rejected(setup):
    for field, value in [("environment", "dev"), ("token", "short"), ("requesters", []), ("requesters", ROWS * 2)]:
        bad = payload(); bad[field] = value
        deliver(setup, bad)
        assert not qa.availability()["enabled"]


def test_corrupt_managed_file_never_uses_local_dev(setup):
    central._path().write_text("broken", encoding="utf-8")
    assert not qa.availability()["enabled"]


def test_sync_entry_point_provisions_on_unchanged_accounts(setup, monkeypatch):
    monkeypatch.setattr(user_accounts, "load_state", lambda: {"etag": "same", "names": [], "sync_hidden": []})
    monkeypatch.setattr(user_accounts, "_ensure_library", lambda *a: None)
    monkeypatch.setattr(user_accounts, "_flush_step", lambda *a: {})
    monkeypatch.setattr(user_accounts, "_settings_step", lambda *a: {})
    monkeypatch.setattr(user_accounts, "_place_and_remember", lambda *a: None)
    def http(method, url, headers, body):
        if url.endswith("/v1/limited-qa-config"):
            return 200, {}, payload()
        assert url.endswith("/v1/my-accounts")
        return 304, {}, None
    result = user_accounts._sync_with_key(http, setup, web=True, token_provider=lambda: "")
    assert result["status"] == "not_modified"
    assert qa.load_config().environment == "prod"
    assert TOKEN not in json.dumps(result)


def test_transport_never_follows_redirects_or_accepts_large_response(setup, monkeypatch):
    import requests
    class Response:
        status_code = 302
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def iter_content(self, size): yield b"{}"
    def get(url, **kw):
        assert kw["allow_redirects"] is False
        assert kw["stream"] is True
        return Response()
    monkeypatch.setattr(requests, "get", get)
    central.sync(None, setup)
    assert not qa.availability()["enabled"]
    monkeypatch.setattr(Response, "iter_content", lambda *a: iter([b"x" * (central.MAX_BYTES + 1)]))
    assert central._http("GET", "https://hub.example", {}, None)[0] == 502


def test_request_keeps_mapping_and_token_together_during_rotation(setup):
    deliver(setup)
    config = qa.load_config()
    changed = payload(); changed["token"] = "rotated-" + "r" * 40
    changed["requesters"] = [{"name": "Example Buyer", "requester_id": "new-buyer-id"}]
    deliver(setup, changed)
    assert qa._normalize_requester("Example Buyer", ["Example Buyer"], "prod", config.requesters) == "buyer-123"
    assert config.token == TOKEN
    assert qa.load_config().requesters["Example Buyer"] == "new-buyer-id"


def test_sync_api_returns_safe_availability_on_304(setup, monkeypatch):
    from fastapi.testclient import TestClient
    from src.web import app as web_app
    def sync():
        deliver(setup)
        return {"ok": True, "status": "not_modified", "changed": False}
    monkeypatch.setattr(user_accounts, "sync", sync)
    response = TestClient(web_app.app, base_url="http://127.0.0.1:9090").post("/api/user-accounts/sync", json={})
    assert response.status_code == 200
    assert response.json()["limited_qa"] == {"enabled": True, "environment": "prod", "reason": ""}
    assert TOKEN not in response.text
    page = TestClient(web_app.app, base_url="http://127.0.0.1:9090").get("/limited-qa")
    assert "/static/user_accounts_sync.js" in page.text


@pytest.mark.parametrize("upstream", ["prod", "offline", "malformed", "missing", "generic404"])
def test_first_submit_checks_central_before_using_legacy_dev(setup, monkeypatch, upstream):
    from fastapi.testclient import TestClient
    from src.web import app as web_app
    monkeypatch.setattr(web_app, "_limited_qa_known_cms", lambda: ["Example Buyer"])
    monkeypatch.setattr(qa, "dev_requesters", lambda: {"Example Buyer": "legacy-buyer"})
    calls = []
    def http(*args):
        calls.append("central")
        if upstream == "offline": raise OSError("offline")
        if upstream == "missing": return 404, {}, {"error": "not configured"}
        if upstream == "generic404": return 404, {}, {"error": "not found"}
        return 200, {}, payload() if upstream == "prod" else {}
    monkeypatch.setattr(central, "_http", http)
    class Client:
        def submit(self, value):
            config = web_app._LQA_CONFIG.get()
            calls.append((config.environment, value["idempotency_key"], value["requester_id"]))
            return {"request_id": value["request_id"], "status": "accepted"}
    monkeypatch.setattr(web_app, "_limited_qa_client", Client)
    body = {"source_urls": ["https://source.example/landing"], "target_domain": "domain.com",
            "country": "Mexico", "facebook_account": None, "requester_id": "Example Buyer"}
    res = TestClient(web_app.app, base_url="http://127.0.0.1:9090").post("/api/limited-qa/requests", json=body)
    assert calls[0] == "central"
    if upstream in ("offline", "malformed", "generic404"):
        assert res.status_code == 503
        assert calls == ["central"]
    else:
        assert res.status_code == 202, res.text
        expected = "prod" if upstream == "prod" else "dev"
        assert calls[1][0] == expected
        assert calls[1][1].startswith("acm-" + expected + ":")
        assert calls[1][2] == ("buyer-123" if upstream == "prod" else "legacy-buyer")


def test_first_retry_checks_central_and_never_replays_dev_into_prod(setup, monkeypatch):
    import asyncio
    from src.web import app as web_app
    calls = []
    def http(*args):
        calls.append("central")
        return 200, {}, payload()
    monkeypatch.setattr(central, "_http", http)
    with pytest.raises(qa.LimitedQaOtherEnvironmentError):
        asyncio.run(web_app._limited_qa_resend({"environment": "dev", "request_id": "old-dev"}))
    assert calls == ["central"]

"""Synthetic Web synchronization and revision validators."""
from __future__ import annotations

from fastapi.testclient import TestClient

from src.web import app as web, my_buyers, operational_auth
from src.web.web_child import WebChildGuard
from tests.test_acl3370_operational_feed import EMAIL, current, rows  # noqa: F401


def test_conditional_fetch_never_reuses_revoked_scope_or_unavailable_state(current):
    state, calls = current
    state["state_status"] = 200
    guard = WebChildGuard(web.app, secret="synthetic-gateway", user=EMAIL)
    client = TestClient(guard, base_url="http://127.0.0.1:9090", headers={
        "x-acl-gateway": "synthetic-gateway", "x-acl-web-user": EMAIL, "x-acl-web-role": "buyer"})
    first = client.get("/api/operational-feed")
    tag = first.headers["etag"]
    same = client.get("/api/operational-feed", headers={"If-None-Match": tag})
    assert same.status_code == 304 and not same.content and same.headers["x-acl-synced-at"]
    assert len(calls) == 4  # Both current Hub reads are still required for each authorization decision.
    state["state_status"] = 503
    stalled = client.get("/api/operational-feed", headers={"If-None-Match": tag})
    assert stalled.status_code == 200 and stalled.headers["etag"] != tag
    assert stalled.json()["sync"]["state_available"] is False
    assert not any(rows(stalled.json())[0]["actions"].values())
    state["feed_status"] = 403
    revoked = client.get("/api/operational-feed", headers={"If-None-Match": tag})
    assert revoked.status_code == 403 and "groups" not in revoked.json()


def test_web_assignment_retry_uses_stable_actor_scoped_receipt_key(current, monkeypatch):
    sent = []
    def call(http, method, path, key, body):
        assert method == "POST" and path == "/v1/operational-assignment"
        sent.append(body)
        return 200, {"ok": True}
    monkeypatch.setattr(my_buyers, "_call", call)
    operation = {"action": "remove", "assignment_ref": "1" * 64}
    assert operational_auth.change_assignment(operation)[0] == 200
    operational_auth.change_assignment(dict(reversed(list(operation.items()))))
    operational_auth.change_assignment({**operation, "assignment_ref": "2" * 64})
    assert sent[0]["idempotency_key"] == sent[1]["idempotency_key"]
    assert sent[0]["idempotency_key"] != sent[2]["idempotency_key"]
    assert "idempotency_key" not in operation

"""ACM Web must never use local desktop Jcloud credentials."""
import json
from unittest.mock import Mock

import pytest

from src.web import limited_qa as qa, user_accounts


def test_web_relay(monkeypatch):
    monkeypatch.setenv("ACL_WEB_USER", "operator@example.org")
    monkeypatch.setenv("ACL_LIMITED_QA_ENV", "dev")
    monkeypatch.setenv("ACM_DEV_TOKEN", "d" * 40)
    monkeypatch.setenv("ACL_HUB_URL", "https://hub.example.org")
    monkeypatch.delenv("ACL_WEB_RELAY_KEY", raising=False)
    monkeypatch.setattr(user_accounts, "load_key", lambda: "web-session")
    with pytest.raises(qa.LimitedQaConfigError):
        qa.load_config()
    monkeypatch.setenv("ACL_WEB_RELAY_KEY", "r" * 40)
    get = Mock(return_value=Mock(status_code=200, content=json.dumps(
        {"version": 1, "requesters": [{"name": "Buyer", "requester_id": "id1"}]}).encode()))
    monkeypatch.setattr(qa.requests, "get", get)
    config = qa.submission_config()
    assert get.call_args.args == ("https://hub.example.org/v1/limited-qa-buyers",)
    assert get.call_args.kwargs["allow_redirects"] is False
    data = dict(source_urls=["https://site.org/"], country="Spain", target_domain="site.com", requester_id="Buyer")
    payload = qa.normalize_submission(data, environment=config.environment, requester_table=config.requesters,
                                      known_requesters=["Buyer"])
    session = Mock()
    session.post.return_value = session.get.return_value = Mock(status_code=200, json=lambda: {"status": "running"})
    client = qa.LimitedQaClient(config, session)
    client.submit(payload)
    client.status(payload["request_id"])
    assert payload["idempotency_key"] == "acm-prod:" + payload["request_id"]
    assert session.post.call_args.kwargs["json"] == {**payload, "requester_id": "id1", "buyer": "Buyer"}
    for call, suffix in [(session.post.call_args, ""), (session.get.call_args, "-status")]:
        assert call.args == ("https://hub.example.org/v1/limited-qa" + suffix,)
        assert call.kwargs["headers"] == {"Authorization": "Bearer web-session",
                                          "Content-Type": "application/json", "X-ACL-Web-Relay": "r" * 40}
        assert call.kwargs["allow_redirects"] is False
    get.return_value.status_code = 503
    with pytest.raises(qa.LimitedQaConfigError):
        qa.submission_config()

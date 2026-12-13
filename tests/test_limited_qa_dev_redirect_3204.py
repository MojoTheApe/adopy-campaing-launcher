"""ACL-3204: the Limited_QA DEV client never follows a redirect, so its token never leaves the DEV host.

Two real loopback HTTP servers: the "DEV automation" answers with a redirect to a second "elsewhere"
server, which must receive nothing. The configured https DEV URL is rewritten to the first loopback
server at the transport layer only; no other host is contacted.
"""
from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, urlunsplit

import pytest

# ACL-3164: the DEV Campaign Manager list comes from the generic BI map of tests/conftest.py.
pytestmark = pytest.mark.usefixtures("generic_cm_map")
import requests
from fastapi.testclient import TestClient
from requests.adapters import HTTPAdapter

from src.web import app as web_app
from src.web import limited_qa
from tests.test_limited_qa import DEV_TOKEN, DEV_URL, enable, submission

RID = "550e8400-e29b-41d4-a716-446655440000"
REDIRECTS = [301, 302, 303, 307, 308]
# 300, 304 and 399: no redirect requests would follow, but the whole 3xx range is refused the same way
ALL_3XX = [300, *REDIRECTS, 304, 399]


class _Server:
    """A loopback HTTP server that records every request and answers from ``answer(handler)``."""

    def __init__(self, answer):
        self.seen: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _handle(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                outer.seen.append({"method": self.command, "path": self.path,
                                   "headers": dict(self.headers.items()), "body": body})
                status, headers, payload = answer(self)
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = do_PUT = _handle

            def log_message(self, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class _ToLoopback(HTTPAdapter):
    """Sends requests for the configured DEV host to the loopback DEV server (transport only)."""

    def __init__(self, base: str):
        super().__init__()
        self.base = urlsplit(base)

    def send(self, request, **kwargs):
        parts = urlsplit(request.url)
        request.url = urlunsplit(("http", self.base.netloc, parts.path, parts.query, ""))
        return super().send(request, **kwargs)


@pytest.fixture
def servers():
    elsewhere = _Server(lambda h: (200, {"Content-Type": "application/json"}, b'{"status": "succeeded"}'))
    state = {"status": 302}
    dev = _Server(lambda h: (state["status"], {"Location": elsewhere.url + "/collect"}, b""))
    yield dev, elsewhere, state
    dev.close()
    elsewhere.close()


def _client(dev) -> limited_qa.LimitedQaClient:
    session = requests.Session()
    session.mount("https://" + urlsplit(DEV_URL).hostname, _ToLoopback(dev.url))
    return limited_qa.LimitedQaClient(limited_qa.load_config(), session)


@pytest.mark.parametrize("status", ALL_3XX)
def test_dev_submit_redirect_is_not_followed_and_is_ambiguous(monkeypatch, servers, status):
    enable(monkeypatch)
    dev, elsewhere, state = servers
    state["status"] = status
    with pytest.raises(limited_qa.LimitedQaUpstreamError) as caught:
        _client(dev).submit(limited_qa.normalize_submission(submission(), request_id=RID))
    assert caught.value.ambiguous is True and caught.value.status_code == 502
    assert str(caught.value) == ("The LP duplication automation (n8n DEV) answered with a redirect; it may or "
                                 "may not have the request. Retry uses the same request ID.")
    assert elsewhere.seen == []
    assert [r["method"] for r in dev.seen] == ["POST"] and dev.seen[0]["headers"]["X-ACM-DEV-Token"] == DEV_TOKEN
    assert DEV_TOKEN not in str(caught.value)


@pytest.mark.parametrize("status", ALL_3XX)
def test_dev_status_redirect_is_not_followed(monkeypatch, servers, status):
    enable(monkeypatch)
    dev, elsewhere, state = servers
    state["status"] = status
    with pytest.raises(limited_qa.LimitedQaUpstreamError) as caught:
        _client(dev).status(RID)
    assert caught.value.ambiguous is False and caught.value.status_code == 502
    assert str(caught.value) == "The DEV automation answered with a redirect, which is not followed."
    assert elsewhere.seen == []
    assert [r["method"] for r in dev.seen] == ["GET"]


def test_dev_routes_answer_like_prod_on_a_redirect(monkeypatch, servers):
    """Submit keeps the request as unknown (Retry, same IDs); a status read answers 502; nothing leaves."""
    enable(monkeypatch)
    dev, elsewhere, _ = servers
    monkeypatch.setattr(web_app, "_limited_qa_known_cms", lambda: [submission()["requester_id"]])
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: _client(dev))
    web_app._lqa_status_cache.clear()
    web_app._lqa_status_inflight.clear()
    client = TestClient(web_app.app, base_url="http://127.0.0.1:9090")
    created = client.post("/api/limited-qa/requests", json=submission())
    assert created.status_code == 202 and created.json()["status"] == "unknown"
    rid = created.json()["request_id"]
    stored = limited_qa.get_request(rid)
    assert stored["status"] == "unknown" and "Retry uses the same request ID" in stored["error"]
    limited_qa.save_request({**stored, "status": "running", "sent_at": stored["created_at"]})
    polled = client.get(f"/api/limited-qa/requests/{rid}")
    assert polled.status_code == 502 and "redirect, which is not followed" in polled.json()["error"]
    assert limited_qa.get_request(rid)["status"] == "running"  # a failed read leaves the record as it was
    assert elsewhere.seen == []
    assert [r["method"] for r in dev.seen] == ["POST", "GET"]
    assert all(r["headers"]["X-ACM-DEV-Token"] == DEV_TOKEN for r in dev.seen)
    assert DEV_TOKEN not in json.dumps(limited_qa.get_request(rid))


def test_dev_retry_and_repeated_press_on_a_redirect_keep_the_request_unknown(monkeypatch, servers):
    """The resend paths (Retry, a repeated press) send to the DEV host only and keep the IDs for later."""
    enable(monkeypatch)
    dev, elsewhere, _ = servers
    monkeypatch.setattr(web_app, "_limited_qa_known_cms", lambda: [submission()["requester_id"]])
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: _client(dev))
    client = TestClient(web_app.app, base_url="http://127.0.0.1:9090")
    created = client.post("/api/limited-qa/requests", json=submission(facebook_account="Doc533"))
    rid = created.json()["request_id"]
    assert created.json()["status"] == "unknown"
    retried = client.post(f"/api/limited-qa/requests/{rid}/retry", json={})
    assert retried.status_code == 502 and "Retry uses the same request ID" in retried.json()["error"]
    assert limited_qa.get_request(rid)["status"] == "unknown"
    again = client.post("/api/limited-qa/requests", json=submission(facebook_account="Doc533"))
    assert again.status_code == 200 and again.json()["duplicate_of_existing"] is True
    assert again.json()["request_id"] == rid and "redirect" in again.json()["resend_error"]
    assert elsewhere.seen == []
    bodies = [json.loads(r["body"]) for r in dev.seen]
    assert [r["method"] for r in dev.seen] == ["POST", "POST", "POST"]
    assert {b["request_id"] for b in bodies} == {rid} and {b["idempotency_key"] for b in bodies} == {"acm-dev:" + rid}


def test_dev_answer_without_redirect_still_works_over_http(monkeypatch):
    """A normal DEV answer is read as before (the same loopback setup, no redirect)."""
    enable(monkeypatch)
    dev = _Server(lambda h: (202, {"Content-Type": "application/json"}, b'{"status": "running"}'))
    try:
        answer = _client(dev).submit(limited_qa.normalize_submission(submission(), request_id=RID))
    finally:
        dev.close()
    assert answer == {"status": "running"} and len(dev.seen) == 1


def test_a_submit_redirect_is_logged_without_location_or_token(monkeypatch, servers, caplog):
    enable(monkeypatch)
    dev, elsewhere, _ = servers
    with caplog.at_level(logging.WARNING, logger=limited_qa.__name__):
        with pytest.raises(limited_qa.LimitedQaUpstreamError):
            _client(dev).submit(limited_qa.normalize_submission(submission(), request_id=RID))
    assert f"Limited_QA {RID}: the n8n DEV intake answered with a redirect (HTTP 302), not followed" in caplog.text
    assert elsewhere.url not in caplog.text and "/collect" not in caplog.text and DEV_TOKEN not in caplog.text

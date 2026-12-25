# -*- coding: utf-8 -*-
"""ACL-3296: Sentry HTTP breadcrumbs keep method, host and status, never the path or the query.

The real `sentry_sdk` and the real `acl_sentry.init` (with its `before_breadcrumb`); only the transport is
a double that keeps envelopes in a list. Hosts and paths are made up.
"""
from __future__ import annotations

import http.server
import json
import sys
import threading
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import sentry_sdk  # noqa: E402
from sentry_sdk.transport import Transport  # noqa: E402

from src import acl_sentry  # noqa: E402

WEBHOOK_PATH = "/webhook/acm-dev-made0up0path0777"
QUERY = "request_id=sample-request-31&case=made-up-case"


class ListTransport(Transport):
    def __init__(self, options=None):
        super().__init__(options)
        self.events: list[dict] = []

    def capture_envelope(self, envelope):
        event = envelope.get_event()
        if event is not None:
            self.events.append(event)

    def flush(self, timeout, callback=None):
        return None

    def kill(self):
        return None


def _clear_breadcrumbs():
    for scope in (sentry_sdk.get_isolation_scope(), sentry_sdk.get_current_scope(), sentry_sdk.get_global_scope()):
        scope.clear_breadcrumbs()


@pytest.fixture
def sentry(monkeypatch):
    _clear_breadcrumbs()
    transport = ListTransport()
    real_init = sentry_sdk.init

    def init_with_list(*args, **kwargs):
        kwargs["transport"] = transport
        return real_init(*args, **kwargs)

    monkeypatch.setenv("ACL_SENTRY_DSN", "https://public@o1.ingest.example.invalid/1")
    monkeypatch.setattr(acl_sentry, "_started", False)
    monkeypatch.setattr(acl_sentry, "_machine_tags", {})
    monkeypatch.setattr(sentry_sdk, "init", init_with_list)
    try:
        assert acl_sentry.init()
        assert sentry_sdk.get_client().options["before_breadcrumb"] is acl_sentry._before_breadcrumb
        yield transport
    finally:
        try:
            sentry_sdk.get_client().close()
        except Exception:
            pass
        real_init(dsn="")
        for key in ("machine", "machine_id"):
            sentry_sdk.get_global_scope().remove_tag(key)
        _clear_breadcrumbs()


@pytest.fixture
def webhook():
    """A local server that answers every POST with 202, like an intake that accepted the request."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(202)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


def _http_crumbs(event):
    return [c for c in (event.get("breadcrumbs") or {}).get("values", []) if c.get("type") == "http"]


def _post_urllib(url):
    with urllib.request.urlopen(urllib.request.Request(url, data=b"{}", method="POST"), timeout=5) as answer:
        return answer.status


def _post_requests(url):
    import requests

    return requests.post(url, data=b"{}", timeout=5).status_code


def _post_httpx(url):
    import httpx

    return httpx.post(url, content=b"{}", timeout=5).status_code


@pytest.mark.parametrize("post", [_post_urllib, _post_requests, _post_httpx], ids=["urllib", "requests", "httpx"])
def test_a_webhook_request_keeps_host_method_and_status_but_not_path_or_query(sentry, webhook, post):
    assert post(f"http://127.0.0.1:{webhook}{WEBHOOK_PATH}?{QUERY}") == 202
    # Recorded already redacted (before_breadcrumb), not only cleaned when an event leaves (before_send).
    stored = json.dumps(list(sentry_sdk.get_isolation_scope()._breadcrumbs), default=str)
    assert "made0up0path0777" not in stored and "sample-request-31" not in stored and "127.0.0.1" in stored, stored
    sentry_sdk.capture_message("ACL-3296 sample event")
    assert len(sentry.events) == 1, sentry.events
    event = sentry.events[0]
    crumbs = _http_crumbs(event)
    assert len(crumbs) >= 1, event.get("breadcrumbs")
    data = crumbs[0]["data"]
    assert data["http.method"] == "POST"
    assert data["http.response.status_code"] == 202
    assert data["url"].startswith(f"http://127.0.0.1:{webhook}"), data
    blob = json.dumps(event, ensure_ascii=False)
    # Unique parts only: the word "webhook" is also in this test's own name, which pytest puts in sys.argv.
    for secret in ("/webhook/acm-dev", "made0up0path0777", "sample-request-31", "made-up-case"):
        assert secret not in blob, secret


@pytest.mark.parametrize("url, expected", [
    # An outside API keeps its first path segment (the API version), nothing after it.
    ("https://api.example.test/v19.0/act_1234567890/campaigns?fields=id", "https://api.example.test/v19.0/<hidden>"),
    ("https://api.example.test/v2/files", "https://api.example.test/v2/<hidden>"),
    ("https://api.example.test/status", "https://api.example.test/status"),
    ("https://api.example.test/", "https://api.example.test"),
    # A first segment that looks like an identifier is hidden too.
    ("https://api.example.test/user0012345/profile", "https://api.example.test/<hidden>"),
    # Internal hosts (n8n, hub, loopback) keep only scheme, host and port.
    ("https://n8n.maragents.cloud/webhook/acm-prod-limited-qa", "https://n8n.maragents.cloud/<hidden>"),
    ("https://acl-hub.sample.workers.dev/api/events", "https://acl-hub.sample.workers.dev/<hidden>"),
    ("http://localhost:35000/api/v2/profile/open", "http://localhost:35000/<hidden>"),
    # Credentials in the address never survive.
    ("https://user:pw@api.example.test/v1/x", "https://api.example.test/v1/<hidden>"),
    ("not a url", "<hidden>"),
    # A query alone is hidden too, on outside and internal hosts.
    ("https://api.example.test?x=1", "https://api.example.test/<hidden>"),
    ("https://n8n.maragents.cloud?token=x", "https://n8n.maragents.cloud/<hidden>"),
    # Token-like first segments (mixed case, digits, long) are hidden; only plain words and versions stay.
    ("https://api.example.test/AbCdEfGhIjKlMnOp/x", "https://api.example.test/<hidden>"),
    ("https://api.example.test/a1b2c3d4e5f6a7b8c9d0/x", "https://api.example.test/<hidden>"),
    ("https://api.example.test/webhook-ab12cd-ef34gh", "https://api.example.test/<hidden>"),
    # Hosts: IPv6 keeps its brackets, a trailing dot and Sentry's own [Filtered] userinfo do not break it.
    ("http://[2001:db8::1]:8080/x/y", "http://[2001:db8::1]:8080/x/<hidden>"),
    ("http://[::1]:8080/x", "http://[::1]:8080/<hidden>"),
    ("https://api.example.test./v1/a", "https://api.example.test/v1/<hidden>"),
    ("https://[Filtered]:[Filtered]@api.example.test/v1/a", "https://api.example.test/v1/<hidden>"),
    ("http://0.0.0.0:9000/a", "http://0.0.0.0:9000/<hidden>"),
    # A relative request path (urllib3 logs it this way).
    ("/v19.0/act_123/ads?access_token=x", "/v19.0/<hidden>"),
])
def test_redacted_url_shapes(url, expected):
    assert acl_sentry.redact_url(url) == expected


def test_an_internal_host_from_the_machine_configuration_is_internal(monkeypatch):
    monkeypatch.setenv("ACL_LIMITED_QA_INTAKE_URL", "https://intake.sample-internal.test/webhook/acm-dev-x")
    assert acl_sentry.redact_url("https://intake.sample-internal.test/v1/files") == "https://intake.sample-internal.test/<hidden>"


def test_query_fragment_and_url_in_a_message_are_hidden():
    crumb = acl_sentry._before_breadcrumb({
        "type": "http", "category": "httplib", "message": "GET https://api.example.test/v1/a/b?x=1 failed",
        "data": {"url": "https://api.example.test/v1/a/b", "http.method": "GET", "http.query": "x=1",
                 "http.fragment": "frag", "http.response.status_code": 404, "reason": "Not Found"}}, {})
    assert crumb["data"] == {"url": "https://api.example.test/v1/<hidden>", "http.method": "GET",
                             "http.query": "<hidden>", "http.fragment": "<hidden>",
                             "http.response.status_code": 404, "reason": "Not Found"}
    assert crumb["message"] == "GET https://api.example.test/v1/<hidden> failed"


def test_other_breadcrumbs_pass_unchanged():
    crumb = {"type": "log", "category": "src.web", "message": "Plain log line", "data": {}}
    assert acl_sentry._before_breadcrumb(dict(crumb), {}) == crumb


def test_before_send_also_redacts_http_breadcrumbs_already_on_the_event():
    event = acl_sentry._before_send({"breadcrumbs": {"values": [
        {"type": "http", "category": "httplib",
         "data": {"url": "https://api.example.test/v1/a/b", "http.query": "x=1"}}]}}, {})
    data = event["breadcrumbs"]["values"][0]["data"]
    assert data["url"] == "https://api.example.test/v1/<hidden>" and data["http.query"] == "<hidden>"


def test_an_http_client_log_line_loses_paths_and_queries():
    # urllib3's retry warning arrives through the logging integration with its logger name as category.
    crumb = acl_sentry._before_breadcrumb({
        "type": "log", "category": "urllib3.connectionpool", "level": "warning",
        "message": "Retrying (Retry(total=2)) after connection broken: /v19.0/act_123/ads?access_token=sample"}, {})
    assert "act_123" not in crumb["message"] and "access_token" not in crumb["message"]
    assert crumb["message"].endswith("/v19.0/<hidden>")


def test_any_log_line_loses_a_url_and_a_labelled_request_path():
    crumb = acl_sentry._before_breadcrumb({
        "type": "log", "category": "src.web.sample",
        "message": "intake failed: Max retries exceeded with url: /webhook/acm-dev-x?case=7 (see https://h.example.test/a/b?c=d)"}, {})
    assert "acm-dev-x" not in crumb["message"] and "case=7" not in crumb["message"] and "c=d" not in crumb["message"]
    assert "url: /webhook/<hidden>" in crumb["message"] and "https://h.example.test/a/<hidden>" in crumb["message"]


def test_span_style_url_keys_are_redacted_too():
    crumb = acl_sentry._before_breadcrumb({"type": "http", "data": {
        "url.full": "https://api.example.test/v1/a/b?t=1", "url.query": "t=1", "url.fragment": "f"}}, {})
    assert crumb["data"] == {"url.full": "https://api.example.test/v1/<hidden>", "url.query": "<hidden>",
                             "url.fragment": "<hidden>"}


def test_redaction_is_idempotent():
    once = acl_sentry._before_breadcrumb({"type": "http", "message": "GET https://api.example.test/v1/a?b=c",
                                          "data": {"url": "https://api.example.test/v1/a"}}, {})
    twice = acl_sentry._before_breadcrumb({**once, "data": dict(once["data"])}, {})
    assert twice == once


def test_a_failing_redaction_drops_the_breadcrumb_and_the_event(monkeypatch):
    # Not cleaned means not kept: returning the raw breadcrumb or event here would send the full URL.
    def boom(_url):
        raise RuntimeError("redaction failed")

    monkeypatch.setattr(acl_sentry, "redact_url", boom)
    assert acl_sentry._before_breadcrumb({"type": "http", "data": {"url": "https://x.example.test/a/b"}}, {}) is None
    event = {"breadcrumbs": {"values": [{"type": "http", "data": {"url": "https://x.example.test/a/b"}}]}}
    assert acl_sentry._before_send(event, {}) is None


@pytest.mark.parametrize("message, gone, kept", [
    # Any scheme, and protocol-relative addresses.
    ("Failed GET wss://hub.example.test/ws/abc?token=1", ("abc", "token=1"), ("wss://hub.example.test/ws/<hidden>",)),
    ("ftp://files.example.test/drop/case-77.zip", ("case-77",), ("ftp://files.example.test/drop/<hidden>",)),
    ("fetch //cdn.example.test/files/case-31?y=2", ("case-31", "y=2"), ("fetch //cdn.example.test/files/<hidden>",)),
    # A quoted label.
    ('posted url="/webhook/abc" and url: "/hook/def?x=1"', ("webhook/abc", "hook/def", "x=1"), ()),
    # Trailing punctuation stays outside the address, and a harmless first word is kept.
    ("(see https://api.example.test/status) or https://api.example.test/v1/a.", (),
     ("(see https://api.example.test/status)", "https://api.example.test/v1/<hidden>.")),
])
def test_any_breadcrumb_message_loses_url_paths(message, gone, kept):
    crumb = acl_sentry._before_breadcrumb({"type": "log", "category": "src.web.sample", "message": message}, {})
    for piece in gone:
        assert piece not in crumb["message"], (piece, crumb["message"])
    for piece in kept:
        assert piece in crumb["message"], (piece, crumb["message"])


def test_an_http_logger_message_loses_a_scheme_less_address():
    crumb = acl_sentry._before_breadcrumb({"type": "log", "category": "urllib3.connectionpool",
                                          "message": "GET graph.example.test/v1/act_9/ads?b=1 (/status) 3/4 done"}, {})
    assert "act_9" not in crumb["message"] and "b=1" not in crumb["message"], crumb["message"]
    assert "graph.example.test/v1/<hidden>" in crumb["message"] and "(/status)" in crumb["message"]
    assert "3/4 done" in crumb["message"]


def test_other_text_fields_of_an_http_breadcrumb_lose_urls():
    crumb = acl_sentry._before_breadcrumb({"type": "http", "data": {
        "url": "https://api.example.test/v1/a", "reason": "see https://h.example.test/x/y?z=1", "http.method": "GET"}}, {})
    assert crumb["data"]["reason"] == "see https://h.example.test/x/<hidden>"
    assert crumb["data"]["http.method"] == "GET"


def test_paths_and_ratios_in_ordinary_text_survive():
    text = r"Saved C:\Users\sample\file.txt and C:/Users/sample/x.json, 3/4 done, text/html, src/acl_sentry.py"  # linux-ok: Windows paths as sample text, never touched on disk
    for category in ("src.web.sample", "urllib3.connectionpool"):
        crumb = acl_sentry._before_breadcrumb({"type": "log", "category": category, "message": text}, {})
        assert crumb["message"] == text, (category, crumb["message"])


@pytest.mark.parametrize("url, expected", [
    # A long first segment is hidden even when it is a plain word.
    ("https://api.example.test/abcdefghijklmnopqrstuvwxyz/x", "https://api.example.test/<hidden>"),
    # A port that is not a number makes the whole address unreadable: hidden.
    ("https://h.example.test:abc/x", "<hidden>"),
    # The whole loopback range is internal.
    ("http://127.0.0.2:9000/a", "http://127.0.0.2:9000/<hidden>"),
    ("http://[::ffff:127.0.0.1]:9000/a", "http://[::ffff:127.0.0.1]:9000/<hidden>"),
])
def test_more_redacted_url_shapes(url, expected):
    assert acl_sentry.redact_url(url) == expected


@pytest.mark.parametrize("message, gone", [
    ("GET host.example.test:8443/v1/act_9?t=1 failed", ("act_9", "t=1")),
    ("GET 10.0.0.5/v1/act_9?x=1 failed", ("act_9", "x=1")),
    ("GET [::1]:8080/a/b?x=1 failed", ("/b", "x=1")),
])
def test_an_http_logger_message_loses_paths_after_a_port_or_an_ip_host(message, gone):
    crumb = acl_sentry._before_breadcrumb({"type": "log", "category": "urllib3.connectionpool", "message": message}, {})
    for piece in gone:
        assert piece not in crumb["message"], (piece, crumb["message"])
    assert crumb["message"].endswith(" failed")

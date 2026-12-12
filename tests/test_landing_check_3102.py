"""ACL-3102: the landing check (src/web/landing_check.py) — pure, never raises, never poisons the CDN.

No network: an autouse fixture makes every real HTTP/DNS call raise; the tests pass a fake session and a
fake resolver. Made-up domains only.
"""
from __future__ import annotations

import socket
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from src.web import landing_check as lc

DOMAIN = "example-landing.test"
URL = f"https://lp.{DOMAIN}/offer/index.html?utm=1"
PUBLIC_IP = "93.184.216.34"


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a test reached the real network")

    monkeypatch.setattr(requests.Session, "request", refuse)
    monkeypatch.setattr(requests, "request", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


def test_real_network_is_blocked_in_this_module():
    with pytest.raises(AssertionError, match="real network"):
        requests.Session().get("https://lp.example-landing.test/")


class _Body:
    def __get__(self, obj, owner):
        raise AssertionError("the body was read")


class FakeResponse:
    content = _Body()
    text = _Body()

    def __init__(self, status, headers=None):
        self.status_code = status
        self.headers = requests.structures.CaseInsensitiveDict(headers or {})
        self.closed = False

    def iter_content(self, *args, **kwargs):
        raise AssertionError("the body was read")

    def json(self):
        raise AssertionError("the body was read")

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class FakeSession:
    """Answers GETs from a list (or a callable); records url, headers and options of every call."""

    def __init__(self, answers):
        self.answers = answers
        self.calls: list[dict] = []
        self.trust_env = True
        self.closed = False

    def get(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        answer = self.answers(url) if callable(self.answers) else self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def close(self):
        self.closed = True


def resolver(mapping=None):
    def resolve(host):
        return (mapping or {}).get(host, [PUBLIC_IP])
    return resolve


def check(answers, url=URL, domain=DOMAIN, **kwargs):
    session = answers if isinstance(answers, FakeSession) else FakeSession(answers)
    kwargs.setdefault("resolve", resolver())
    return lc.check_landing(url, domain, session=session, **kwargs), session


def _query(url):
    return parse_qs(urlsplit(url).query)


# ── results ────────────────────────────────────────────────────────────────────────────────────


def test_200_is_ok():
    result, session = check([FakeResponse(200), FakeResponse(200)])
    assert result["state"] == "ok" and result["http_status"] == 200 and result["url"] == URL
    assert len(session.calls) == 2


def test_404_is_not_ready_and_no_second_request():
    result, session = check([FakeResponse(404, {"CF-Cache-Status": "MISS"})])
    assert (result["state"], result["http_status"]) == ("not_ready", 404)
    assert len(session.calls) == 1  # a plain GET now would put the 404 into the CDN cache


@pytest.mark.parametrize("status", [403, 410, 500, 503, 304, 199])
def test_any_non_2xx_origin_answer_sends_no_plain_request(status):
    result, session = check([FakeResponse(status)])
    assert (result["state"], result["http_status"]) == ("not_ready", status)
    assert len(session.calls) == 1 and "acl_check" in _query(session.calls[0]["url"])


def test_first_request_has_cache_buster_second_has_none():
    _, session = check([FakeResponse(200), FakeResponse(200)])
    first, second = session.calls
    buster = _query(first["url"])["acl_check"]
    assert len(buster) == 1 and len(buster[0]) == 12 and int(buster[0], 16) >= 0
    assert _query(first["url"])["utm"] == ["1"]
    assert first["headers"]["Cache-Control"] == "no-cache"
    assert second["url"] == URL and "Cache-Control" not in second["headers"]
    for call in session.calls:
        assert call["headers"]["User-Agent"] == "ACL-landing-check/1" and call["headers"]["Accept"] == "text/html"


def test_cache_buster_is_new_for_every_check():
    _, one = check([FakeResponse(404)])
    _, two = check([FakeResponse(404)])
    assert _query(one.calls[0]["url"])["acl_check"] != _query(two.calls[0]["url"])["acl_check"]


def test_origin_200_visitor_404_is_cdn_stale():
    result, _ = check([FakeResponse(200), FakeResponse(404, {"CF-Cache-Status": "HIT", "Age": "720"})])
    assert (result["state"], result["http_status"]) == ("cdn_stale", 404)
    assert result["cdn"] == {"cache_status": "HIT", "age": 720}


@pytest.mark.parametrize("headers, cdn", [
    ({"CF-Cache-Status": "<b>HIT</b>", "Age": "-3"}, {"cache_status": None, "age": None}),
    ({"CF-Cache-Status": "EXPIREDTOOLONG", "Age": "99999999999"}, {"cache_status": None, "age": None}),
    ({}, {"cache_status": None, "age": None}),
], ids=["markup", "too-long", "none"])
def test_cdn_headers_are_validated(headers, cdn):
    result, _ = check([FakeResponse(200), FakeResponse(404, headers)])
    assert result["cdn"] == cdn


def test_timeout_is_error():
    result, _ = check([requests.ReadTimeout("slow")])
    assert (result["state"], result["reason"]) == ("error", "timeout")


def test_tls_failure_is_not_ready_ssl():
    result, _ = check([requests.exceptions.SSLError("bad certificate")])
    assert (result["state"], result["reason"]) == ("not_ready", "ssl")


def test_network_error_is_error():
    result, _ = check([requests.ConnectionError("down")])
    assert (result["state"], result["reason"]) == ("error", "network")


def test_unexpected_exception_is_error_and_not_raised(caplog):
    result, _ = check([RuntimeError("bug")])
    assert (result["state"], result["reason"]) == ("error", "internal")
    assert "landing check" in caplog.text


def test_dns_failure_is_error_without_request():
    def resolve(host):
        raise socket.gaierror("no such host")
    result, session = check([], resolve=resolve)
    assert (result["state"], result["reason"]) == ("error", "dns") and session.calls == []


# ── redirects ──────────────────────────────────────────────────────────────────────────────────


def test_redirect_within_domain_then_200_is_ok():
    answers = [FakeResponse(301, {"Location": f"https://{DOMAIN}/offer/"}), FakeResponse(200),
               FakeResponse(302, {"Location": f"/offer/"}), FakeResponse(200)]
    result, session = check(answers)
    assert result["state"] == "ok"
    assert urlsplit(session.calls[1]["url"]).netloc == DOMAIN and "acl_check" in _query(session.calls[1]["url"])
    assert "acl_check" not in _query(session.calls[3]["url"])


def test_redirect_to_other_site_is_not_ready_without_following():
    result, session = check([FakeResponse(302, {"Location": "https://other-site.test/x?token=1"})])
    assert (result["state"], result["reason"], result["location_host"]) == (
        "not_ready", "redirect_elsewhere", "other-site.test")
    assert len(session.calls) == 1


def test_more_than_three_redirects():
    hop = FakeResponse(302, {"Location": "/again"})
    result, session = check(lambda url: FakeResponse(302, {"Location": "/again"}))
    assert (result["state"], result["reason"]) == ("not_ready", "too_many_redirects")
    assert len(session.calls) == 4  # the first answer and three followed hops
    assert hop.status_code == 302


@pytest.mark.parametrize("location", ["http://127.0.0.1/x", "https://lp.example-landing.test:8443/x",
                                      "ftp://lp.example-landing.test/x", "https://user:pw@lp.example-landing.test/"],
                         ids=["ip", "port", "scheme", "userinfo"])
def test_redirect_to_unsafe_url_is_not_requested(location):
    result, session = check([FakeResponse(302, {"Location": location})])
    assert result["state"] == "not_ready" and result["reason"] in {"redirect_unsafe", "redirect_elsewhere"}
    assert len(session.calls) == 1


def test_redirect_to_a_private_address_is_not_requested():
    resolve = resolver({f"inner.{DOMAIN}": ["10.0.0.5"]})
    result, session = check([FakeResponse(302, {"Location": f"https://inner.{DOMAIN}/"})], resolve=resolve)
    assert (result["state"], result["reason"]) == ("not_ready", "redirect_unsafe") and len(session.calls) == 1


def test_redirect_without_location():
    result, session = check([FakeResponse(302, {})])
    assert (result["state"], result["reason"]) == ("not_ready", "bad_redirect") and len(session.calls) == 1


def test_location_with_cache_buster_is_replaced():
    result, session = check([FakeResponse(302, {"Location": "/offer/?acl_check=aaaaaaaaaaaa&b=2"}),
                             FakeResponse(404)])
    second = _query(session.calls[1]["url"])
    assert len(second["acl_check"]) == 1 and second["acl_check"] != ["aaaaaaaaaaaa"] and second["b"] == ["2"]


# ── URL safety (no request at all) ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("url, reason", [
    ("javascript:alert(1)", "unsafe_url"),
    ("file:///etc/passwd", "unsafe_url"),
    ("ftp://lp.example-landing.test/", "unsafe_url"),
    ("data:text/html,hi", "unsafe_url"),
    ("//lp.example-landing.test/", "unsafe_url"),
    ("https://user:pw@lp.example-landing.test/", "unsafe_url"),
    ("https://lp.example-landing.test:8080/", "unsafe_url"),
    ("https://93.184.216.34/", "unsafe_url"),
    ("https://[::1]/", "unsafe_url"),
    ("https://localhost/", "outside_domain"),
    ("https://other-site.test/", "outside_domain"),
    ("https://evil-example-landing.test/", "outside_domain"),
    ("https://example-landing.test.evil.test/", "outside_domain"),
    ("not a url", "unsafe_url"),
    ("", "unsafe_url"),
], ids=lambda value: value if isinstance(value, str) and len(value) < 40 else None)
def test_unsafe_urls_are_skipped_without_request(url, reason):
    result, session = check([], url=url)
    assert (result["state"], result["reason"]) == ("skipped", reason)
    assert session.calls == []


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.5", "::1", "169.254.169.254", "192.168.1.2"])
def test_private_dns_answer_is_skipped(address):
    result, session = check([], resolve=resolver({f"lp.{DOMAIN}": [PUBLIC_IP, address]}))
    assert (result["state"], result["reason"]) == ("skipped", "unsafe_url") and session.calls == []


def test_domain_root_and_case_are_accepted():
    result, _ = check([FakeResponse(200), FakeResponse(200)], url=f"https://{DOMAIN.upper()}./", domain=DOMAIN)
    assert result["state"] == "ok"


# ── request options, body, budget ──────────────────────────────────────────────────────────────


def test_body_is_never_read_and_responses_are_closed():
    responses = [FakeResponse(200), FakeResponse(200)]
    check(list(responses))
    assert all(r.closed for r in responses)


def test_timeouts_and_flags():
    _, session = check([FakeResponse(200), FakeResponse(200)])
    for call in session.calls:
        assert call["allow_redirects"] is False and call["stream"] is True
        assert call["timeout"] == (3.05, 8)


def test_budget_stops_new_requests():
    now = [0.0]

    def clock():
        return now[0]

    def answer(url):
        now[0] += 15
        return FakeResponse(200)

    results = lc.check_urls([URL, f"https://b.{DOMAIN}/", f"https://c.{DOMAIN}/"], DOMAIN,
                            session=FakeSession(answer), resolve=resolver(), clock=clock, budget_s=20)
    assert results[0]["state"] == "ok"  # two GETs: 30 s spent
    assert [r["state"] for r in results[1:]] == ["error", "error"]
    assert {r["reason"] for r in results[1:]} == {"timeout"}


def test_read_timeout_never_exceeds_the_budget_left():
    now = [0.0]
    session = FakeSession([FakeResponse(200), FakeResponse(200)])
    lc.check_urls([URL], DOMAIN, session=session, resolve=resolver(), clock=lambda: now[0], budget_s=5)
    assert session.calls[0]["timeout"] == (3.05, 5)


def test_only_first_ten_urls():
    urls = [f"https://p{i}.{DOMAIN}/" for i in range(12)]
    results = lc.check_urls(urls, DOMAIN, session=FakeSession(lambda url: FakeResponse(200)), resolve=resolver())
    assert [r["url"] for r in results] == urls[:10]


def test_no_proxy_env_used(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    created = []

    class Recording(FakeSession):
        def __init__(self):
            super().__init__(lambda url: FakeResponse(200))
            created.append(self)

    monkeypatch.setattr(lc.requests, "Session", Recording)
    lc.check_urls([URL], DOMAIN, resolve=resolver())
    assert len(created) == 1 and created[0].trust_env is False and created[0].closed is True


def test_non_list_urls_and_non_string_items():
    assert lc.check_urls("https://x", DOMAIN, session=FakeSession([]), resolve=resolver()) == []
    results = lc.check_urls([None, 5], DOMAIN, session=FakeSession([]), resolve=resolver())
    assert [r["state"] for r in results] == ["skipped", "skipped"]


# ── aggregate ──────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("states, expected", [
    (["ok", "ok"], "ok"),
    (["ok", "skipped"], "skipped"),
    (["ok", "error", "skipped"], "error"),
    (["cdn_stale", "error"], "cdn_stale"),
    (["error", "not_ready", "cdn_stale"], "not_ready"),
    ([], "skipped"),
])
def test_aggregate_order(states, expected):
    assert lc.aggregate([{"state": s} for s in states]) == expected


# ── due() ──────────────────────────────────────────────────────────────────────────────────────

NOW = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)


def _iso(delta_s):
    return (NOW + timedelta(seconds=delta_s)).isoformat()


def _record(**changes):
    row = {"status": "succeeded", "result_urls": [URL], "target_domain": DOMAIN,
           "ready_seen_at": _iso(-60), "completed_at": _iso(-60)}
    row.update(changes)
    return row


@pytest.mark.parametrize("record, manual, last, expected", [
    (_record(), False, None, True),                                               # first check, in window
    (_record(status="mixed"), False, None, True),
    (_record(status="failed"), False, None, False),                               # failed never
    (_record(status="running"), True, None, False),
    (_record(result_urls=[]), True, None, False),
    (_record(landing_check={"state": "ok", "checked_at": _iso(-120)}), True, None, False),   # ok: nothing left
    (_record(landing_check={"state": "not_ready", "checked_at": _iso(-10)}), False, None, False),  # throttled
    (_record(landing_check={"state": "not_ready", "checked_at": _iso(-31)}), False, None, True),
    (_record(landing_check={"state": "not_ready", "checked_at": _iso(-31)}), False, _iso(-5), False),  # memory
    (_record(ready_seen_at=_iso(-1801), landing_check={"state": "not_ready", "checked_at": _iso(-60)}),
     False, None, False),                                                         # window over: manual only
    (_record(ready_seen_at=_iso(-1801), landing_check={"state": "not_ready", "checked_at": _iso(-60)}),
     True, None, True),
    (_record(ready_seen_at=_iso(-1801), landing_check={"state": "not_ready", "checked_at": _iso(-10)}),
     True, None, False),                                                          # manual is throttled too
    (_record(ready_seen_at=None, completed_at=_iso(-6 * 86400)), False, None, True),   # pre-upgrade, once
    (_record(ready_seen_at=None, completed_at=_iso(-8 * 86400)), False, None, False),  # older than 7 days
    (_record(ready_seen_at=None, completed_at=_iso(-8 * 86400)), True, None, True),
    (_record(ready_seen_at="garbage", completed_at=None), False, None, False),         # unreadable: manual only
    (_record(ready_seen_at="garbage", completed_at=None), True, None, True),
], ids=lambda value: None)
def test_due_table(record, manual, last, expected):
    last_attempt = datetime.fromisoformat(last) if last else None
    assert lc.due(record, NOW, manual=manual, last_attempt=last_attempt) is expected


def test_window_uses_ready_seen_at_when_n8n_has_no_completed_at():
    record = _record(completed_at=None, ready_seen_at=_iso(-120), landing_check={"state": "not_ready",
                                                                                "checked_at": _iso(-60)})
    assert lc.due(record, NOW) is True
    assert lc.auto(record, NOW) is True
    assert lc.auto({**record, "ready_seen_at": _iso(-1900)}, NOW) is False


def test_next_at_is_thirty_seconds_after_the_last_attempt():
    record = _record(landing_check={"state": "not_ready", "checked_at": _iso(-10)})
    assert lc.next_at(record, NOW) == _iso(20)
    assert lc.next_at(record, NOW, last_attempt=NOW) == _iso(30)

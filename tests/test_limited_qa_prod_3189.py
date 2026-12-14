"""ACL-3189: Limited_QA PROD next to DEV — env choice, PROD allowlist/header/token, CM list, history.

No network: a real ``requests.Session`` with a capturing adapter (no socket) or the route stubs.
The PROD token here is fake; tests assert it never reaches the browser, logs, history or texts.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

# ACL-3164: Keitaro and DEV Campaign Manager names come from the generic BI map of tests/conftest.py.
pytestmark = pytest.mark.usefixtures("generic_cm_map")
import requests
from fastapi.testclient import TestClient
from requests.adapters import BaseAdapter

from config import paths, token_vault
from src.keitaro import client as keitaro
from src.web import app as web_app
from src.web import limited_qa
from tests.test_limited_qa import CM, CM_ID, DEV_TOKEN, DEV_URL, clear, enable, submission

PROD_URL = "https://maragents.cloud/webhook/acm-prod-limited-qa"
PROD_STATUS_URL = PROD_URL + "-status"
PROD_TOKEN = "p" * 20 + "FAKEPRODTOKEN" + "q" * 20
PROD_VARS = ("ACM_PROD_TOKEN", "ACM_PROD_LIMITED_QA_URL")
CM_A, CM_A_ID = "Test Manager A", "test.a"
CM_B, CM_B_ID = "Test Manager B", "cm-0007"
KNOWN = [CM, CM_A, CM_B, "Other Manager"]
RID = "550e8400-e29b-41d4-a716-446655440000"
MAPPING = {"version": 1, "requesters": [{"name": CM_A, "requester_id": CM_A_ID},
                                        {"name": CM_B, "requester_id": CM_B_ID}]}


def _mapping_path() -> Path:
    return Path(paths.get_limited_qa_prod_requesters_path())


def write_mapping(value=MAPPING, raw: bytes | None = None) -> Path:
    path = _mapping_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw if raw is not None else json.dumps(value).encode("utf-8"))
    return path


@pytest.fixture(autouse=True)
def _no_mapping_left(monkeypatch):
    monkeypatch.setattr(limited_qa, "_prod_requesters_cache", None)
    monkeypatch.setattr(limited_qa, "_prod_requesters_warned", None)
    yield
    _mapping_path().unlink(missing_ok=True)
    web_app._lqa_status_cache.clear()
    web_app._lqa_status_inflight.clear()


def clear_all(monkeypatch):
    clear(monkeypatch)
    for name in PROD_VARS:
        monkeypatch.delenv(name, raising=False)


def enable_prod(monkeypatch, mapping=MAPPING):
    clear_all(monkeypatch)
    monkeypatch.setenv("ACL_LIMITED_QA_ENV", "prod")
    monkeypatch.setenv("ACM_PROD_TOKEN", PROD_TOKEN)
    if mapping is not None:
        write_mapping(mapping)


class CaptureAdapter(BaseAdapter):
    """Records every prepared request; answers from a queue (Response tuples or exceptions)."""

    def __init__(self, answers=None):
        super().__init__()
        self.seen: list[requests.PreparedRequest] = []
        self.answers = list(answers or [])

    def send(self, request, **kwargs):
        self.seen.append(request)
        answer = self.answers.pop(0) if self.answers else (200, {"status": "running"})
        if isinstance(answer, BaseException):
            raise answer
        status, body = answer[0], answer[1]
        headers = answer[2] if len(answer) > 2 else {}
        response = requests.Response()
        response.status_code = status
        response._content = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        response.headers.update({"Content-Type": "application/json", **headers})
        response.request = request
        response.url = request.url
        return response

    def close(self):
        pass


def session_with(adapter: CaptureAdapter) -> requests.Session:
    session = requests.Session()
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


_RealClient = limited_qa.LimitedQaClient


def use_session(monkeypatch, adapter: CaptureAdapter) -> TestClient:
    """The app's own client factory runs (review F6); only the transport is the capturing adapter."""
    session = session_with(adapter)
    monkeypatch.setattr(limited_qa, "LimitedQaClient", lambda config, _session=None: _RealClient(config, session))
    monkeypatch.setattr(web_app, "_limited_qa_known_cms", lambda: KNOWN)
    return TestClient(web_app.app, base_url="http://127.0.0.1:9090")


def _custom_headers(request: requests.PreparedRequest) -> dict[str, str]:
    defaults = requests.utils.default_headers()
    return {k: v for k, v in request.headers.items() if defaults.get(k) != v and k != "Content-Length"}


# ── A1: explicit environment, fail closed, per-env allowlist / token ───────────────────────────


@pytest.mark.parametrize("value", [None, "", "staging", "dev2", "production"])
def test_env_missing_or_unknown_is_off(monkeypatch, value):
    enable_prod(monkeypatch)
    monkeypatch.setenv("ACL_LIMITED_QA_INTAKE_URL", DEV_URL)
    monkeypatch.setenv("ACL_LIMITED_QA_TOKEN", DEV_TOKEN)
    if value is None:
        monkeypatch.delenv("ACL_LIMITED_QA_ENV")
    else:
        monkeypatch.setenv("ACL_LIMITED_QA_ENV", value)
    state = limited_qa.availability()
    assert state == {"enabled": False, "environment": "",
                     "reason": "LP duplication is disabled: ACL_LIMITED_QA_ENV must be dev or prod."}
    with pytest.raises(limited_qa.LimitedQaConfigError, match="must be dev or prod"):
        limited_qa.load_config()


@pytest.mark.parametrize("value", ["prod", "PROD ", " Prod"])
def test_prod_is_chosen_explicitly_and_uses_the_fixed_paths(monkeypatch, value):
    enable_prod(monkeypatch)
    monkeypatch.setenv("ACL_LIMITED_QA_ENV", value)
    config = limited_qa.load_config()
    assert (config.environment, config.intake_url, config.token) == ("prod", PROD_URL, PROD_TOKEN)
    assert config.status_base_url == PROD_STATUS_URL
    assert limited_qa.availability() == {"enabled": True, "environment": "prod", "reason": ""}
    monkeypatch.setenv("ACM_PROD_LIMITED_QA_URL", PROD_URL)  # optional, must be exactly the fixed URL
    assert limited_qa.load_config().intake_url == PROD_URL


@pytest.mark.parametrize("url", [
    "https://n8n.maragents.cloud/webhook/acm-prod-limited-qa",  # the DEV n8n host
    "https://evil.example/webhook/acm-prod-limited-qa",
    "http://maragents.cloud/webhook/acm-prod-limited-qa",
    "https://maragents.cloud:8443/webhook/acm-prod-limited-qa",
    "https://maragents.cloud:443/webhook/acm-prod-limited-qa",
    "https://user@maragents.cloud/webhook/acm-prod-limited-qa",
    "https://maragents.cloud/webhook/acm-prod-limited-qa?x=1",
    "https://maragents.cloud/webhook/acm-prod-limited-qa#f",
    "https://maragents.cloud/webhook/acm-prod-limited-qa/",
    "https://maragents.cloud/webhook/acm-prod-limited-qa-x",
    "https://maragents.cloud/webhook/acm-prod-limited-qa-status",
    "https://maragents.cloud/webhook/acm-dev-0123456789abcdef",
    DEV_URL,
])
def test_prod_rejects_any_other_url(monkeypatch, url):
    enable_prod(monkeypatch)
    monkeypatch.setenv("ACM_PROD_LIMITED_QA_URL", url)
    with pytest.raises(limited_qa.LimitedQaConfigError, match="PROD n8n webhook URL is not trusted"):
        limited_qa.load_config()
    assert limited_qa.availability()["enabled"] is False


@pytest.mark.parametrize("url", [PROD_URL, PROD_STATUS_URL,
                                 "https://n8n.maragents.cloud/webhook/acm-prod-limited-qa"])
def test_dev_rejects_a_prod_url(monkeypatch, url):
    enable(monkeypatch)
    monkeypatch.setenv("ACL_LIMITED_QA_INTAKE_URL", url)
    with pytest.raises(limited_qa.LimitedQaConfigError, match="DEV n8n webhook URL is not trusted"):
        limited_qa.load_config()


def test_prod_ignores_the_dev_variables(monkeypatch):
    clear_all(monkeypatch)
    write_mapping()
    monkeypatch.setenv("ACL_LIMITED_QA_ENV", "prod")
    for name, value in (("ACL_LIMITED_QA_INTAKE_URL", DEV_URL), ("ACM_LIMITED_QA_URL", DEV_URL),
                        ("ACL_LIMITED_QA_TOKEN", DEV_TOKEN), ("ACM_DEV_TOKEN", DEV_TOKEN)):
        monkeypatch.setenv(name, value)
    with pytest.raises(limited_qa.LimitedQaConfigError, match="PROD integration token is missing"):
        limited_qa.load_config()
    monkeypatch.setenv("ACM_PROD_TOKEN", PROD_TOKEN)
    config = limited_qa.load_config()
    assert (config.intake_url, config.token) == (PROD_URL, PROD_TOKEN)


def test_dev_ignores_the_prod_variables(monkeypatch):
    clear_all(monkeypatch)
    monkeypatch.setenv("ACL_LIMITED_QA_ENV", "dev")
    monkeypatch.setenv("ACM_PROD_TOKEN", PROD_TOKEN)
    monkeypatch.setenv("ACM_PROD_LIMITED_QA_URL", PROD_URL)
    with pytest.raises(limited_qa.LimitedQaConfigError, match="DEV n8n webhook URL is not trusted"):
        limited_qa.load_config()
    monkeypatch.setenv("ACL_LIMITED_QA_INTAKE_URL", DEV_URL)
    with pytest.raises(limited_qa.LimitedQaConfigError, match="DEV integration token is missing"):
        limited_qa.load_config()
    monkeypatch.setenv("ACL_LIMITED_QA_TOKEN", DEV_TOKEN)
    adapter = CaptureAdapter()
    limited_qa.LimitedQaClient(limited_qa.load_config(), session_with(adapter)).submit(
        limited_qa.normalize_submission(submission()))
    assert adapter.seen[0].url == DEV_URL
    assert PROD_TOKEN not in repr(dict(adapter.seen[0].headers)) + adapter.seen[0].body.decode()


@pytest.mark.parametrize("token", ["", "short", "__placeholder_" + "x" * 40])
def test_prod_needs_a_real_token(monkeypatch, token):
    enable_prod(monkeypatch)
    monkeypatch.setenv("ACM_PROD_TOKEN", token)
    with pytest.raises(limited_qa.LimitedQaConfigError, match="PROD integration token is missing"):
        limited_qa.load_config()


def test_config_repr_never_shows_the_token(monkeypatch):
    enable_prod(monkeypatch)
    assert PROD_TOKEN not in repr(limited_qa.load_config())


# ── A2: PROD sends only X-ACM-PROD-Token; DEV byte for byte ─────────────────────────────────────

#: Recorded from origin/main 9a13e935f (before ACL-3189) with this adapter and these inputs
#: (RID is the RFC 4122 example UUID the secret scan accepts; re-recorded in review round 3).
_DEV_GOLDEN_BODY = (
    b'{"request_id": "550e8400-e29b-41d4-a716-446655440000", "idempotency_key": '
    b'"acm-dev:550e8400-e29b-41d4-a716-446655440000", "source_urls": ["https://source.example/landing"], '
    b'"target_domain": "domain.com", "country": "Mexico", "facebook_account": null, "requester_id": "alex.alpha"}')
_DEV_GOLDEN_HEADERS = {
    "User-Agent": requests.utils.default_user_agent(), "Accept-Encoding": "gzip, deflate",
    "Accept": "application/json", "Connection": "keep-alive", "Content-Type": "application/json",
    "X-ACM-DEV-Token": DEV_TOKEN, "X-ACM-DEV-Environment": "dev",
}


def test_dev_request_unchanged_byte_for_byte(monkeypatch):
    enable(monkeypatch)
    write_mapping()  # a PROD list on the machine changes nothing in DEV
    monkeypatch.setenv("ACM_PROD_TOKEN", PROD_TOKEN)
    adapter = CaptureAdapter()
    client = limited_qa.LimitedQaClient(limited_qa.load_config(), session_with(adapter))
    client.submit(limited_qa.normalize_submission(submission(), request_id=RID))
    client.status(RID)
    post, get = adapter.seen
    assert (post.method, post.url, dict(post.headers), post.body) == (
        "POST", DEV_URL, {**_DEV_GOLDEN_HEADERS, "Content-Length": "280"}, _DEV_GOLDEN_BODY)
    assert list(post.headers) == [*_DEV_GOLDEN_HEADERS, "Content-Length"]
    assert (get.method, get.url, dict(get.headers), get.body) == (
        "GET", f"{DEV_URL}-status?request_id={RID}", _DEV_GOLDEN_HEADERS, None)


def test_dev_session_arguments_unchanged(monkeypatch):
    """The DEV session call keeps its arguments; ACL-3204 adds only ``allow_redirects=False`` (as PROD)."""
    from tests.test_limited_qa import FakeSession

    enable(monkeypatch)
    fake = FakeSession()
    client = limited_qa.LimitedQaClient(limited_qa.load_config(), fake)
    client.submit(limited_qa.normalize_submission(submission(), request_id=RID))
    client.status(RID)
    assert [(m, u, sorted(k)) for m, u, k in fake.calls] == [
        ("POST", DEV_URL, ["allow_redirects", "headers", "json", "timeout"]),
        ("GET", DEV_URL + "-status", ["allow_redirects", "headers", "params", "timeout"])]
    assert fake.calls[0][2]["timeout"] == (3.05, 35) and fake.calls[1][2]["timeout"] == (3.05, 20)
    assert fake.calls[0][2]["allow_redirects"] is False and fake.calls[1][2]["allow_redirects"] is False


def test_prod_headers_are_exact(monkeypatch):
    enable_prod(monkeypatch)
    adapter = CaptureAdapter()
    client = limited_qa.LimitedQaClient(limited_qa.load_config(), session_with(adapter))
    payload = limited_qa.normalize_submission(submission(requester_id=CM_A), request_id=RID, environment="prod")
    client.submit(payload)
    client.status(RID)
    post, get = adapter.seen
    expected = {"Accept": "application/json", "Content-Type": "application/json", "X-ACM-PROD-Token": PROD_TOKEN}
    assert (post.method, post.url, _custom_headers(post)) == ("POST", PROD_URL, expected)
    assert (get.method, get.url, _custom_headers(get)) == ("GET", f"{PROD_STATUS_URL}?request_id={RID}", expected)
    for request in (post, get):
        assert not [k for k in request.headers if k.lower().startswith("x-acm-dev")]
        assert PROD_TOKEN not in (request.body or b"").decode()
    assert json.loads(post.body) == payload


@pytest.mark.parametrize("call", ["submit", "status"])
def test_prod_redirect_is_not_followed(monkeypatch, call):
    enable_prod(monkeypatch)
    adapter = CaptureAdapter([(302, b"", {"Location": "https://evil.example/collect"})])
    client = limited_qa.LimitedQaClient(limited_qa.load_config(), session_with(adapter))
    with pytest.raises(limited_qa.LimitedQaUpstreamError, match="redirect") as caught:
        if call == "submit":
            client.submit(limited_qa.normalize_submission(submission(requester_id=CM_A), environment="prod"))
        else:
            client.status(RID)
    assert len(adapter.seen) == 1 and adapter.seen[0].url.startswith(PROD_URL)
    assert caught.value.ambiguous is (call == "submit")
    assert PROD_TOKEN not in str(caught.value)


# ── A3: the PROD token is a vault secret and never leaks ───────────────────────────────────────


def test_acm_prod_token_is_a_protected_secret_key(monkeypatch):
    assert token_vault.is_secret_env_key("ACM_PROD_TOKEN")
    assert not token_vault.is_secret_env_key("ACM_PROD_LIMITED_QA_URL")
    monkeypatch.setenv("ACM_PROD_TOKEN", PROD_TOKEN)
    monkeypatch.setattr(token_vault, "_secrets_cache", None)  # the snapshot is cached for a few seconds
    assert PROD_TOKEN in token_vault.configured_secret_values()
    assert token_vault.hide_configured_secrets(f"x {PROD_TOKEN} y") == "x <hidden> y"


def test_protected_prod_token_is_decrypted_before_use(monkeypatch):
    monkeypatch.setattr(token_vault, "unprotect_bytes", lambda data: PROD_TOKEN.encode())
    env = {"ACM_PROD_TOKEN": token_vault.ENV_PREFIX + "YWJj"}
    assert token_vault.decrypt_environment(env) == []
    assert env["ACM_PROD_TOKEN"] == PROD_TOKEN


def _leak_places(client: TestClient, caplog) -> str:
    history = Path(limited_qa.get_local_config_dir()) / "limited_qa_requests_dev.json"
    parts = [client.get("/limited-qa").text, client.get("/api/limited-qa/requests").text, caplog.text,
             history.read_text(encoding="utf-8") if history.exists() else ""]
    return "\n".join(parts)


def test_prod_token_absent_everywhere(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    enable_prod(monkeypatch)
    echo = f"bad token {PROD_TOKEN}"
    adapter = CaptureAdapter([
        # 1: accepted, every text field echoes the token
        (202, {"status": "running", "error": echo, "jira_status": echo, "stage": PROD_TOKEN,
               "result_items": [{"index": 0, "error": echo, "reason": {"message": echo}}]}),
        (200, {"status": "running", "error": {"message": echo}, "jira_status": PROD_TOKEN,
               "jira_issue_key": "MAR-1", "jira_issue_url": f"https://x.atlassian.net/browse/MAR-1?{PROD_TOKEN}",
               "result_items": [{"error": 12345, "reason": echo}]}),
        (403, {"error": echo}),                       # 3: status 403 echo
        (500, f"<html>{PROD_TOKEN}</html>".encode()),  # 4: status non-JSON
        requests.ReadTimeout(f"read timeout {PROD_TOKEN}"),       # 5: status timeout
        requests.ConnectionError(f"no route {PROD_TOKEN}"),       # 6: status unreachable
        requests.ReadTimeout(f"submit timeout {PROD_TOKEN}"),     # 7: second submit ambiguous
        (403, {"error": echo}),                       # 8: retry rejected with the echo
        requests.ConnectionError(f"retry down {PROD_TOKEN}"),     # 9: retry unreachable
    ])
    client = use_session(monkeypatch, adapter)
    texts = []
    created = client.post("/api/limited-qa/requests", json=submission(requester_id=CM_A))
    assert created.status_code == 202
    rid = created.json()["request_id"]
    texts.append(created.text)
    for _ in range(5):
        web_app._lqa_status_cache.clear()
        texts.append(client.get(f"/api/limited-qa/requests/{rid}").text)
    second = client.post("/api/limited-qa/requests", json=submission(
        requester_id=CM_A, target_domain="other.com", facebook_account="Doc533 EC"))
    assert second.json()["status"] == "unknown"
    texts.append(second.text)
    rid2 = second.json()["request_id"]
    for _ in range(2):
        texts.append(client.post(f"/api/limited-qa/requests/{rid2}/retry", json={}).text)
    assert len(adapter.seen) == 9
    joined = "\n".join(texts) + _leak_places(client, caplog)
    assert PROD_TOKEN not in joined and "FAKEPRODTOKEN" not in joined
    assert "<hidden>" in joined  # the echo was scrubbed, not just dropped


# ── A4: requester_id from the machine's PROD Campaign Manager list ─────────────────────────────


def test_prod_maps_the_requester_from_the_machine_list(monkeypatch):
    enable_prod(monkeypatch)
    adapter = CaptureAdapter()
    client = use_session(monkeypatch, adapter)
    for name, rid in ((CM_A, CM_A_ID), (CM_B, CM_B_ID)):
        response = client.post("/api/limited-qa/requests", json=submission(requester_id=name, target_domain=f"{rid[-1]}.com"))
        assert response.status_code == 202
        assert json.loads(adapter.seen[-1].body)["requester_id"] == rid
        stored = limited_qa.get_request(response.json()["request_id"])
        assert (stored["environment"], stored["requester_id"], stored["requester_name"]) == ("prod", rid, name)


@pytest.mark.parametrize("name", ["Other Manager", CM])  # in the stats, not in the PROD list (CM is DEV-only)
def test_prod_unmapped_requester_is_refused_before_any_call(monkeypatch, name):
    enable_prod(monkeypatch)
    adapter = CaptureAdapter()
    client = use_session(monkeypatch, adapter)
    response = client.post("/api/limited-qa/requests", json=submission(requester_id=name))
    assert response.status_code == 400
    assert response.json()["error"] == "This Campaign Manager is not set up for LP duplication yet."
    assert adapter.seen == [] and limited_qa.list_requests() == []


@pytest.mark.parametrize("raw", [
    None,  # missing
    b"not json",
    json.dumps({**MAPPING, "version": 2}).encode(),
    json.dumps({"version": 1, "requesters": []}).encode(),
    json.dumps({"version": 1, "requesters": ["x"]}).encode(),
    json.dumps({"version": 1, "requesters": [{"name": CM_A, "requester_id": "a"},
                                             {"name": CM_A.upper(), "requester_id": "b"}]}).encode(),
    json.dumps({"version": 1, "requesters": [{"name": CM_A, "requester_id": "a"},
                                             {"name": CM_B, "requester_id": "a"}]}).encode(),
    json.dumps({"version": 1, "requesters": [{"name": CM_A, "requester_id": "bad id!"}]}).encode(),
    json.dumps({"version": 1, "requesters": [{"name": "x" * 101, "requester_id": "a"}]}).encode(),
    json.dumps({"version": 1, "requesters": [{"name": CM_A, "requester_id": f"a{i}"} for i in range(101)]}).encode(),
])
def test_prod_is_off_when_the_list_is_missing_or_invalid(monkeypatch, caplog, raw):
    enable_prod(monkeypatch, mapping=None)
    if raw is not None:
        write_mapping(raw=raw)
    caplog.set_level(logging.WARNING)
    for _ in range(3):
        state = limited_qa.availability()
    assert state == {"enabled": False, "environment": "prod", "reason":
                     "LP duplication is disabled: the PROD Campaign Manager list is missing or invalid."}
    warnings = [r for r in caplog.records if "PROD Campaign Manager list" in r.getMessage()]
    assert len(warnings) == 1  # once per file state, not on every render
    assert "limited_qa_prod_requesters.json" in warnings[0].getMessage()
    assert CM_A not in caplog.text and "bad id" not in caplog.text


def test_prod_list_with_bom_and_spaces_is_read(monkeypatch):
    enable_prod(monkeypatch, mapping=None)
    raw = json.dumps({"version": 1, "requesters": [{"name": "  Test   Manager A ", "requester_id": CM_A_ID}]})
    write_mapping(raw=b"\xef\xbb\xbf" + raw.encode())
    assert limited_qa.prod_requesters() == {CM_A: CM_A_ID}
    assert limited_qa.normalize_submission(submission(requester_id="test manager a"),
                                           environment="prod")["requester_id"] == CM_A_ID


def test_prod_list_is_read_only_when_the_file_changes(monkeypatch):
    enable_prod(monkeypatch)
    reads = []
    real = limited_qa._parse_prod_requesters
    monkeypatch.setattr(limited_qa, "_parse_prod_requesters", lambda raw: reads.append(1) or real(raw))
    monkeypatch.setattr(limited_qa, "_prod_requesters_cache", None)
    for _ in range(3):
        assert limited_qa.availability()["enabled"] is True
    assert len(reads) == 1
    write_mapping({"version": 1, "requesters": [{"name": CM_A, "requester_id": "test.a2"}]})
    assert limited_qa.prod_requesters() == {CM_A: "test.a2"}
    assert len(reads) == 2


def test_prod_retry_requires_an_id_of_the_prod_list(monkeypatch):
    enable_prod(monkeypatch)
    stored = {**submission(), "requester_id": CM_ID}  # a DEV id stored by an older request
    with pytest.raises(limited_qa.LimitedQaValidationError, match="not set up"):
        limited_qa.normalize_submission(stored, request_id=RID, environment="prod")
    value = limited_qa.normalize_submission({**stored, "requester_id": CM_A_ID}, request_id=RID, environment="prod")
    assert value["requester_id"] == CM_A_ID


def test_dev_keeps_its_own_table(monkeypatch):
    enable(monkeypatch)
    write_mapping()
    assert limited_qa.normalize_submission(submission())["requester_id"] == CM_ID
    with pytest.raises(limited_qa.LimitedQaValidationError, match="not set up"):
        limited_qa.normalize_submission(submission(requester_id=CM_A))
    with pytest.raises(limited_qa.LimitedQaValidationError, match="not set up"):
        limited_qa.normalize_submission(submission(requester_id=CM_A_ID))


# ── A5: facebook_account, stable IDs, PROD prefix ──────────────────────────────────────────────


@pytest.mark.parametrize("account, sent", [(None, None), ("", None), ("Doc533 EC", "Doc533")])
def test_prod_facebook_account_is_the_selected_one_or_null(monkeypatch, account, sent):
    enable_prod(monkeypatch)
    adapter = CaptureAdapter()
    client = use_session(monkeypatch, adapter)
    response = client.post("/api/limited-qa/requests", json=submission(requester_id=CM_A, facebook_account=account))
    assert response.status_code == 202
    body = json.loads(adapter.seen[0].body)
    assert body["facebook_account"] == sent
    assert set(body) == {"request_id", "idempotency_key", "source_urls", "target_domain", "country",
                         "facebook_account", "requester_id"}


def test_idempotency_key_prefix_per_environment(monkeypatch):
    enable_prod(monkeypatch)
    prod = limited_qa.normalize_submission(submission(requester_id=CM_A), request_id=RID, environment="prod")
    assert prod["idempotency_key"] == "acm-prod:" + RID == limited_qa.PROD_IDEMPOTENCY_PREFIX + RID
    assert limited_qa.normalize_submission(submission(), request_id=RID)["idempotency_key"] == "acm-dev:" + RID


def test_a_key_of_the_other_environment_is_refused(monkeypatch):
    enable_prod(monkeypatch)
    with pytest.raises(limited_qa.LimitedQaValidationError, match="Idempotency key"):
        limited_qa.normalize_submission(submission(requester_id=CM_A), request_id=RID,
                                        idempotency_key="acm-dev:" + RID, environment="prod")
    with pytest.raises(limited_qa.LimitedQaValidationError, match="Idempotency key"):
        limited_qa.normalize_submission(submission(), request_id=RID, idempotency_key="acm-prod:" + RID)


def test_prod_resend_keeps_request_id_and_idempotency_key(monkeypatch):
    enable_prod(monkeypatch)
    adapter = CaptureAdapter([requests.ReadTimeout("slow"), requests.ConnectionError("down"),
                              (202, {"status": "running"})])
    client = use_session(monkeypatch, adapter)
    first = client.post("/api/limited-qa/requests", json=submission(requester_id=CM_A))
    assert first.status_code == 202 and first.json()["status"] == "unknown"
    rid = first.json()["request_id"]
    assert client.post(f"/api/limited-qa/requests/{rid}/retry", json={}).status_code == 502
    again = client.post(f"/api/limited-qa/requests/{rid}/retry", json={})
    assert again.status_code == 202 and again.json()["status"] == "running"
    bodies = [json.loads(r.body) for r in adapter.seen]
    assert len(bodies) == 3 and bodies[0] == bodies[1] == bodies[2]
    assert bodies[0]["request_id"] == rid and bodies[0]["idempotency_key"] == "acm-prod:" + rid
    assert all(r.url == PROD_URL for r in adapter.seen)


# ── A6: status answers are handled the same in DEV and PROD ────────────────────────────────────

_STATUS_CASES = {
    "403 json": (403, {"error": "forbidden"}),
    "403 non-json": (403, b"Forbidden"),
    "404 request_not_found": (404, {"error": "request_not_found"}),
    "timeout": requests.ReadTimeout("slow"),
    "unreachable": requests.ConnectionError("down"),
}


def _status_outcome(monkeypatch, env: str, answer) -> tuple:
    if env == "prod":
        enable_prod(monkeypatch)
        requester, environment = CM_A, "prod"
    else:
        enable(monkeypatch)
        requester, environment = CM, "dev"
    web_app._lqa_status_cache.clear()
    row = limited_qa.normalize_submission(submission(requester_id=requester), environment=environment)
    stored = {**row, "payload": dict(row), "status": "running", "created_at": "2026-12-10T10:00:00+00:00",
              "sent_at": "2026-12-10T10:00:01+00:00"}
    if env == "prod":
        stored["environment"] = "prod"
    limited_qa.save_request(stored)
    adapter = CaptureAdapter([answer])
    client = use_session(monkeypatch, adapter)
    response = client.get(f"/api/limited-qa/requests/{row['request_id']}")
    after = limited_qa.get_request(row["request_id"])
    url = adapter.seen[0].url.split("?")[0]
    assert url == (PROD_STATUS_URL if env == "prod" else DEV_URL + "-status")
    text = response.json().get("error", "")
    for label in ("The LP duplication automation (n8n)", "The DEV automation", "PROD", "DEV"):
        text = text.replace(label, "<ENV>")
    return response.status_code, text, after["status"], after.get("error")


@pytest.mark.parametrize("case", list(_STATUS_CASES))
def test_status_answers_are_the_same_in_dev_and_prod(monkeypatch, case):
    dev = _status_outcome(monkeypatch, "dev", _STATUS_CASES[case])
    prod = _status_outcome(monkeypatch, "prod", _STATUS_CASES[case])
    assert dev == prod
    assert dev[0] == 502 and dev[2] == "running"  # a failed read leaves the record as it was


# ── A7: the flow is unchanged; rows of the other environment ───────────────────────────────────


def _flow(monkeypatch, env: str) -> list[tuple]:
    if env == "prod":
        enable_prod(monkeypatch)
        requester = CM_A
    else:
        enable(monkeypatch)
        requester = CM
    adapter = CaptureAdapter([
        (202, {"status": "running", "jira_issue_key": "MAR-7"}),
        (200, {"status": "succeeded", "result_urls": ["https://domain.com/p"], "completed_at": "2026-12-10T10:02:00+00:00"}),
        requests.ReadTimeout("slow"),
        (202, {"status": "running"}),
    ])
    client = use_session(monkeypatch, adapter)
    steps = []
    page = client.get("/limited-qa")
    steps.append(("page", page.status_code, 'id="limited-qa-form"' in page.text))
    created = client.post("/api/limited-qa/requests", json=submission(requester_id=requester))
    steps.append(("submit", created.status_code, created.json()["status"], sorted(created.json())))
    rid = created.json()["request_id"]
    polled = client.get(f"/api/limited-qa/requests/{rid}")
    steps.append(("poll", polled.status_code, polled.json()["status"], sorted(polled.json())))
    ambiguous = client.post("/api/limited-qa/requests", json=submission(requester_id=requester, target_domain="b.com"))
    steps.append(("ambiguous", ambiguous.status_code, ambiguous.json()["status"], sorted(ambiguous.json())))
    retried = client.post(f"/api/limited-qa/requests/{ambiguous.json()['request_id']}/retry", json={})
    steps.append(("retry", retried.status_code, retried.json()["status"], sorted(retried.json())))
    listed = client.get("/api/limited-qa/requests")
    steps.append(("list", listed.status_code, [r["status"] for r in listed.json()["requests"]]))
    return steps


def test_the_desktop_flow_is_the_same_in_dev_and_prod(monkeypatch):
    dev = _flow(monkeypatch, "dev")
    Path(limited_qa.get_local_config_dir(), "limited_qa_requests_dev.json").unlink()
    prod = _flow(monkeypatch, "prod")
    extra = {"environment", "requester_name"}  # PROD rows only (R6)
    for d, p in zip(dev, prod):
        assert d[:3] == p[:3]
        if len(d) == 4:
            assert sorted(set(p[3]) - extra) == d[3] and extra <= set(p[3])
    assert dev[-1] == prod[-1] == ("list", 200, ["running", "succeeded"])


@pytest.mark.parametrize("env, badge", [("dev", True), ("prod", False), ("off", False)])
def test_page_shows_the_dev_badge_only_in_dev(monkeypatch, env, badge):
    {"dev": enable, "prod": enable_prod, "off": clear_all}[env](monkeypatch)
    page = TestClient(web_app.app, base_url="http://localhost").get("/limited-qa")
    assert page.status_code == 200
    assert ('<span class="dev">DEV</span>' in page.text) is badge


def test_dev_history_row_has_no_environment_field(monkeypatch):
    enable(monkeypatch)
    client = use_session(monkeypatch, CaptureAdapter())
    rid = client.post("/api/limited-qa/requests", json=submission()).json()["request_id"]
    raw = json.loads((Path(limited_qa.get_local_config_dir()) / "limited_qa_requests_dev.json").read_text("utf-8"))
    row = next(r for r in raw["requests"] if r["request_id"] == rid)
    assert "environment" not in row and "requester_name" not in row


@pytest.mark.parametrize("sent_to, now", [("dev", "prod"), ("prod", "dev")])
def test_a_row_of_the_other_environment_is_never_polled_resent_or_a_duplicate(monkeypatch, sent_to, now):
    account = "Doc533 EC"
    setup = {"dev": enable, "prod": enable_prod}
    setup[sent_to](monkeypatch)
    requester = CM_A if sent_to == "prod" else CM
    extra = {"environment": "prod"} if sent_to == "prod" else {}
    running = limited_qa.normalize_submission(submission(facebook_account=account, requester_id=requester),
                                              environment=sent_to)
    limited_qa.save_request({**running, **extra, "payload": dict(running), "status": "running",
                             "created_at": "2026-12-10T09:00:00+00:00", "sent_at": "2026-12-10T09:00:01+00:00"})
    unknown = limited_qa.normalize_submission(submission(target_domain="u.com", requester_id=requester),
                                              environment=sent_to)
    limited_qa.save_request({**unknown, **extra, "payload": dict(unknown), "status": "unknown",
                             "created_at": "2026-12-10T08:00:00+00:00"})
    setup[now](monkeypatch)
    write_mapping()
    adapter = CaptureAdapter()
    client = use_session(monkeypatch, adapter)
    was, this = sent_to.upper(), now.upper()

    for rid in (running["request_id"], unknown["request_id"]):
        polled = client.get(f"/api/limited-qa/requests/{rid}")
        assert polled.status_code == 200
        body = polled.json()
        # shown as finished without a result: no spinner, no Retry that cannot work, no further polls
        assert (body["status"], body["terminal"], body["other_environment"]) == ("failed", True, True)
        assert body["error"] == (f"This request was sent to the {was} automation; its status is no longer "
                                 "checked here. Create the landing pages again to send a new request.")
        retry = client.post(f"/api/limited-qa/requests/{rid}/retry", json={})
        assert retry.status_code == 409
        assert retry.json()["error"] == f"This request was sent to the {was} automation and cannot be resent to {this}."
    assert adapter.seen == []
    assert limited_qa.get_request(running["request_id"])["status"] == "running"  # stored as it was
    assert limited_qa.get_request(unknown["request_id"])["status"] == "unknown"

    # the same account, domain and sources here: neither a duplicate nor busy
    again = client.post("/api/limited-qa/requests", json=submission(
        requester_id=CM_A if now == "prod" else CM, facebook_account=account))
    assert again.status_code == 202 and "duplicate_of_existing" not in again.json()
    assert again.json()["request_id"] != running["request_id"] and len(adapter.seen) == 1
    assert adapter.seen[0].url == (PROD_URL if now == "prod" else DEV_URL)
    listed = {r["request_id"]: r for r in client.get("/api/limited-qa/requests").json()["requests"]}
    assert listed[running["request_id"]]["status"] == listed[unknown["request_id"]]["status"] == "failed"
    assert listed[again.json()["request_id"]].get("other_environment") is None


def test_a_finished_row_of_the_other_environment_is_shown_as_stored(monkeypatch):
    enable(monkeypatch)
    row = limited_qa.normalize_submission(submission())
    limited_qa.save_request({**row, "payload": dict(row), "status": "succeeded", "result_urls": ["https://domain.com/p"],
                             "created_at": "2026-12-10T09:00:00+00:00"})
    enable_prod(monkeypatch)
    adapter = CaptureAdapter()
    body = use_session(monkeypatch, adapter).get(f"/api/limited-qa/requests/{row['request_id']}").json()
    assert body["status"] == "succeeded" and body["result_urls"] == ["https://domain.com/p"]
    assert "other_environment" not in body and adapter.seen == []


def test_sidebar_renders_when_the_prod_list_is_broken(monkeypatch):
    from tests.test_limited_qa import _sidebar_link_block

    enable_prod(monkeypatch, mapping=None)
    write_mapping(raw=b"{broken")
    block = web_app.templates.env.from_string(_sidebar_link_block())
    assert 'display:none' in block.render()
    write_mapping()
    assert 'href="/limited-qa"' in block.render() and 'display:none' not in block.render()


def test_prod_rows_get_a_buyer_and_keitaro_manager_by_name(monkeypatch):
    """R6: a PROD requester_id in a non-name form still finds the Keitaro manager via the CM name."""
    monkeypatch.setitem(keitaro.MANAGERS, "TMB", {"team": "Test"})
    monkeypatch.setattr(keitaro, "_cm_names", lambda: {"TMB": CM_B})  # ACL-3164: names come from the map
    real_code_for = keitaro.code_for
    monkeypatch.setattr(keitaro, "code_for", lambda value: "TMB" if value == CM_B else real_code_for(value))
    row = {"request_id": RID, "requester_id": CM_B_ID, "requester_name": CM_B, "environment": "prod"}
    assert limited_qa.buyer_code(row) == "TMB"
    assert limited_qa.with_buyers([row])[0]["buyer_name"] == CM_B
    assert limited_qa.buyer_code({**row, "requester_name": None}) == ""  # the id alone is unknown

    asked = []

    def manager(who):
        asked.append(who)
        raise keitaro.ValidationError("stop")

    monkeypatch.setattr(keitaro, "manager", manager)
    monkeypatch.setattr(keitaro, "geo_for", lambda country: ("MX", "Mexico", "es"))
    limited_qa.save_request({**row, "status": "succeeded", "result_urls": ["https://domain.com/p"],
                             "country": "Mexico", "created_at": "2026-12-10T10:00:00+00:00"})
    with pytest.raises(keitaro.ValidationError):
        limited_qa.create_tracking_link(RID, "brand", 1)
    assert asked == [CM_B]


def test_standalone_list_shows_the_cm_name_of_a_prod_row():
    js = (Path(web_app.__file__).parent / "static" / "limited_qa.js").read_text(encoding="utf-8")
    assert "esc(row.requester_name || row.requester_id)" in js


def test_prod_list_is_reread_when_only_its_time_or_only_its_size_changes(monkeypatch):
    import os

    enable_prod(monkeypatch)
    path = _mapping_path()
    assert limited_qa.prod_requesters() == {CM_A: CM_A_ID, CM_B: CM_B_ID}
    st = path.stat()
    write_mapping({"version": 1, "requesters": [{"name": CM_A, "requester_id": "test.b"},  # same length
                                                {"name": CM_B, "requester_id": CM_B_ID}]})
    assert path.stat().st_size == st.st_size
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    assert limited_qa.prod_requesters()[CM_A] == "test.b"
    st = path.stat()
    write_mapping({"version": 1, "requesters": [{"name": CM_A, "requester_id": "test.cc"}]})
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))  # same time, other size
    assert limited_qa.prod_requesters() == {CM_A: "test.cc"}


@pytest.mark.parametrize("raw", [b"[" * 5000 + b"]" * 5000,
                                 b'{"version": 1, "requesters": ' + b"[" * 5000 + b"]" * 5000 + b"}",
                                 b" " * (64 * 1024 + 1),
                                 json.dumps({"version": True, "requesters": MAPPING["requesters"]}).encode()],
                         ids=["deep-list", "deep-requesters", "oversized", "version-true"])
def test_a_hostile_prod_list_never_breaks_the_pages(monkeypatch, raw):
    """R5: deep nesting (RecursionError), an oversized file or a non-integer version only keep PROD off."""
    from tests.test_limited_qa import _sidebar_link_block

    enable_prod(monkeypatch, mapping=None)
    write_mapping(raw=raw)
    assert limited_qa.availability()["enabled"] is False
    block = web_app.templates.env.from_string(_sidebar_link_block())
    assert 'display:none' in block.render()
    assert TestClient(web_app.app, base_url="http://localhost").get("/limited-qa").status_code == 200


def test_availability_never_raises(monkeypatch, caplog):
    def broken():
        raise RuntimeError(f"boom {PROD_TOKEN}")

    monkeypatch.setattr(limited_qa, "load_config", broken)
    state = limited_qa.availability()
    assert state["enabled"] is False and "could not be read" in state["reason"]
    assert PROD_TOKEN not in caplog.text


@pytest.mark.parametrize("token", [PROD_TOKEN + " x", PROD_TOKEN + "\r\nX-Evil: 1", PROD_TOKEN + "\u00e9"])
def test_prod_refuses_a_token_a_header_cannot_carry(monkeypatch, token):
    enable_prod(monkeypatch)
    monkeypatch.setenv("ACM_PROD_TOKEN", token)
    with pytest.raises(limited_qa.LimitedQaConfigError, match="PROD integration token is invalid") as caught:
        limited_qa.load_config()
    assert PROD_TOKEN not in str(caught.value)


def test_an_unsaved_keitaro_link_of_a_prod_row_finds_its_manager_by_name(monkeypatch):
    """R6: the owner of a link Keitaro made but this machine could not save comes from requester_name."""
    monkeypatch.setitem(keitaro.MANAGERS, "TMB", {"team": "Test"})
    monkeypatch.setattr(keitaro, "_cm_names", lambda: {"TMB": CM_B})  # ACL-3164: names come from the map
    real_code_for = keitaro.code_for
    monkeypatch.setattr(keitaro, "code_for", lambda value: "TMB" if value == CM_B else real_code_for(value))
    monkeypatch.setattr(keitaro, "manager", lambda who: {"id": "TMB", "name": CM_B, "team": "Test"}
                        if who in (CM_B, "TMB") else (_ for _ in ()).throw(keitaro.ValidationError("no")))
    monkeypatch.setattr(keitaro, "geo_for", lambda country: ("MX", "Mexico", "es"))
    monkeypatch.setattr(keitaro, "offer_name", lambda *a: "offer")
    row = {"request_id": RID, "requester_id": CM_B_ID, "requester_name": CM_B, "environment": "prod",
           "status": "succeeded", "result_urls": ["https://domain.com/p"], "country": "Mexico",
           "created_at": "2026-12-10T10:00:00+00:00"}
    limited_qa.save_request(row)
    monkeypatch.setitem(limited_qa._KEITARO_UNSAVED, RID, {"campaign_id": 7, "tracking_url": "https://tkr.x/a"})
    saved = limited_qa.create_tracking_link(RID, "brand", 1)
    assert saved["keitaro"]["campaign_id"] == 7


def test_keitaro_routes_work_while_prod_lp_duplication_is_off(monkeypatch):
    """R1 (ACL-3177 kept): PROD chosen but without its list or token never takes the Keitaro routes down."""
    enable_prod(monkeypatch, mapping=None)
    monkeypatch.delenv("ACM_PROD_TOKEN")
    assert limited_qa.availability()["enabled"] is False
    monkeypatch.setattr(keitaro, "list_tracking_domains", lambda requester_id, scope="team": [{"id": 1, "name": "d.com"}])
    client = TestClient(web_app.app, base_url="http://127.0.0.1:9090")
    answer = client.get("/api/keitaro/domains", params={"requester_id": "x"})
    assert answer.status_code == 200 and answer.json() == {"domains": [{"id": 1, "name": "d.com"}]}
    assert client.get("/api/keitaro/managers").status_code == 200


def test_keitaro_panel_defaults_to_the_cm_name_of_a_prod_row():
    js = (Path(web_app.__file__).parent / "static" / "account_keitaro_link.js").read_text(encoding="utf-8")
    assert js.count(".requester_name || ") == 2


# ── Round 2 (review R1210N) ────────────────────────────────────────────────────────────────────

LONG_ID = "x" * 100  # the longest requester_id a PROD list may hold
LONG_MAPPING = {"version": 1, "requesters": [{"name": CM_A, "requester_id": LONG_ID},
                                             {"name": CM_B, "requester_id": CM_B_ID}]}


def test_f1_a_101_character_id_keeps_prod_off(monkeypatch, caplog):
    enable_prod(monkeypatch, mapping={"version": 1, "requesters": [{"name": CM_A, "requester_id": "x" * 101}]})
    with caplog.at_level(logging.WARNING, logger=limited_qa.__name__):
        assert limited_qa.availability()["enabled"] is False
    assert "row 1 has no valid requester_id" in caplog.text


def test_f1_the_longest_id_survives_submit_retry_and_a_repeated_press(monkeypatch):
    """A5 for a valid list: an ambiguous submit is resent by Retry and by a repeated press, same IDs."""
    enable_prod(monkeypatch, mapping=LONG_MAPPING)
    adapter = CaptureAdapter([requests.ReadTimeout("slow"), requests.ReadTimeout("slow"),
                              (202, {"status": "running"})])
    client = use_session(monkeypatch, adapter)
    first = client.post("/api/limited-qa/requests", json=submission(requester_id=CM_A, facebook_account="Doc533"))
    assert first.status_code == 202 and first.json()["status"] == "unknown"
    rid = first.json()["request_id"]
    pressed = client.post("/api/limited-qa/requests", json=submission(requester_id=CM_A, facebook_account="Doc533"))
    assert pressed.status_code == 200 and pressed.json()["duplicate_of_existing"] is True
    assert pressed.json()["request_id"] == rid and pressed.json()["status"] == "unknown"
    assert "resend_error" in pressed.json()
    retried = client.post(f"/api/limited-qa/requests/{rid}/retry", json={})
    assert retried.status_code == 202 and retried.json()["status"] == "running"
    bodies = [json.loads(r.body) for r in adapter.seen]
    assert len(bodies) == 3 and bodies[0] == bodies[1] == bodies[2]
    assert bodies[0]["requester_id"] == LONG_ID and bodies[0]["idempotency_key"] == "acm-prod:" + rid


@pytest.mark.parametrize("length", [99, 100, 101, 128, 129])
def test_f1_every_id_the_list_accepts_is_accepted_again_on_retry(monkeypatch, length):
    """The parser and the Retry check agree on the length: no list makes an unknown request unresendable."""
    rid = "x" * length
    try:
        table = limited_qa._parse_prod_requesters(json.dumps(
            {"version": 1, "requesters": [{"name": CM_A, "requester_id": rid}]}).encode())
    except ValueError:
        assert length > 100
        return
    enable_prod(monkeypatch, mapping={"version": 1, "requesters": [{"name": CM_A, "requester_id": rid}]})
    assert table == {CM_A: rid}
    stored = {**submission(), "requester_id": rid}
    assert limited_qa.normalize_submission(stored, request_id=RID, environment="prod")["requester_id"] == rid


def test_nit_an_id_that_is_another_rows_name_keeps_prod_off(monkeypatch):
    enable_prod(monkeypatch, mapping={"version": 1, "requesters": [
        {"name": "alpha", "requester_id": "beta"}, {"name": "Beta", "requester_id": "gamma"}]})
    assert limited_qa.availability()["enabled"] is False


@pytest.mark.parametrize("name", ["PROD", "Dev", "", None, "staging"])
def test_f2_an_unknown_environment_name_is_an_error_not_dev(name):
    config = limited_qa.LimitedQaConfig(name, PROD_URL, PROD_TOKEN)
    with pytest.raises(limited_qa.LimitedQaConfigError, match="must be dev or prod"):
        config.env
    with pytest.raises(limited_qa.LimitedQaConfigError):
        limited_qa.environment_title(name)


@pytest.mark.parametrize("error, reason", [(ValueError("embedded null"), "cannot be read (ValueError)"),
                                           (PermissionError("denied"), "cannot be read (PermissionError)"),
                                           (FileNotFoundError("gone"), "is missing")],
                         ids=["value-error", "permission", "missing"])
def test_f4_f5_a_list_that_cannot_be_stat_keeps_prod_off_with_the_real_reason(monkeypatch, caplog, error, reason):
    enable_prod(monkeypatch)
    real_stat = Path.stat
    target = _mapping_path()

    def stat(self, *args, **kwargs):
        if self == target:
            raise error
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    with caplog.at_level(logging.WARNING, logger=limited_qa.__name__):
        with pytest.raises(limited_qa.LimitedQaConfigError, match="missing or invalid"):
            limited_qa.prod_requesters()
        assert limited_qa.availability()["enabled"] is False
    assert reason in caplog.text
    assert limited_qa.automation_name() == "The automation"


def test_f4_automation_name_never_raises(monkeypatch):
    def broken():
        raise RuntimeError("odd")

    monkeypatch.setattr(limited_qa, "load_config", broken)
    assert limited_qa.automation_name() == "The automation"


def test_f5_an_oversized_list_is_never_read(monkeypatch, caplog):
    enable_prod(monkeypatch, mapping=None)
    write_mapping(raw=b"{" + b" " * (64 * 1024) + b"}")
    real_read = Path.read_bytes
    target = _mapping_path()
    reads = []
    monkeypatch.setattr(Path, "read_bytes",
                        lambda self: reads.append(self) if self == target else real_read(self))
    with caplog.at_level(logging.WARNING, logger=limited_qa.__name__):
        assert limited_qa.availability()["enabled"] is False
    assert reads == [] and "larger than 64 KiB" in caplog.text


def test_f3_an_unexpected_configuration_error_is_logged_once_with_its_traceback(monkeypatch, caplog):
    monkeypatch.setattr(limited_qa, "_AVAILABILITY_WARNED", set())
    secret = PROD_TOKEN

    def broken():
        raise RuntimeError(f"boom {secret}")

    monkeypatch.setattr(limited_qa, "load_config", broken)
    with caplog.at_level(logging.WARNING, logger=limited_qa.__name__):
        for _ in range(3):
            assert limited_qa.availability()["enabled"] is False
    records = [r for r in caplog.records if "could not be read" in r.getMessage()]
    assert len(records) == 1 and "in broken" in records[0].getMessage()  # where it failed
    assert PROD_TOKEN not in caplog.text  # never the message: it may quote a token


def test_f6_submit_sends_with_the_configuration_it_checked(monkeypatch):
    """The list turning invalid after validation must not turn the answer into "unknown"."""
    enable_prod(monkeypatch)
    adapter = CaptureAdapter([(202, {"status": "running"})])
    client = use_session(monkeypatch, adapter)
    real_load = limited_qa.load_config
    calls = []

    def load_once():
        calls.append(1)
        if len(calls) > 1:
            raise limited_qa.LimitedQaConfigError(limited_qa._PROD_LIST_INVALID)
        return real_load()

    monkeypatch.setattr(limited_qa, "load_config", load_once)
    response = client.post("/api/limited-qa/requests", json=submission(requester_id=CM_A))
    assert response.status_code == 202 and response.json()["status"] == "running"
    assert len(adapter.seen) == 1 and adapter.seen[0].url == PROD_URL
    assert web_app._LQA_CONFIG.get() is None  # not left behind for the next request


def test_prod_repeated_press_continues_the_original_without_a_second_post(monkeypatch):
    enable_prod(monkeypatch)
    adapter = CaptureAdapter([(202, {"status": "running"})])
    client = use_session(monkeypatch, adapter)
    first = client.post("/api/limited-qa/requests", json=submission(requester_id=CM_A, facebook_account="Doc533"))
    assert first.status_code == 202
    again = client.post("/api/limited-qa/requests", json=submission(requester_id=CM_A, facebook_account="Doc533"))
    assert again.status_code == 200 and again.json()["duplicate_of_existing"] is True
    assert again.json()["request_id"] == first.json()["request_id"]
    assert len(adapter.seen) == 1


def test_prod_another_request_waits_while_the_account_has_one_running(monkeypatch):
    enable_prod(monkeypatch)
    adapter = CaptureAdapter([(202, {"status": "running"})])
    client = use_session(monkeypatch, adapter)
    assert client.post("/api/limited-qa/requests",
                       json=submission(requester_id=CM_A, facebook_account="Doc533")).status_code == 202
    other = client.post("/api/limited-qa/requests", json=submission(
        requester_id=CM_A, facebook_account="Doc533", source_urls=["https://source.example/other"]))
    assert other.status_code == 409 and other.json()["busy"] is True
    assert len(adapter.seen) == 1


def _prod_unknown_row(monkeypatch) -> tuple[TestClient, CaptureAdapter, str]:
    enable_prod(monkeypatch)
    adapter = CaptureAdapter([requests.ReadTimeout("slow")])
    client = use_session(monkeypatch, adapter)
    first = client.post("/api/limited-qa/requests", json=submission(requester_id=CM_A))
    assert first.status_code == 202 and first.json()["status"] == "unknown"
    return client, adapter, first.json()["request_id"]


def test_retry_after_the_cm_left_the_prod_list_is_refused_before_any_call(monkeypatch):
    client, adapter, rid = _prod_unknown_row(monkeypatch)
    write_mapping({"version": 1, "requesters": [{"name": CM_B, "requester_id": CM_B_ID}]})
    retried = client.post(f"/api/limited-qa/requests/{rid}/retry", json={})
    assert retried.status_code == 400 and "not set up" in retried.json()["error"]
    assert len(adapter.seen) == 1 and limited_qa.get_request(rid)["status"] == "unknown"


def test_retry_after_the_prod_list_became_invalid_is_503_before_any_call(monkeypatch):
    client, adapter, rid = _prod_unknown_row(monkeypatch)
    write_mapping(raw=b"{broken")
    retried = client.post(f"/api/limited-qa/requests/{rid}/retry", json={})
    assert retried.status_code == 503 and retried.json()["error"] == limited_qa._PROD_LIST_INVALID
    assert len(adapter.seen) == 1 and limited_qa.get_request(rid)["status"] == "unknown"


@pytest.mark.parametrize("status", ["accepted", "paused"])
@pytest.mark.parametrize("sent_to, now", [("dev", "prod"), ("prod", "dev")])
def test_other_environment_view_for_accepted_and_paused(monkeypatch, status, sent_to, now):
    setup = {"dev": enable, "prod": enable_prod}
    setup[sent_to](monkeypatch)
    row = limited_qa.normalize_submission(submission(requester_id=CM_A if sent_to == "prod" else CM),
                                          environment=sent_to)
    extra = {"environment": "prod"} if sent_to == "prod" else {}
    limited_qa.save_request({**row, **extra, "payload": dict(row), "status": status,
                             "created_at": "2026-12-10T09:00:00+00:00", "sent_at": "2026-12-10T09:00:01+00:00"})
    setup[now](monkeypatch)
    write_mapping()
    adapter = CaptureAdapter()
    body = use_session(monkeypatch, adapter).get(f"/api/limited-qa/requests/{row['request_id']}").json()
    assert (body["status"], body["terminal"], body["other_environment"]) == ("failed", True, True)
    assert adapter.seen == [] and limited_qa.get_request(row["request_id"])["status"] == status

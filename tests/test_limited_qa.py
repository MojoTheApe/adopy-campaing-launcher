from __future__ import annotations

import json
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.web import app as web_app
from src.web import limited_qa
from tests.conftest import GENERIC_CM_NAMES


DEV_URL = "https://n8n.maragents.cloud/webhook/acm-dev-0123456789abcdef"
DEV_TOKEN = "t" * 48


# ACL-3164: the DEV Campaign Manager list comes from the BI manager map; every test here has the
# generic map of tests/conftest.py, so "Alex Alpha" is sent as "alex.alpha".
pytestmark = pytest.mark.usefixtures("generic_cm_map")

CM = "Alex Alpha"
CM_ID = "alex.alpha"  # what the DEV backend accepts (ACL-3056)
KNOWN_CMS = [CM, "Other Manager"]
_ALL_ENV = (
    "ACL_LIMITED_QA_ENV", "ACL_LIMITED_QA_INTAKE_URL", "ACL_LIMITED_QA_TOKEN",
    "ACM_LIMITED_QA_URL", "ACM_DEV_TOKEN",
)


def clear(monkeypatch):
    for name in _ALL_ENV:
        monkeypatch.delenv(name, raising=False)


def enable(monkeypatch):
    clear(monkeypatch)
    monkeypatch.setenv("ACL_LIMITED_QA_ENV", "dev")
    monkeypatch.setenv("ACL_LIMITED_QA_INTAKE_URL", DEV_URL)
    monkeypatch.setenv("ACL_LIMITED_QA_TOKEN", DEV_TOKEN)


def submission(**overrides):
    value = {
        "source_urls": ["https://source.example/landing"],
        "target_domain": "domain.com",
        "country": "Mexico",
        "facebook_account": None,
        "requester_id": CM,
    }
    value.update(overrides)
    return value


def test_configuration_fails_closed_outside_dev(monkeypatch):
    clear(monkeypatch)
    assert limited_qa.availability()["enabled"] is False

    monkeypatch.setenv("ACL_LIMITED_QA_ENV", "staging")
    monkeypatch.setenv("ACL_LIMITED_QA_INTAKE_URL", DEV_URL)
    monkeypatch.setenv("ACL_LIMITED_QA_TOKEN", DEV_TOKEN)
    with pytest.raises(limited_qa.LimitedQaConfigError, match="must be dev or prod"):
        limited_qa.load_config()

    # ACL-3189: PROD never falls back to the DEV variables (the DEV token never goes to PROD).
    monkeypatch.setenv("ACL_LIMITED_QA_ENV", "prod")
    with pytest.raises(limited_qa.LimitedQaConfigError, match="PROD integration token is missing"):
        limited_qa.load_config()


@pytest.mark.parametrize("url", [
    "http://n8n.maragents.cloud/webhook/acm-dev-x",
    "https://evil.example/webhook/acm-dev-x",
    "https://n8n.maragents.cloud/webhook/prod-x",
    "https://n8n.maragents.cloud/webhook/acm-dev-x?token=leak",
])
def test_configuration_rejects_untrusted_webhooks(monkeypatch, url):
    enable(monkeypatch)
    monkeypatch.setenv("ACL_LIMITED_QA_INTAKE_URL", url)
    with pytest.raises(limited_qa.LimitedQaConfigError, match="not trusted"):
        limited_qa.load_config()


def test_submission_canonicalizes_root_and_keeps_facebook_optional():
    value = limited_qa.normalize_submission(submission(
        source_urls=["https://source.example/a#part", "https://source.example/b"],
        target_domain="https://lpa.Domain.com/",
        facebook_account="",
    ))
    assert value["target_domain"] == "domain.com"
    assert value["facebook_account"] is None
    assert value["source_urls"] == ["https://source.example/a", "https://source.example/b"]
    assert value["idempotency_key"] == "acm-dev:" + value["request_id"]


def test_submission_rejects_more_than_three_duplicates_and_arbitrary_subdomains():
    with pytest.raises(limited_qa.LimitedQaValidationError, match="one and three"):
        limited_qa.normalize_submission(submission(source_urls=[f"https://s.example/{i}" for i in range(4)]))
    with pytest.raises(limited_qa.LimitedQaValidationError, match="Duplicate"):
        limited_qa.normalize_submission(submission(source_urls=["https://s.example/a", "https://s.example/a"]))
    with pytest.raises(limited_qa.LimitedQaValidationError, match="root domain"):
        limited_qa.normalize_submission(submission(target_domain="promo.domain.com"))


class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self):
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return FakeResponse(202, {"request_id": kwargs["json"]["request_id"], "status": "running"})

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return FakeResponse(200, {"request_id": kwargs["params"]["request_id"], "status": "succeeded", "result_urls": ["https://domain.com/page"]})


def test_client_sends_token_only_in_dev_headers(monkeypatch):
    enable(monkeypatch)
    fake = FakeSession()
    client = limited_qa.LimitedQaClient(limited_qa.load_config(), fake)
    payload = limited_qa.normalize_submission(submission())
    client.submit(payload)
    method, url, kwargs = fake.calls[0]
    assert (method, url) == ("POST", DEV_URL)
    assert kwargs["headers"]["X-ACM-DEV-Environment"] == "dev"
    assert kwargs["headers"]["X-ACM-DEV-Token"] == DEV_TOKEN
    assert kwargs["json"]["requester_id"] == CM_ID
    assert DEV_TOKEN not in str(kwargs["json"])


def test_history_is_atomic_local_and_never_persists_a_token(monkeypatch):
    row = limited_qa.normalize_submission(submission())
    row.update({"status": "running", "created_at": "2026-11-24T10:00:00+00:00", "token": "forbidden"})
    limited_qa.save_request(row)
    saved = limited_qa.get_request(row["request_id"])
    assert saved and "token" not in saved
    raw = (Path(limited_qa.get_local_config_dir()) / "limited_qa_requests_dev.json").read_text()
    assert "forbidden" not in raw


class StubClient:
    def __init__(self):
        self.submissions = []

    def submit(self, payload):
        self.submissions.append(payload)
        return {
            "request_id": payload["request_id"],
            "status": "running",
            "jira_issue_key": "MAR-123",
            "jira_issue_url": "https://mar-adopy.atlassian.net/browse/MAR-123",
            "dispatch_state": "dispatched",
        }

    def status(self, request_id):
        return {
            "request_id": request_id,
            "status": "succeeded",
            "result_urls": ["https://domain.com/landing"],
            "result_items": [{"index": 0, "url": "https://domain.com/landing", "state": "ready"}],
        }


def test_acm_endpoints_submit_poll_and_hide_internal_replay_data(monkeypatch):
    enable(monkeypatch)
    stub = StubClient()
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: stub)
    monkeypatch.setattr(web_app, "_limited_qa_known_cms", lambda: KNOWN_CMS)
    client = TestClient(web_app.app, base_url="http://127.0.0.1:9090")

    created = client.post("/api/limited-qa/requests", json=submission())
    assert created.status_code == 202
    assert created.json()["status"] == "running"
    assert stub.submissions[0]["facebook_account"] is None
    assert stub.submissions[0]["requester_id"] == CM_ID
    assert created.json()["requester_id"] == CM_ID
    request_id = created.json()["request_id"]

    status = client.get(f"/api/limited-qa/requests/{request_id}")
    assert status.status_code == 200
    assert status.json()["result_urls"] == ["https://domain.com/landing"]

    rows = client.get("/api/limited-qa/requests").json()["requests"]
    assert rows[0]["status"] == "succeeded"
    assert "payload" not in rows[0]
    assert "idempotency_key" not in rows[0]
    assert DEV_TOKEN not in str(rows)


def test_page_explains_optional_account_and_root_domain(monkeypatch):
    enable(monkeypatch)
    client = TestClient(web_app.app, base_url="http://localhost")
    page = client.get("/limited-qa")
    assert page.status_code == 200
    assert "Facebook account" in page.text and "optional" in page.text
    assert "domain.com/page" in page.text
    assert "/static/limited_qa.js" in page.text


# ── ACL-3019: Campaign Manager selector → requester_id ─────────────────────


def test_machine_env_names_need_explicit_dev(monkeypatch):
    clear(monkeypatch)
    monkeypatch.setenv("ACM_LIMITED_QA_URL", DEV_URL)
    monkeypatch.setenv("ACM_DEV_TOKEN", DEV_TOKEN)
    with pytest.raises(limited_qa.LimitedQaConfigError, match="must be dev"):
        limited_qa.load_config()

    monkeypatch.setenv("ACL_LIMITED_QA_ENV", "dev")
    config = limited_qa.load_config()
    assert (config.intake_url, config.token, config.environment) == (DEV_URL, DEV_TOKEN, "dev")

    monkeypatch.setenv("ACL_LIMITED_QA_ENV", "prod")
    assert limited_qa.availability()["enabled"] is False


def _sidebar_link_block() -> str:
    html = (Path(web_app.__file__).parent / "templates" / "report.html").read_text(encoding="utf-8")
    start = html.index('<a class="sidebar-link" data-lqa-nav')
    end = html.index("</a>", start) + len("</a>")
    assert 'href="/limited-qa"' in html[start:end]
    assert html.count('href="/limited-qa"') == 1
    return html[start:end]


def test_sidebar_link_only_when_integration_enabled(monkeypatch):
    block = web_app.templates.env.from_string(_sidebar_link_block())
    clear(monkeypatch)
    assert 'display:none' in block.render()
    enable(monkeypatch)
    assert 'href="/limited-qa"' in block.render() and 'display:none' not in block.render()


def test_requester_is_required_and_must_be_a_known_cm():
    with pytest.raises(limited_qa.LimitedQaValidationError, match="Choose a Campaign Manager"):
        limited_qa.normalize_submission(submission(requester_id="  "), known_requesters=KNOWN_CMS)
    with pytest.raises(limited_qa.LimitedQaValidationError, match="from the list"):
        limited_qa.normalize_submission(submission(requester_id="Someone Else"), known_requesters=KNOWN_CMS)
    value = limited_qa.normalize_submission(submission(requester_id=" Alex  Alpha "), known_requesters=KNOWN_CMS)
    assert value["requester_id"] == CM_ID
    with pytest.raises(limited_qa.LimitedQaValidationError, match="not set up"):
        limited_qa.normalize_submission(submission(requester_id="Other Manager"), known_requesters=KNOWN_CMS)


@pytest.mark.parametrize("name, value", sorted((n, ".".join(n.split()).lower()) for n in GENERIC_CM_NAMES.values()))
def test_every_manager_is_sent_as_the_backend_value(name, value):
    """ACL-3164: the DEV value of every map name is ``first.last`` (the list is built from the BI map)."""
    assert limited_qa.normalize_submission(submission(requester_id=name))["requester_id"] == value
    assert limited_qa.normalize_submission(submission(requester_id=value))["requester_id"] == value


def test_unknown_cm_is_rejected_before_any_upstream_call(monkeypatch):
    enable(monkeypatch)
    stub = StubClient()
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: stub)
    monkeypatch.setattr(web_app, "_limited_qa_known_cms", lambda: KNOWN_CMS)
    client = TestClient(web_app.app, base_url="http://127.0.0.1:9090")
    response = client.post("/api/limited-qa/requests", json=submission(requester_id="Someone Else"))
    assert response.status_code == 400
    assert "Campaign Manager" in response.json()["error"]
    assert stub.submissions == []
    assert limited_qa.list_requests() == []


def test_unavailable_cm_list_is_a_clear_503(monkeypatch):
    enable(monkeypatch)
    stub = StubClient()

    def boom():
        raise RuntimeError("stats not loaded")

    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: stub)
    monkeypatch.setattr(web_app, "_limited_qa_known_cms", boom)
    client = TestClient(web_app.app, base_url="http://127.0.0.1:9090")
    response = client.post("/api/limited-qa/requests", json=submission())
    assert response.status_code == 503
    assert "Campaign Managers" in response.json()["error"]
    assert stub.submissions == []


def test_retry_resends_the_original_requester(monkeypatch):
    enable(monkeypatch)
    stub = StubClient()
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: stub)
    row = limited_qa.normalize_submission(submission(), known_requesters=KNOWN_CMS)
    limited_qa.save_request({**row, "payload": dict(row), "status": "unknown", "created_at": "2026-11-30T10:00:00+00:00"})
    # The CM may have left the stats since; retry must not change the request.
    monkeypatch.setattr(web_app, "_limited_qa_known_cms", lambda: [])
    client = TestClient(web_app.app, base_url="http://127.0.0.1:9090")
    response = client.post(f"/api/limited-qa/requests/{row['request_id']}/retry", json={})
    assert response.status_code == 202
    assert stub.submissions[0]["requester_id"] == CM_ID
    assert stub.submissions[0]["request_id"] == row["request_id"]


def _stubbed_client(monkeypatch):
    enable(monkeypatch)
    stub = StubClient()
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: stub)
    monkeypatch.setattr(web_app, "_limited_qa_known_cms", lambda: KNOWN_CMS)
    return stub, TestClient(web_app.app, base_url="http://127.0.0.1:9090")


def _stored(status, created_at="2026-12-06T07:57:00+00:00", **overrides):
    row = limited_qa.normalize_submission(submission(**overrides), known_requesters=KNOWN_CMS)
    return limited_qa.save_request({**row, "payload": dict(row), "status": status,
                                    "jira_issue_key": "MAR-1", "result_urls": [],
                                    "created_at": created_at})


@pytest.mark.parametrize("status", ["running", "succeeded"])
def test_repeated_press_continues_the_original_request(monkeypatch, status):
    """ACL-3073: same account, domain and sources (any order) — no new request, no upstream call."""
    stub, client = _stubbed_client(monkeypatch)
    sources = ["https://source.example/a", "https://source.example/b"]
    original = _stored(status, facebook_account="Doc659 - Lois Elliott", source_urls=sources)
    again = client.post("/api/limited-qa/requests", json=submission(
        facebook_account="FacebookDoc659 - Lois Elliott", source_urls=list(reversed(sources)),
        target_domain="https://lpa.Domain.com/"))
    assert again.status_code == 200
    body = again.json()
    assert body["duplicate_of_existing"] is True
    assert body["request_id"] == original["request_id"] and body["status"] == status
    assert stub.submissions == []
    assert len(client.get("/api/limited-qa/requests").json()["requests"]) == 1


def test_another_request_waits_while_the_account_has_one_running(monkeypatch):
    stub, client = _stubbed_client(monkeypatch)
    _stored("running", facebook_account="Doc659")
    other = client.post("/api/limited-qa/requests", json=submission(
        facebook_account="Doc659", source_urls=["https://source.example/other"]))
    assert other.status_code == 409
    assert other.json() == {"error": "A request for this account and country is in progress. Wait until it finishes.",
                            "busy": True}
    assert stub.submissions == []
    # другой аккаунт не ждёт
    assert client.post("/api/limited-qa/requests", json=submission(facebook_account="Doc656")).status_code == 202


@pytest.mark.parametrize("newest", ["succeeded", "failed", "unknown"])
def test_only_the_newest_request_holds_the_account(monkeypatch, newest):
    """ACL-3073 review: an older record left "running" in local history (the panel polls only
    the newest request) must not block the account for good."""
    stub, client = _stubbed_client(monkeypatch)
    _stored("running", created_at="2026-12-06T07:00:00+00:00", facebook_account="Doc659",
            source_urls=["https://source.example/old"])
    _stored(newest, created_at="2026-12-06T08:00:00+00:00", facebook_account="Doc659",
            source_urls=["https://source.example/newer"])
    sent = client.post("/api/limited-qa/requests", json=submission(
        facebook_account="Doc659", source_urls=["https://source.example/third"]))
    assert sent.status_code == 202 and "duplicate_of_existing" not in sent.json()
    assert len(stub.submissions) == 1


@pytest.mark.parametrize("status", ["failed", "succeeded"])
def test_a_finished_request_does_not_hold_the_account(monkeypatch, status):
    stub, client = _stubbed_client(monkeypatch)
    _stored(status, facebook_account="Doc659")
    # тот же набор после отказа отправляется заново; другой набор — всегда, когда прошлый завершён
    sources = ["https://source.example/landing"] if status == "failed" else ["https://source.example/other"]
    sent = client.post("/api/limited-qa/requests", json=submission(facebook_account="Doc659", source_urls=sources))
    assert sent.status_code == 202 and "duplicate_of_existing" not in sent.json()
    assert len(stub.submissions) == 1


def test_unknown_request_is_retried_with_its_own_id_and_holds_nothing(monkeypatch):
    stub, client = _stubbed_client(monkeypatch)
    original = _stored("unknown", facebook_account="Doc659")
    again = client.post("/api/limited-qa/requests", json=submission(facebook_account="Doc659"))
    assert again.status_code == 200 and again.json()["duplicate_of_existing"] is True
    assert [s["request_id"] for s in stub.submissions] == [original["request_id"]]
    assert again.json()["status"] == "running"
    # «unknown» другого запроса не держит аккаунт
    _stored("unknown", facebook_account="Doc656")
    other = client.post("/api/limited-qa/requests", json=submission(
        facebook_account="Doc656", source_urls=["https://source.example/other"]))
    assert other.status_code == 202


def test_two_quick_presses_reserve_one_request(monkeypatch):
    row = limited_qa.normalize_submission(submission(facebook_account="Doc659"), known_requesters=KNOWN_CMS)
    first, dup_first = limited_qa.reserve_submission({**row, "status": "accepted", "created_at": "2026-12-06T08:00:00+00:00"})
    second_row = limited_qa.normalize_submission(submission(facebook_account="Doc659"), known_requesters=KNOWN_CMS)
    second, dup_second = limited_qa.reserve_submission({**second_row, "status": "accepted",
                                                        "created_at": "2026-12-06T08:00:01+00:00"})
    assert (dup_first, dup_second) == (False, True)
    assert second["request_id"] == first["request_id"]


_JS_HARNESS = r"""
const BUYERS = __BUYERS__;
const els = {};
function el(id, extra) { return els[id] = Object.assign({ id, value: '', textContent: '', disabled: false,
  listeners: {}, addEventListener(t, f) { this.listeners[t] = f; } }, extra || {}); }
const select = el('campaign-manager');
let selectHtml = '';
Object.defineProperty(select, 'innerHTML', {
  get() { return selectHtml; },
  set(v) {  // like a browser: value = the [selected] option, else the first one
    selectHtml = v;
    const opts = [...v.matchAll(/<option value="([^"]*)"( selected)?/g)];
    const sel = opts.find((m) => m[2]) || opts[0];
    select.value = sel ? sel[1] : '';
    select.defaultValue = select.value;
  },
});
const form = el('limited-qa-form', { reset() { select.value = select.defaultValue;
  for (const k of ['lp-urls', 'target-domain', 'country', 'facebook-account']) els[k].value = ''; } });
for (const k of ['lp-urls', 'target-domain', 'country', 'facebook-account']) el(k);
el('form-error'); el('submit-request'); el('request-list', { innerHTML: '' });
const document = { getElementById: (id) => els[id], body: { dataset: { enabled: 'true' } } };
const posts = [];
async function fetch(url, opts) {
  opts = opts || {};
  if (url === '/api/buyers') return { ok: true, json: async () => BUYERS };
  if (opts.method === 'POST') { posts.push(JSON.parse(opts.body)); return { ok: true, json: async () => ({}) }; }
  return { ok: true, json: async () => ({ requests: [] }) };
}
new Function('document', 'fetch', 'setTimeout', 'clearTimeout', __SCRIPT__)(document, fetch, () => 0, () => {});
(async () => {
  for (let i = 0; i < 20; i++) await new Promise((r) => setImmediate(r));
  const initial = select.value;
  els['lp-urls'].value = 'https://source.example/landing';
  els['target-domain'].value = 'domain.com';
  els['country'].value = 'Mexico';
  form.listeners.submit({ preventDefault() {} });
  for (let i = 0; i < 20; i++) await new Promise((r) => setImmediate(r));
  console.log(JSON.stringify({ initial, after: select.value, posts, html: selectHtml }));
})();
"""


def _run_page_script(buyers: dict) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is not installed")
    script = (Path(web_app.__file__).parent / "static" / "limited_qa.js").read_text(encoding="utf-8")
    code = _JS_HARNESS.replace("__BUYERS__", json.dumps(buyers)).replace("__SCRIPT__", json.dumps(script))
    out = subprocess.run([node, "-e", code], capture_output=True, text=True, timeout=30, check=True)
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_page_defaults_to_logged_in_buyer_and_posts_it_as_requester_id():
    # ACL-3111 [Q3-A]: Logged as ("selected") wins over the machine's .env owner ("default")
    result = _run_page_script({"buyers": KNOWN_CMS, "default": CM, "selected": "Other Manager"})
    assert result["initial"] == "Other Manager"
    assert [post["requester_id"] for post in result["posts"]] == ["Other Manager"]
    assert result["posts"][0]["source_urls"] == ["https://source.example/landing"]
    assert result["after"] == "Other Manager"  # the choice survives the form reset


def test_page_falls_back_to_default_when_selected_not_in_stats():
    result = _run_page_script({"buyers": KNOWN_CMS, "default": CM, "selected": "Not In Stats"})
    assert result["initial"] == CM
    assert result["posts"][0]["requester_id"] == CM


def test_page_empty_when_neither_known_shows_the_choose_option():
    result = _run_page_script({"buyers": KNOWN_CMS, "default": "Not In Stats", "selected": "Nobody"})
    assert result["initial"] == ""
    assert result["html"].startswith('<option value="">Choose a Campaign Manager</option>')


def test_page_falls_back_to_selected_cm_then_requires_a_choice():
    selected = _run_page_script({"buyers": KNOWN_CMS, "default": "Not In Stats", "selected": "Other Manager"})
    assert selected["posts"][0]["requester_id"] == "Other Manager"
    none = _run_page_script({"buyers": KNOWN_CMS, "default": "", "selected": ""})
    assert none["initial"] == ""
    assert none["posts"][0]["requester_id"] == ""  # the server rejects it (see test above)


def test_page_has_a_required_campaign_manager_selector(monkeypatch):
    enable(monkeypatch)
    page = TestClient(web_app.app, base_url="http://localhost").get("/limited-qa").text
    assert '<select id="campaign-manager" name="requester_id" required' in page


@pytest.mark.parametrize("name", ["ACM_DEV_TOKEN", "ACL_LIMITED_QA_TOKEN"])
def test_protected_dev_token_is_decrypted_before_use(monkeypatch, name):
    """ACL-3056: a DPAPI-stored token must never go upstream as the encrypted blob."""
    from config import token_vault

    monkeypatch.setattr(token_vault, "unprotect_bytes", lambda data: DEV_TOKEN.encode())
    env = {name: token_vault.ENV_PREFIX + "YWJj"}
    assert token_vault.decrypt_environment(env) == []
    assert env[name] == DEV_TOKEN


def test_a_submit_that_never_reached_the_automation_does_not_hold_the_account(monkeypatch):
    """ACL-3073 integration review D1: an unexpected error mid-submit leaves an ``unknown``
    record (Retry), not an ``accepted`` one that blocks Generate for good."""

    class Crashing(StubClient):
        def submit(self, payload):
            raise RuntimeError("stopped mid-submit")

    stub, client = _stubbed_client(monkeypatch)
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: Crashing())
    first = client.post("/api/limited-qa/requests", json=submission(facebook_account="Doc659"))
    assert first.status_code == 202 and first.json()["status"] == "unknown"
    rid = first.json()["request_id"]
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: stub)
    # the same press resends the original under its own ID; another set is not refused
    same = client.post("/api/limited-qa/requests", json=submission(facebook_account="Doc659"))
    assert same.status_code == 200 and same.json()["request_id"] == rid
    assert [s["request_id"] for s in stub.submissions] == [rid]


def test_an_old_accepted_record_without_an_answer_expires(monkeypatch):
    """D1: the app stopped before the automation answered (record left ``accepted``)."""
    stub, client = _stubbed_client(monkeypatch)
    row = limited_qa.normalize_submission(submission(facebook_account="Doc659"), known_requesters=KNOWN_CMS)
    old = "2026-12-06T07:00:00+00:00"
    limited_qa.save_request({**row, "payload": dict(row), "status": "accepted", "result_urls": [],
                             "created_at": old, "updated_at": old})
    listed = client.get("/api/limited-qa/requests").json()["requests"][0]
    assert listed["status"] == "unknown" and "Retry" in listed["error"]
    other = client.post("/api/limited-qa/requests", json=submission(
        facebook_account="Doc659", source_urls=["https://source.example/other"]))
    assert other.status_code == 202
    retry = client.post(f"/api/limited-qa/requests/{row['request_id']}/retry", json={})
    assert retry.status_code == 202
    # a fresh accepted record (submit in flight) still holds the account
    fresh = limited_qa.normalize_submission(submission(facebook_account="Doc656"), known_requesters=KNOWN_CMS)
    now = datetime.now(timezone.utc).isoformat()
    limited_qa.save_request({**fresh, "payload": dict(fresh), "status": "accepted", "result_urls": [],
                             "created_at": now, "updated_at": now})
    busy = client.post("/api/limited-qa/requests", json=submission(
        facebook_account="Doc656", source_urls=["https://source.example/other"]))
    assert busy.status_code == 409


def test_a_failed_resend_of_a_repeated_press_is_reported(monkeypatch):
    """N1: the buyer sees why the original is still not sent."""

    class Down(StubClient):
        def submit(self, payload):
            raise limited_qa.LimitedQaUpstreamError("The automation is not reachable.", status_code=502,
                                                    ambiguous=True)

    _stub, client = _stubbed_client(monkeypatch)
    original = _stored("unknown", facebook_account="Doc659")
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: Down())
    again = client.post("/api/limited-qa/requests", json=submission(facebook_account="Doc659"))
    assert again.status_code == 200 and again.json()["request_id"] == original["request_id"]
    assert again.json()["resend_error"] == "The automation is not reachable."


def test_requests_without_an_account_are_never_deduplicated(monkeypatch):
    """D2: the standalone LP duplication page sends every submission (another country too)."""
    stub, client = _stubbed_client(monkeypatch)
    chile = client.post("/api/limited-qa/requests", json=submission(country="Chile"))
    assert chile.status_code == 202
    peru = client.post("/api/limited-qa/requests", json=submission(country="Peru"))
    assert peru.status_code == 202 and "duplicate_of_existing" not in peru.json()
    assert len(stub.submissions) == 2


# ── ACL-3081: the LP duplication page shows the same steps and polls every 15 s ──

def test_standalone_page_shows_progress_and_polls_every_15s_acl3081(monkeypatch):
    sync_api = pytest.importorskip("playwright.sync_api")
    from datetime import timedelta

    enable(monkeypatch)
    html = TestClient(web_app.app, base_url="http://localhost").get("/limited-qa").text
    static = Path(web_app.__file__).parent / "static"
    t0 = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)
    rid, other = "550e8400-e29b-41d4-a716-446655440000", "6ba7b810-9dad-11d1-80b4-00c04fd430c8"
    running = {"request_id": rid, "status": "running", "target_domain": "domain.com", "country": "Mexico",
               "source_urls": ["https://s.example/a"], "requester_id": CM_ID, "result_urls": [],
               "created_at": (t0 - timedelta(seconds=47)).isoformat(), "jira_issue_key": "MAR-9",
               "jira_issue_url": "https://mar.example/browse/MAR-9", "dispatch_state": "dispatched",
               "stage": "publishing", "estimate": {"samples": 3, "low_s": 90, "high_s": 150, "median_s": 119}}
    done = {**running, "request_id": other, "status": "succeeded", "result_urls": ["https://domain.com/x"]}
    state = {"rows": [running, done], "calls": []}

    def route(r):
        url = r.request.url
        if url == "http://acl.test/limited-qa":
            return r.fulfill(content_type="text/html", body=html)
        if "/static/" in url:
            name = url.rsplit("/", 1)[1]
            if name.endswith(".js"):
                return r.fulfill(content_type="text/javascript", body=(static / name).read_text(encoding="utf-8"))
            return r.fulfill(body="")
        if url.endswith("/api/buyers"):
            body = {"buyers": KNOWN_CMS, "default": CM}
        elif url.endswith("/api/limited-qa/requests"):
            body = {"requests": state["rows"]}
        elif "/api/limited-qa/requests/" in url:
            state["calls"].append(url.rsplit("/", 1)[1])
            body = state["rows"][0]
        else:
            body = {}
        r.fulfill(content_type="application/json", body=json.dumps(body))

    def settle(page, js):
        for _ in range(100):
            if page.evaluate(js):
                return
            page.wait_for_timeout(20)
        raise AssertionError(f"not reached: {js}")

    progress = "document.querySelector('[data-progress]')"
    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except sync_api.Error as exc:
            pytest.skip(f"no browser: {exc}")
        page = browser.new_page()
        page.clock.install(time=t0 - timedelta(seconds=1))
        page.clock.pause_at(t0)
        page.add_init_script(_ARMED_TIMERS_JS)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/*", route)
        page.goto("http://acl.test/limited-qa")
        settle(page, f"{progress} && !{progress}.hidden && {progress}.innerText.includes('elapsed')")
        text = page.locator("[data-progress]").inner_text()
        assert "Jira MAR-9" in text and "Publishing" in text and "0:47 elapsed · usually 1.5–2.5 min" in text
        assert page.locator("[data-progress]").count() == 1      # only the running request
        assert page.get_by_role("link", name="Jira MAR-9").get_attribute("href") == "https://mar.example/browse/MAR-9"
        page.clock.run_for(1000)
        assert "0:48 elapsed" in page.locator("[data-progress]").inner_text()
        _until_calls(page, state, 1)
        assert state["calls"] == [rid]                             # on load (:00)
        _until_armed(page, 1)  # ACL-3207: the next poll is armed before the clock moves
        page.clock.run_for(5800)
        page.wait_for_timeout(100)
        assert state["calls"] == [rid]
        page.clock.run_for(300)                                    # :07
        _until_calls(page, state, 2)
        assert len(state["calls"]) == 2
        _until_armed(page, 2)
        page.clock.run_for(14800)
        page.wait_for_timeout(100)
        assert len(state["calls"]) == 2
        state["rows"] = [{**running, "status": "succeeded", "result_urls": ["https://domain.com/y"]}, done]
        page.clock.run_for(300)                                    # :22
        settle(page, "document.querySelectorAll('[data-progress]').length === 0")
        assert len(state["calls"]) == 3
        page.clock.run_for(120000)
        page.wait_for_timeout(100)
        assert len(state["calls"]) == 3                            # finished: polling stopped
        assert not errors, errors
        browser.close()


#: ACL-3207: records each timer of a second or more the page arms (its next status poll), with the page time
#: it was armed at. Added after ``clock.install`` so it wraps the fake ``setTimeout``. A test must wait for
#: the next poll to be armed before it moves the page clock: the page arms it only after the status read,
#: the list read and their rendering, which on a slow runner finish after the test's next step. Moving the
#: clock before that moves it past no timer, and the poll then fires a whole period late.
_ARMED_TIMERS_JS = """(() => {
  const fake = window.setTimeout;
  window.__lqaArmed = [];
  window.setTimeout = function (fn, ms, ...rest) {
    if (ms >= 1000) window.__lqaArmed.push({ms: ms, at: Date.now()});
    return fake.call(this, fn, ms, ...rest);
  };
})();"""


def _standalone(monkeypatch, rows_fn, *, module="real", t0=None, cpu_slowdown=1):
    """The real /limited-qa HTML and scripts with fake APIs; the page clock stands still at t0."""
    sync_api = pytest.importorskip("playwright.sync_api")
    enable(monkeypatch)
    html = TestClient(web_app.app, base_url="http://localhost").get("/limited-qa").text
    if module != "real":
        # tests/conftest.py serves /static/*.js from disk before any route: use another path
        assert '/static/lqa_progress.js' in html
        html = html.replace('/static/lqa_progress.js', '/stub/lqa_progress.js')
    static = Path(web_app.__file__).parent / "static"
    state = {"calls": [], "fail": set()}

    def route(r):
        url = r.request.url
        if url == "http://acl.test/limited-qa":
            return r.fulfill(content_type="text/html", body=html)
        if url.endswith("/stub/lqa_progress.js"):
            if module == "missing":
                return r.fulfill(status=404, body="")
            return r.fulfill(content_type="text/javascript", body=(
                "window.aclLqaProgress = {render: function () { throw new Error('broken render'); },"
                " nextPollDelay: function () { throw new Error('broken delay'); }};"))
        if "/static/" in url:
            name = url.rsplit("/", 1)[1]
            if name.endswith(".js"):
                return r.fulfill(content_type="text/javascript", body=(static / name).read_text(encoding="utf-8"))
            return r.fulfill(body="")
        status, body = 200, {}
        if url.endswith("/api/buyers"):
            body = {"buyers": KNOWN_CMS, "default": CM}
        elif url.endswith("/api/limited-qa/requests"):
            body = {"requests": rows_fn()}
        elif "/api/limited-qa/requests/" in url:
            rid = url.rsplit("/", 1)[1]
            state["calls"].append(rid)
            if rid in state["fail"]:
                status, body = 502, {"error": "Could not read the DEV automation status."}
            else:
                body = next(row for row in rows_fn() if row["request_id"] == rid)
        r.fulfill(status=status, content_type="application/json", body=json.dumps(body))

    pw = sync_api.sync_playwright().start()
    try:
        browser = pw.chromium.launch()
    except sync_api.Error as exc:
        pw.stop()
        pytest.skip(f"no browser: {exc}")
    page = browser.new_page()
    if cpu_slowdown > 1:  # ACL-3207: hosted Linux runners run the page this much slower
        page.context.new_cdp_session(page).send("Emulation.setCPUThrottlingRate", {"rate": cpu_slowdown})
    from datetime import timedelta
    page.clock.install(time=t0 - timedelta(seconds=1))
    page.clock.pause_at(t0)
    page.add_init_script(_ARMED_TIMERS_JS)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/*", route)
    page.goto("http://acl.test/limited-qa")

    def close():
        browser.close()
        pw.stop()

    return page, state, errors, close


def _wait(page, js):
    for _ in range(150):
        if page.evaluate(js):
            return
        page.wait_for_timeout(20)
    raise AssertionError(f"not reached: {js}")


def _until_armed(page, n):
    """ACL-3207: wait until the page has armed its n-th poll timer; returns the armed timers."""
    for _ in range(250):
        armed = page.evaluate("window.__lqaArmed || []")
        if len(armed) >= n:
            return armed
        page.wait_for_timeout(20)
    raise AssertionError(f"poll timers armed: {len(armed)}, expected {n}")


def _until_calls(page, state, n):
    """Poll until the fake API saw n status reads: Playwright answers routes only while Python waits."""
    for _ in range(250):
        if len(state["calls"]) >= n:
            return
        page.wait_for_timeout(20)
    raise AssertionError(f"status reads: {len(state['calls'])}, expected {n}")


def _page_rows(t0, **changes):
    from datetime import timedelta
    row = {"request_id": "550e8400-e29b-41d4-a716-446655440000", "status": "running", "target_domain": "domain.com",
           "country": "Mexico", "source_urls": ["https://s.example/a"], "requester_id": CM_ID, "result_urls": [],
           "created_at": (t0 - timedelta(seconds=47)).isoformat(), "jira_issue_key": "MAR-9",
           "dispatch_state": "dispatched", "estimate": {"samples": 3, "low_s": 90, "high_s": 150, "median_s": 119}}
    row.update(changes)
    return row


@pytest.mark.parametrize("module", ["missing", "broken"])
def test_standalone_page_works_without_or_with_broken_progress_module_acl3081(monkeypatch, module):
    t0 = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)
    rows = [_page_rows(t0)]
    page, state, errors, close = _standalone(monkeypatch, lambda: rows, module=module, t0=t0)
    try:
        _wait(page, "document.querySelector('.badge') && document.querySelector('.badge').textContent === 'Running'")
        assert page.evaluate("!!window.aclLqaProgress") is (module == "broken")
        assert page.evaluate("[...document.querySelectorAll('[data-progress]')].every(n => n.hidden)")
        _until_calls(page, state, 1)
        _until_armed(page, 1)  # ACL-3207: the next poll is armed before the clock moves
        assert state["calls"] == [rows[0]["request_id"]]
        page.clock.run_for(14900)
        page.wait_for_timeout(100)
        assert len(state["calls"]) == 1                       # a plain 15 s rhythm
        rows[0] = {**rows[0], "status": "succeeded", "result_urls": ["https://domain.com/y"]}
        page.clock.run_for(200)
        _wait(page, "document.querySelector('.badge').textContent === 'Succeeded'")
        assert len(state["calls"]) == 2
        page.clock.run_for(120000)
        page.wait_for_timeout(100)
        assert len(state["calls"]) == 2
        assert not errors, errors
    finally:
        close()


@pytest.mark.parametrize("cpu_slowdown", [1, 4], ids=["normal", "slow-cpu"])  # ACL-3207: hosted Linux timing
def test_standalone_page_polls_unknown_once_a_minute_and_shows_failed_reads_acl3081(monkeypatch, cpu_slowdown):
    t0 = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)
    t0_ms = int(t0.timestamp() * 1000)
    rows = [_page_rows(t0, status="unknown", jira_issue_key=None, estimate=None)]
    page, state, errors, close = _standalone(monkeypatch, lambda: rows, t0=t0, cpu_slowdown=cpu_slowdown)
    try:
        _wait(page, "document.querySelector('.badge') && document.querySelector('.badge').textContent === 'Needs attention'")
        assert page.evaluate("document.querySelectorAll('[data-progress]').length") == 0
        _until_calls(page, state, 1)
        assert len(state["calls"]) == 1
        assert _until_armed(page, 1) == [{"ms": 60000, "at": t0_ms}]  # the next read in a minute
        page.clock.run_for(59000)
        page.wait_for_timeout(100)
        assert len(state["calls"]) == 1
        page.clock.run_for(1500)
        _until_calls(page, state, 2)
        assert len(state["calls"]) == 2
        second = _until_armed(page, 2)[1]  # armed once that read and the list read are done (60-60.5 s)
        assert second["ms"] == 60000 and t0_ms + 60000 <= second["at"] <= t0_ms + 60500
        # a running request whose status read fails says so instead of a timer
        rows[0] = _page_rows(t0)
        state["fail"].add(rows[0]["request_id"])
        page.clock.run_for(60000)
        _wait(page, "document.querySelector('[data-progress]') && document.querySelector('[data-progress]')"
                    ".innerText.includes('Status not available right now')")
        assert "elapsed" not in page.locator("[data-progress]").inner_text()
        assert not errors, errors
    finally:
        close()


def test_retry_does_not_show_the_old_status_error_acl3081(monkeypatch):
    """Review F2 (Reviewer-R1206P): Retry clears the n8n error remembered for the unknown request."""
    t0 = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)
    rows = [_page_rows(t0, status="unknown", jira_issue_key=None, dispatch_state=None, estimate=None)]
    rid = rows[0]["request_id"]
    page, state, errors, close = _standalone(monkeypatch, lambda: rows, t0=t0)
    try:
        state["fail"].add(rid)  # n8n does not know the unknown request: status read → 502
        _until_calls(page, state, 1)

        def retry(r):
            # the server resends: 202, the row is accepted and sent; n8n now answers normally
            state["fail"].discard(rid)
            rows[0] = _page_rows(t0, status="accepted", jira_issue_key=None, dispatch_state=None,
                                 sent_at=t0.isoformat(), created_at=t0.isoformat())
            r.fulfill(status=202, content_type="application/json", body=json.dumps(rows[0]))

        page.route("**/retry", retry)  # registered last → wins over the generic route
        _wait(page, "!!document.querySelector('[data-retry]')")
        page.click("[data-retry]")
        _wait(page, "document.querySelector('.badge') && document.querySelector('.badge').textContent !== 'Needs attention'")
        _wait(page, "!!document.querySelector('[data-progress]') && !document.querySelector('[data-progress]').hidden")
        text = page.locator("[data-progress]").inner_text()
        assert "Status not available" not in text, text
        assert "Sent" in text
        assert not errors, errors
    finally:
        close()


def test_late_list_answer_does_not_repaint_over_a_newer_one_acl3081(monkeypatch):
    """Review gap: the page loadSeq guard. A list read that answers after a newer one is ignored."""
    t0 = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)
    unknown = _page_rows(t0, status="unknown", jira_issue_key=None, dispatch_state=None, estimate=None)
    rows = [unknown]
    rid = unknown["request_id"]
    page, state, errors, close = _standalone(monkeypatch, lambda: rows, t0=t0)
    try:
        _until_calls(page, state, 1)
        page.wait_for_timeout(300)               # the first load is over; count from the reload
        base, held = [None], []

        def listing(r):
            # the list read that follows the reloaded page's first status poll hangs
            if r.request.method == "GET" and base[0] is not None and len(state["calls"]) > base[0] and not held:
                held.append(r)
                return
            r.fallback()

        def retry(r):
            rows[0] = _page_rows(t0, status="accepted", jira_issue_key=None, dispatch_state=None,
                                 sent_at=t0.isoformat(), created_at=t0.isoformat())
            r.fulfill(status=202, content_type="application/json", body=json.dumps(rows[0]))

        page.route("**/api/limited-qa/requests", listing)
        page.route("**/retry", retry)
        base[0] = len(state["calls"])
        page.reload()
        _wait(page, "!!document.querySelector('[data-retry]')")
        for _ in range(250):
            if held:
                break
            page.wait_for_timeout(20)
        assert len(held) == 1
        page.click("[data-retry]")
        _wait(page, "document.querySelector('.badge') && document.querySelector('.badge').textContent !== 'Needs attention'")
        badge = page.evaluate("document.querySelector('.badge').textContent")
        held[0].fulfill(content_type="application/json", body=json.dumps({"requests": [unknown]}))
        page.wait_for_timeout(300)
        assert page.evaluate("document.querySelector('.badge').textContent") == badge
        assert page.locator("[data-retry]").count() == 0
        assert rid in state["calls"]
        assert not errors, errors
    finally:
        close()


class RaisingSession(FakeSession):
    """ACL-3177: the n8n DEV intake and status read fail with one requests exception."""

    def __init__(self, exc):
        super().__init__()
        self.exc = exc

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        raise self.exc

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        raise self.exc


@pytest.mark.parametrize("exc, said", [
    (__import__("requests").ReadTimeout("read timed out"), "did not answer within 35 s; it may still have received"),
    (__import__("requests").ConnectionError("refused"), "could not be reached (connection failed)"),
    (__import__("requests").exceptions.SSLError("bad cert"), "could not be reached (connection failed)"),
    (__import__("requests").ConnectTimeout("connect timed out"), "could not be reached (connection failed)"),
    (__import__("requests").exceptions.ChunkedEncodingError("cut"), "did not confirm whether"),
])
def test_submit_timeout_and_connect_error_are_told_apart_and_logged(monkeypatch, caplog, exc, said):
    enable(monkeypatch)
    client = limited_qa.LimitedQaClient(limited_qa.load_config(), RaisingSession(exc))
    payload = limited_qa.normalize_submission(submission())
    with caplog.at_level("WARNING", logger="src.web.limited_qa"):
        with pytest.raises(limited_qa.LimitedQaUpstreamError) as info:
            client.submit(payload)
    text = str(info.value)
    assert said in text and "LP duplication automation (n8n DEV)" in text
    assert "Retry uses the same request ID." in text and info.value.ambiguous is True
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert payload["request_id"] in logged and type(exc).__name__ in logged
    assert DEV_TOKEN not in logged and DEV_URL not in logged and "acm-dev-" not in logged


def test_status_read_failure_logs_the_exception_class(monkeypatch, caplog):
    import requests as _requests

    enable(monkeypatch)
    row = limited_qa.normalize_submission(submission())
    row.update({"status": "unknown", "created_at": "2026-12-10T10:00:00+00:00"})
    limited_qa.save_request(row)
    session = RaisingSession(_requests.ReadTimeout("slow"))
    monkeypatch.setattr(web_app, "_limited_qa_client",
                        lambda: limited_qa.LimitedQaClient(limited_qa.load_config(), session))
    web_app._lqa_forget_status(row["request_id"])
    with caplog.at_level("WARNING"):
        reply = TestClient(web_app.app, base_url="http://127.0.0.1").get(f"/api/limited-qa/requests/{row['request_id']}")
    assert reply.status_code == 502
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert row["request_id"] in logged and "ReadTimeout" in logged
    assert DEV_TOKEN not in logged and "acm-dev-" not in logged

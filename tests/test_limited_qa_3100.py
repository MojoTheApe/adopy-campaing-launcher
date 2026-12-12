"""ACL-3100: what ACL sends to the DEV n8n flow and what it shows back.

- n8n gets the BI account name (``KLD_BFM_080`` -> ``MKTOBFM080``, ``Doc659 - <name>`` -> ``Doc659``);
  the stored record keeps the dashboard label (busy guard, own-request filter, Keitaro alias).
- Retry resends the stored body and idempotency key unchanged.
- The Jira link from n8n is shown only for ``https://<x>.atlassian.net/browse/<same key>``; n8n
  texts are trimmed and never become HTML.

No test here can reach the network: every ``requests`` call raises (R7).
"""
from __future__ import annotations

import json
import uuid

import pytest

# ACL-3164: Keitaro and DEV Campaign Manager names come from the generic BI map of tests/conftest.py.
pytestmark = pytest.mark.usefixtures("generic_cm_map")
import requests
from fastapi.testclient import TestClient

from src.analysis_agent import account_names
from src.keitaro import client as keitaro
from src.web import app as web_app
from src.web import limited_qa
from tests.test_limited_qa import KNOWN_CMS, enable, submission


class _NetworkBlocked(AssertionError):
    pass


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """R7: a test that forgets to stub the client fails here instead of creating a DEV MAR ticket."""
    def refuse(self, *args, **kwargs):
        raise _NetworkBlocked(f"ACL-3100 tests must not reach the network: {args[:1]}")
    for name in ("request", "get", "post", "send"):
        monkeypatch.setattr(requests.Session, name, refuse)


class Recorder:
    """Stub for ``_limited_qa_client``: records every body; can fail the next submit as ambiguous."""

    def __init__(self):
        self.submissions = []
        self.ambiguous = 0

    def submit(self, payload):
        self.submissions.append(payload)
        if self.ambiguous:
            self.ambiguous -= 1
            raise limited_qa.LimitedQaUpstreamError("no answer", ambiguous=True)
        return {"request_id": payload["request_id"], "status": "running", "jira_issue_key": "MAR-123",
                "jira_issue_url": "https://example.atlassian.net/browse/MAR-123", "dispatch_state": "dispatched"}

    def status(self, request_id):
        return {"request_id": request_id, "status": "running"}


@pytest.fixture
def api(monkeypatch):
    enable(monkeypatch)
    stub = Recorder()
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: stub)
    monkeypatch.setattr(web_app, "_limited_qa_known_cms", lambda: KNOWN_CMS)
    return stub, TestClient(web_app.app, base_url="http://127.0.0.1:9090")


def _history():
    return {row["request_id"]: row for row in limited_qa._load_unlocked()}


# ── R7: the guard itself ──────────────────────────────────────────────────────────────────────

def test_an_unstubbed_client_cannot_reach_n8n(monkeypatch):
    enable(monkeypatch)
    client = limited_qa.LimitedQaClient(limited_qa.load_config())
    with pytest.raises(_NetworkBlocked):
        client.submit({"request_id": "x"})
    with pytest.raises(_NetworkBlocked):
        client.status("550e8400-e29b-41d4-a716-446655440000")


# ── Task 1: n8n_account_name ─────────────────────────────────────────────────────────────────

def _sent_name(label):
    """What reaches n8n for a dashboard label: ``_normalize_account`` (as today), then the BI name."""
    return limited_qa.n8n_account_name(limited_qa._normalize_account(label))


@pytest.mark.parametrize("label, sent", [
    ("KLD_BFM_080", "MKTOBFM080"),
    ("kld_bfm_080", "MKTOBFM080"),
    ("FacebookMKTOBFM080", "MKTOBFM080"),
    ("MKTOBFM080", "MKTOBFM080"),
    ("MKTOBFM021 EC", "MKTOBFM021"),
    ("KLD_BFM_080 Chile", "MKTOBFM080"),
    ("KLD_BFL_b98", "MKTOBFLB98"),
    ("Doc659 - Jane Roe", "Doc659"),
    ("FacebookDoc659 - Jane Roe", "Doc659"),
    ("Doc659 – Jane Roe", "Doc659"),
    # review F1: the ACL-3101 rules (bare/glued prefix, code-with-digit tail, spaced code)
    ("KLD_BFM_ 080", "MKTOBFM080"),
    ("KLD_ BFM_080", "MKTOBFM080"),
    ("Doc533 EC", "Doc533"),
    ("Doc 659 - Jane Roe", "Doc659"),
    ("MKTOBFM034", "MKTOBFM034"),
    ("Doc533", "Doc533"),
    # free text without a code: sent as today (the Keitaro alias only glues the words)
    ("Some Account", "Some Account"),
    ("Main 1", "Main 1"),
    ("Facebook - Jane Roe", "Jane Roe"),
    # no valid alias at all: today's value, never another account's id
    ("KLD_BFM_08ß", "KLD_BFM_08ß"),
    (None, None),
    ("", None),
    ("   ", None),
])
def test_n8n_gets_the_bi_account_name(label, sent):
    assert _sent_name(label) == sent


@pytest.mark.parametrize("label", [
    "KLD_BFM_080", "MKTOBFM021 EC", "Doc659 - Jane Roe", "Doc533 EC", "Doc 659 - Jane Roe", "Some Account",
    "KLD_BFL_b98", "Facebook - Jane Roe",
])
def test_the_bi_name_is_stable(label):
    once = _sent_name(label)
    assert limited_qa.n8n_account_name(once) == once
    # the stored body is re-normalized on Retry: a sent name passes unchanged
    assert limited_qa._normalize_account(once) == once


def test_without_the_rules_file_the_name_is_sent_as_today(monkeypatch, tmp_path):
    monkeypatch.setattr(account_names, "_RULES_PATH", tmp_path / "missing.json")
    account_names._CACHE.update(stamp=None, rules=[], checked=0.0)
    try:
        assert _sent_name("KLD_BFM_080") == "KLD_BFM_080"
        assert _sent_name("MKTOBFM021 EC") == "MKTOBFM021"  # code-with-digit tail drop needs no rules
        assert _sent_name("Doc659 - Jane Roe") == "Doc659"  # does not need the rules
    finally:
        account_names._CACHE.update(stamp=None, rules=[], checked=0.0)


@pytest.mark.parametrize("label", [
    "KLD_BFM_080", "kld_bfm_080", "FacebookMKTOBFM080", "MKTOBFM080", "MKTOBFM021 EC", "KLD_BFM_080 Chile",
    "KLD_BFL_b98", "Doc659 - Jane Roe", "FacebookDoc659 - Jane Roe", "Doc659 – Jane Roe", "MKTOBFM034",
    "Doc533", "Doc533 EC", "Doc 659 - Jane Roe", "KLD_BFM_ 080", "KLD_ BFM_080", "KLD_BFM_080 - Jane Roe",
    # review F1b: a bare BI prefix with the id after a space is a rule name, not free text
    "MKTOBFM 080", "FacebookMKTOBFM 080", "Facebook MKTOBFM 080", "mktobfm 0b",
])
def test_n8n_and_keitaro_name_the_account_the_same(label):
    """Review F1 / R8: the n8n name is the Keitaro alias without "Facebook" (ACL-3101 owner rule)."""
    normalized = limited_qa._normalize_account(label)
    assert _sent_name(label) == keitaro.alias_for(normalized)[8:]


@pytest.mark.parametrize("label", ["KLD_BFM_08ß", "KLD_BFM_08ſ0", "KLD_BFM_08K"])
def test_non_ascii_never_becomes_another_account(label):
    sent = _sent_name(label)
    assert sent == limited_qa._normalize_account(label)
    assert sent.isascii() is False


def test_an_unexpected_alias_error_sends_the_label(monkeypatch, caplog):
    """Review N1: a helper bug never turns Generate into a 500; the label goes out as today."""
    def boom(_):
        raise RuntimeError("helper bug")
    monkeypatch.setattr(keitaro, "alias_for", boom)
    with caplog.at_level("WARNING"):
        assert limited_qa.n8n_account_name("KLD_BFM_080") == "KLD_BFM_080"
    assert "helper bug" in caplog.text


def test_a_rule_hit_with_an_odd_id_is_sent_as_today():
    assert _sent_name("KLD_BFM_08<0") == "KLD_BFM_08<0"


# ── Task 2: submit sends the BI name, the record keeps the label ────────────────────────────────

def test_submit_sends_the_bi_name_and_keeps_the_label(api):
    stub, client = api
    response = client.post("/api/limited-qa/requests", json=submission(facebook_account="KLD_BFM_080"))
    assert response.status_code == 202
    body = response.json()
    assert stub.submissions[0]["facebook_account"] == "MKTOBFM080"
    saved = _history()[body["request_id"]]
    assert saved["facebook_account"] == "KLD_BFM_080"
    assert saved["payload"] == stub.submissions[0]
    assert saved["payload"]["facebook_account"] == "MKTOBFM080"
    assert body["facebook_account"] == "KLD_BFM_080"
    assert "payload" not in body and "idempotency_key" not in body


def test_submit_without_an_account_sends_null(api):
    stub, client = api
    assert client.post("/api/limited-qa/requests", json=submission()).status_code == 202
    assert stub.submissions[0]["facebook_account"] is None


def test_the_label_still_holds_the_account_while_its_request_runs(api):
    stub, client = api
    first = client.post("/api/limited-qa/requests", json=submission(facebook_account="KLD_BFM_080"))
    assert first.status_code == 202 and first.json()["status"] == "running"
    other = client.post("/api/limited-qa/requests", json=submission(
        facebook_account="KLD_BFM_080", source_urls=["https://source.example/other"]))
    assert other.status_code == 409 and other.json()["busy"] is True
    assert len(stub.submissions) == 1
    # the repeated press of the same copy is found by the label too
    again = client.post("/api/limited-qa/requests", json=submission(facebook_account="KLD_BFM_080"))
    assert again.status_code == 200 and again.json()["duplicate_of_existing"] is True
    assert len(stub.submissions) == 1


def test_keitaro_still_gets_the_label(api, monkeypatch):
    from src.keitaro import client as keitaro
    _stub, client = api
    rid = client.post("/api/limited-qa/requests", json=submission(facebook_account="KLD_BFM_080")).json()["request_id"]
    limited_qa.save_request({**_history()[rid], "status": "succeeded", "result_urls": ["https://domain.com/a"]})
    calls = []
    monkeypatch.setattr(keitaro, "create_tracking_link", lambda *a: calls.append(a) or {
        "offer_id": 1, "offer_ids": [1], "campaign_id": 2, "alias": "AbCd1234", "tracking_url": "https://t.example/x"})
    limited_qa.create_tracking_link(rid, "Brand", "230")
    assert calls[0][4] == "KLD_BFM_080"


# ── Task 3: idempotency key and Retry ─────────────────────────────────────────────────────────

def test_the_body_carries_the_idempotency_key_and_retry_resends_it_unchanged(api):
    stub, client = api
    stub.ambiguous = 1
    first = client.post("/api/limited-qa/requests", json=submission(facebook_account="Doc659 - Jane Roe"))
    assert first.status_code == 202 and first.json()["status"] == "unknown"
    rid = first.json()["request_id"]
    sent = stub.submissions[0]
    assert sent["idempotency_key"] == "acm-dev:" + rid
    assert sent["facebook_account"] == "Doc659"
    retry = client.post(f"/api/limited-qa/requests/{rid}/retry", json={})
    assert retry.status_code == 202
    assert stub.submissions[1] == sent
    assert _history()[rid]["facebook_account"] == "Doc659 - Jane Roe"


def test_retry_twice_keeps_the_stored_body_byte_identical(api):
    """Review N5: two ambiguous Retries resend the same body and never rewrite the stored one."""
    stub, client = api
    stub.ambiguous = 2  # the submit and the first Retry get no answer, the second Retry does
    first = client.post("/api/limited-qa/requests", json=submission(facebook_account="KLD_BFM_ 080"))
    rid = first.json()["request_id"]
    stored = json.dumps(_history()[rid]["payload"], sort_keys=True)
    assert client.post(f"/api/limited-qa/requests/{rid}/retry", json={}).status_code == 502
    assert _history()[rid]["status"] == "unknown"
    assert json.dumps(_history()[rid]["payload"], sort_keys=True) == stored
    assert client.post(f"/api/limited-qa/requests/{rid}/retry", json={}).status_code == 202
    assert json.dumps(_history()[rid]["payload"], sort_keys=True) == stored
    assert len(stub.submissions) == 3 and all(body == stub.submissions[0] for body in stub.submissions)
    assert stub.submissions[0]["facebook_account"] == "MKTOBFM080"
    assert stub.submissions[0]["idempotency_key"] == "acm-dev:" + rid


def test_retry_never_rewrites_an_old_body(api):
    """An ``unknown`` request from before ACL-3100 may already be at n8n: same key, same body."""
    stub, client = api
    row = limited_qa.normalize_submission(submission(facebook_account="KLD_BFM_080"), known_requesters=KNOWN_CMS)
    assert row["facebook_account"] == "KLD_BFM_080"  # the old body sent the label
    limited_qa.save_request({**row, "payload": dict(row), "status": "unknown",
                             "created_at": "2026-12-06T07:00:00+00:00"})
    assert client.post(f"/api/limited-qa/requests/{row['request_id']}/retry", json={}).status_code == 202
    assert stub.submissions == [row]
    saved = _history()[row["request_id"]]
    assert saved["payload"] == row and saved["facebook_account"] == "KLD_BFM_080"


def test_a_repeated_press_resends_an_unknown_request_unchanged(api):
    stub, client = api
    stub.ambiguous = 1
    first = client.post("/api/limited-qa/requests", json=submission(facebook_account="KLD_BFM_080"))
    assert first.json()["status"] == "unknown"
    again = client.post("/api/limited-qa/requests", json=submission(facebook_account="KLD_BFM_080"))
    assert again.status_code == 200 and again.json()["duplicate_of_existing"] is True
    assert stub.submissions[1] == stub.submissions[0]
    assert stub.submissions[1]["facebook_account"] == "MKTOBFM080"


def test_a_legacy_record_without_a_body_is_resent_from_its_fields(api):
    """Records older than the stored ``payload`` are resent from their top-level fields, as before."""
    stub, client = api
    row = limited_qa.normalize_submission(submission(facebook_account="KLD_BFM_080"), known_requesters=KNOWN_CMS)
    limited_qa.save_request({**row, "status": "unknown", "created_at": "2026-12-06T07:00:00+00:00"})
    assert client.post(f"/api/limited-qa/requests/{row['request_id']}/retry", json={}).status_code == 202
    assert stub.submissions[0]["facebook_account"] == "KLD_BFM_080"
    assert stub.submissions[0]["idempotency_key"] == row["idempotency_key"]


# ── Task 4: what n8n sends back ──────────────────────────────────────────────────────────────

LOCAL = {"request_id": "550e8400-e29b-41d4-a716-446655440000", "status": "running"}
GOOD = "https://example.atlassian.net/browse/MAR-49625"


@pytest.mark.parametrize("url, kept", [
    (GOOD, GOOD),
    ("https://mar-adopy.atlassian.net/browse/MAR-49625", "https://mar-adopy.atlassian.net/browse/MAR-49625"),
    ("javascript:alert(1)", None),
    ("http://example.atlassian.net/browse/MAR-49625", None),
    ("https://evil.example/browse/MAR-49625", None),
    ("https://example.atlassian.net.evil.example/browse/MAR-49625", None),
    ("https://user@example.atlassian.net/browse/MAR-49625", None),
    ("https://example.atlassian.net/browse/MAR-1", None),
    ("https://example.atlassian.net/browse/MAR-49625?x=1", None),
    ("https://example.atlassian.net:8443/browse/MAR-49625", None),
    (42, None),
])
def test_only_a_jira_link_to_the_same_task_is_kept(url, kept):
    merged = limited_qa.merge_status(LOCAL, {"status": "failed", "jira_issue_key": "MAR-49625", "jira_issue_url": url})
    assert merged["jira_issue_url"] == kept
    assert merged["jira_issue_key"] == "MAR-49625"


def test_a_link_without_a_valid_key_is_dropped():
    merged = limited_qa.merge_status(LOCAL, {"jira_issue_key": "<b>x</b>", "jira_issue_url": GOOD})
    assert merged["jira_issue_url"] is None


def test_jira_status_and_reasons_are_short_texts():
    merged = limited_qa.merge_status(LOCAL, {
        "status": "failed", "jira_issue_key": "MAR-49625", "jira_status": "x" * 61,
        "error": {"nested": True},
        "result_items": [
            {"index": 0, "state": "failed", "url": None, "reason": "  Source page not reachable  "},
            {"index": 1, "state": "failed", "url": None, "error": "e" * 400},
            {"index": 2, "state": "failed", "url": None, "error": 5},
            {"index": 3, "state": "ready", "url": "https://domain.com/a"},
            "not an item",
        ]})
    assert merged["jira_status"] is None
    assert merged["error"] is None
    items = merged["result_items"]
    assert items[0] == {"index": 0, "state": "failed", "url": None, "reason": "  Source page not reachable  ",
                        "error": "Source page not reachable"}
    assert items[1]["error"] == "e" * 300
    assert items[2]["error"] == "5"  # review N4: a numeric code is still a reason
    assert items[3] == {"index": 3, "state": "ready", "url": "https://domain.com/a"}
    assert items[4] == "not an item"
    good = limited_qa.merge_status(LOCAL, {"jira_status": " In Progress ", "error": " Boom " + "y" * 400})
    assert good["jira_status"] == "In Progress"
    assert good["error"] == ("Boom " + "y" * 400)[:300]


def test_an_answer_without_jira_fields_keeps_what_was_stored():
    stored = {**LOCAL, "jira_issue_key": "MAR-49625", "jira_issue_url": GOOD, "jira_status": "In Progress"}
    merged = limited_qa.merge_status(stored, {"status": "running"})
    assert (merged["jira_issue_key"], merged["jira_issue_url"], merged["jira_status"]) == (
        "MAR-49625", GOOD, "In Progress")


def test_the_list_cleans_rows_stored_before_this_change(api):
    """Finished rows are never polled again: the list answer cleans the stored link too."""
    _stub, client = api
    row = limited_qa.normalize_submission(submission(), known_requesters=KNOWN_CMS)
    limited_qa.save_request({**row, "payload": dict(row), "status": "failed", "jira_issue_key": "MAR-49625",
                             "jira_issue_url": "javascript:alert(1)", "jira_status": "In Progress",
                             "created_at": "2026-12-07T10:00:00+00:00"})
    shown = client.get("/api/limited-qa/requests").json()["requests"][0]
    assert shown["jira_issue_url"] is None
    assert shown["jira_issue_key"] == "MAR-49625" and shown["jira_status"] == "In Progress"
    good = {**row, "request_id": str(uuid.uuid4()), "status": "failed",
            "jira_issue_key": "MAR-49625", "jira_issue_url": GOOD, "created_at": "2026-12-07T11:00:00+00:00"}
    limited_qa.save_request(good)
    assert client.get("/api/limited-qa/requests").json()["requests"][0]["jira_issue_url"] == GOOD


# ── review additions ─────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("label", [
    "-", "Doc659 -", " - Jane Roe", "x" * 100, "Счёт 5 - Иван", "KLD_BFM_", "KLD_BFM_080 - Jane Roe",
    "Doc659 -- Jane", "a - b - c",
])
def test_odd_labels_never_raise_and_never_send_an_empty_name(label):
    normalized = limited_qa._normalize_account(label)
    sent = limited_qa.n8n_account_name(normalized)
    assert sent is None if normalized is None else (isinstance(sent, str) and sent.strip() == sent and sent)


def _rules(monkeypatch, tmp_path, text):
    path = tmp_path / "rules.json"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(account_names, "_RULES_PATH", path)
    account_names._CACHE.update(stamp=None, rules=[], checked=0.0)


@pytest.fixture
def reset_rules():
    yield
    account_names._CACHE.update(stamp=None, rules=[], checked=0.0)


def test_a_broken_rules_file_sends_names_as_today(monkeypatch, tmp_path, reset_rules):
    _rules(monkeypatch, tmp_path, "{not json")
    assert _sent_name("KLD_BFM_080") == "KLD_BFM_080"
    assert _sent_name("Doc659 - Jane Roe") == "Doc659"


def test_a_rule_without_a_facebook_name_falls_through(monkeypatch, tmp_path, reset_rules):
    _rules(monkeypatch, tmp_path, '{"rules": [{"prefixes": ["KLD_BFM_", "MLX_BFM_"]}]}')
    assert _sent_name("KLD_BFM_080") == "KLD_BFM_080"
    assert _sent_name("KLD_BFM_080 - Jane Roe") == "KLD_BFM_080"


def test_a_dict_reason_shows_its_message_and_other_values_are_logged(caplog):
    merged = limited_qa.merge_status(LOCAL, {"status": "failed", "error": {"message": " Source down "},
                                             "result_items": [{"index": 0, "state": "failed", "error": ["x"]}]})
    assert merged["error"] == "Source down"
    assert "error" not in merged["result_items"][0]
    assert "item error is not text (list" in caplog.text and LOCAL["request_id"] in caplog.text


def test_a_numeric_reason_is_shown_as_text():
    merged = limited_qa.merge_status(LOCAL, {"status": "failed", "error": 404,
                                             "result_items": [{"index": 0, "state": "failed", "error": 500},
                                                              {"index": 1, "state": "failed", "error": True}]})
    assert merged["error"] == "404"
    assert merged["result_items"][0]["error"] == "500"
    assert "error" not in merged["result_items"][1]


def test_jira_status_of_sixty_characters_is_kept():
    assert limited_qa.merge_status(LOCAL, {"jira_status": "s" * 60})["jira_status"] == "s" * 60


def test_a_new_jira_key_drops_the_link_to_the_old_task():
    stored = {**LOCAL, "jira_issue_key": "MAR-1", "jira_issue_url": "https://example.atlassian.net/browse/MAR-1"}
    assert limited_qa.merge_status(stored, {"jira_issue_key": "MAR-2"})["jira_issue_url"] is None


def test_the_status_route_saves_and_answers_cleaned_n8n_fields(api, monkeypatch):
    stub, client = api
    rid = client.post("/api/limited-qa/requests", json=submission()).json()["request_id"]
    monkeypatch.setattr(stub, "status", lambda request_id: {
        "request_id": request_id, "status": "failed", "jira_issue_key": "MAR-123",
        "jira_issue_url": "https://evil.example/browse/MAR-123", "jira_status": "In Progress",
        "error": {"message": "Source page not reachable"},
        "result_items": [{"index": 0, "state": "failed", "url": None, "reason": "<b>down</b>"}]})
    web_app._lqa_forget_status(rid)
    body = client.get(f"/api/limited-qa/requests/{rid}").json()
    saved = _history()[rid]
    for row in (body, saved):
        assert row["status"] == "failed" and row["jira_issue_url"] is None
        assert row["error"] == "Source page not reachable"
        assert row["result_items"][0]["error"] == "<b>down</b>"

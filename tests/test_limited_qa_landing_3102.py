"""ACL-3102: the server side of the landing check — store, status route, manual route, pool, switch.

No network: an autouse fixture blocks HTTP and DNS; the check itself (``landing_check.check_urls``) is a
controllable stub, and the n8n client raises if a finished request would call it.
"""
from __future__ import annotations

import json
import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

# ACL-3164: the DEV Campaign Manager list comes from the generic BI map of tests/conftest.py.
pytestmark = pytest.mark.usefixtures("generic_cm_map")
import requests
from fastapi.testclient import TestClient

from src.web import app as web_app
from src.web import landing_check as lc
from src.web import limited_qa
from tests.test_limited_qa import enable, submission

DOMAIN = "example-landing.test"
LANDING = f"https://lp.{DOMAIN}/offer/"
T0 = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a test reached the real network")

    monkeypatch.setattr(requests.Session, "request", refuse)
    monkeypatch.setattr(requests, "request", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


@pytest.fixture(autouse=True)
def _landing(monkeypatch):
    enable(monkeypatch)
    monkeypatch.setenv("ACL_LQA_LANDING_CHECK", "1")
    clock = {"now": T0}
    monkeypatch.setattr(web_app, "_lqa_now", lambda: clock["now"])
    web_app._lqa_landing_inflight.clear()
    web_app._lqa_landing_last.clear()
    web_app._lqa_landing_started.clear()
    web_app._lqa_landing_unsaved.clear()
    web_app._lqa_status_cache.clear()
    web_app._lqa_status_inflight.clear()
    yield clock
    for future in list(web_app._lqa_landing_inflight.values()):
        future.result(timeout=10)
    web_app._lqa_landing_inflight.clear()
    web_app._lqa_landing_last.clear()
    web_app._lqa_landing_started.clear()
    web_app._lqa_landing_unsaved.clear()


class N8nMustNotBeCalled:
    def status(self, request_id):
        raise AssertionError("n8n was asked about a finished request")

    def submit(self, payload):
        raise AssertionError("n8n submit")


class Checks:
    """Stub for ``landing_check.check_urls``: records calls; answers ``state`` or waits on ``gate``."""

    def __init__(self, state="not_ready", http_status=404):
        self.calls: list[tuple] = []
        self.state, self.http_status = state, http_status
        self.gate: threading.Event | None = None
        self.started = threading.Event()
        self.error: BaseException | None = None

    def __call__(self, urls, target_domain, **kwargs):
        self.calls.append((list(urls), target_domain))
        self.started.set()
        if self.gate is not None:
            assert self.gate.wait(10)
        if self.error is not None:
            raise self.error
        return [{"url": url, "state": self.state, "http_status": self.http_status, "reason": None,
                 "location_host": None, "cdn": {"cache_status": None, "age": None}} for url in urls]


@pytest.fixture
def checks(monkeypatch):
    stub = Checks()
    monkeypatch.setattr(web_app._landing_check, "check_urls", stub)
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: N8nMustNotBeCalled())
    return stub


def api() -> TestClient:
    return TestClient(web_app.app, base_url="http://127.0.0.1:9090")


def finished(status="succeeded", **changes) -> dict:
    row = limited_qa.normalize_submission(submission(target_domain=DOMAIN))
    record = {**row, "payload": dict(row), "status": status, "result_urls": [LANDING],
              "created_at": (T0 - timedelta(minutes=5)).isoformat(),
              "completed_at": (T0 - timedelta(minutes=1)).isoformat(),
              "ready_seen_at": (T0 - timedelta(minutes=1)).isoformat()}
    record.update(changes)
    limited_qa.save_request(record)
    return record


def wait_idle(rid: str) -> None:
    future = web_app._lqa_landing_inflight.get(rid)
    if future is not None:
        future.result(timeout=10)
    for _ in range(200):
        if rid not in web_app._lqa_landing_inflight:
            return
        time.sleep(0.01)
    raise AssertionError("the landing check did not finish")


def history_file() -> Path:
    return limited_qa._history_path()


# ── B1: off by default in tests, and off means today's behaviour ───────────────────────────────


def test_check_disabled_by_default_in_tests(monkeypatch, checks):
    monkeypatch.delenv("ACL_LQA_LANDING_CHECK")
    monkeypatch.setenv("ACL_LQA_LANDING_CHECK", "0")
    record = finished()
    body = api().get(f"/api/limited-qa/requests/{record['request_id']}").json()
    assert "landing_check" not in body and checks.calls == []
    listed = api().get("/api/limited-qa/requests").json()["requests"]
    assert all("landing_check" not in row for row in listed)


def test_conftest_turns_the_check_off():
    import os
    import re
    assert os.environ.get("ACL_LQA_LANDING_CHECK") == "1"  # this module turned it on
    from tests import conftest
    source = Path(conftest.__file__).read_text(encoding="utf-8")
    assert re.search(r'^os\.environ\["ACL_LQA_LANDING_CHECK"\] = "0"$', source, re.M)


def test_check_is_on_by_default_in_the_app(monkeypatch, checks):
    monkeypatch.delenv("ACL_LQA_LANDING_CHECK")
    assert web_app._lqa_landing_on() is True
    record = finished()
    body = api().get(f"/api/limited-qa/requests/{record['request_id']}").json()
    assert body["landing_check"]["state"] == "checking"
    wait_idle(record["request_id"])
    assert len(checks.calls) == 1


# ── B7 / R7: a finished request never asks n8n; the read is read-only ─────────────────────────


def test_terminal_status_read_skips_n8n_and_runs_the_check(checks):
    record = finished()
    first = api().get(f"/api/limited-qa/requests/{record['request_id']}")
    assert first.status_code == 200 and first.json()["landing_check"]["state"] == "checking"
    wait_idle(record["request_id"])
    assert checks.calls == [([LANDING], DOMAIN)]
    stored = limited_qa.get_request(record["request_id"])["landing_check"]
    assert stored["state"] == "not_ready" and stored["attempts"] == 1
    assert stored["results"][0]["http_status"] == 404
    again = api().get(f"/api/limited-qa/requests/{record['request_id']}").json()["landing_check"]
    assert again["state"] == "not_ready" and again["auto"] is True
    assert again["next_at"] == (T0 + timedelta(seconds=30)).isoformat()


@pytest.mark.parametrize("status", ["succeeded", "failed"])
def test_terminal_poll_does_not_rewrite_history(checks, status):
    record = finished(status, landing_check={"state": "ok", "checked_at": T0.isoformat(), "results": []})
    before = history_file().read_bytes()
    stamp = history_file().stat().st_mtime_ns
    body = api().get(f"/api/limited-qa/requests/{record['request_id']}")
    assert body.status_code == 200 and checks.calls == []
    assert history_file().read_bytes() == before and history_file().stat().st_mtime_ns == stamp


def test_active_request_path_unchanged_no_landing_check(monkeypatch, checks):
    row = limited_qa.normalize_submission(submission(target_domain=DOMAIN))
    limited_qa.save_request({**row, "payload": dict(row), "status": "running", "created_at": T0.isoformat(),
                             "sent_at": T0.isoformat()})
    calls = []

    class Running:
        def status(self, rid):
            calls.append(rid)
            return {"status": "running"}

    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: Running())
    body = api().get(f"/api/limited-qa/requests/{row['request_id']}").json()
    assert calls == [row["request_id"]] and body["status"] == "running" and "landing_check" not in body
    assert checks.calls == [] and "ready_seen_at" not in limited_qa.get_request(row["request_id"])


def test_ready_seen_at_is_set_once_and_the_check_starts_when_n8n_reports_done(monkeypatch, checks, _landing):
    row = limited_qa.normalize_submission(submission(target_domain=DOMAIN))
    limited_qa.save_request({**row, "payload": dict(row), "status": "running", "created_at": T0.isoformat(),
                             "sent_at": T0.isoformat()})

    class Done:
        def status(self, rid):
            return {"status": "succeeded", "result_urls": [LANDING]}  # n8n sends no completed_at

    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: Done())
    body = api().get(f"/api/limited-qa/requests/{row['request_id']}").json()
    assert body["status"] == "succeeded" and body["landing_check"]["state"] == "checking"
    wait_idle(row["request_id"])
    assert limited_qa.get_request(row["request_id"])["ready_seen_at"] == T0.isoformat()
    _landing["now"] = T0 + timedelta(minutes=10)
    limited_qa.save_request({**limited_qa.get_request(row["request_id"]), "ready_seen_at": None})
    assert limited_qa.get_request(row["request_id"])["ready_seen_at"] == T0.isoformat()  # never goes back


# ── B2/B3: the route never waits; one check per request; pool isolation ───────────────────────


def test_status_answers_immediately_while_check_runs(checks):
    checks.gate = threading.Event()
    record = finished()
    started = time.monotonic()
    body = api().get(f"/api/limited-qa/requests/{record['request_id']}").json()
    assert time.monotonic() - started < 1.0 and body["landing_check"]["state"] == "checking"
    assert checks.started.wait(5)
    again = api().get(f"/api/limited-qa/requests/{record['request_id']}").json()
    assert again["landing_check"]["state"] == "checking" and len(checks.calls) == 1
    checks.gate.set()
    wait_idle(record["request_id"])


def test_concurrent_polls_share_one_check(checks):
    checks.gate = threading.Event()
    record = finished()
    for _ in range(5):
        assert api().get(f"/api/limited-qa/requests/{record['request_id']}").status_code == 200
    checks.gate.set()
    wait_idle(record["request_id"])
    assert len(checks.calls) == 1


def test_inflight_kept_until_thread_ends(checks, _landing):
    checks.gate = threading.Event()
    record = finished()
    api().get(f"/api/limited-qa/requests/{record['request_id']}")
    assert checks.started.wait(5)
    _landing["now"] = T0 + timedelta(minutes=5)  # the throttle is long over, the thread still runs
    api().get(f"/api/limited-qa/requests/{record['request_id']}")
    assert len(checks.calls) == 1
    checks.gate.set()
    wait_idle(record["request_id"])


def test_landing_pool_full_does_not_block_list_or_other_requests(monkeypatch, checks):
    checks.gate = threading.Event()
    records = [finished(), finished(), finished()]
    for record in records:
        api().get(f"/api/limited-qa/requests/{record['request_id']}")
    assert checks.started.wait(5)
    started = time.monotonic()
    listed = api().get("/api/limited-qa/requests")
    assert listed.status_code == 200 and len(listed.json()["requests"]) == 3
    third = api().get(f"/api/limited-qa/requests/{records[2]['request_id']}").json()
    assert third["landing_check"]["state"] == "checking"  # queued, not saved as a timeout
    assert time.monotonic() - started < 2.0
    checks.gate.set()
    for record in records:
        wait_idle(record["request_id"])
    assert len(checks.calls) == 3
    states = {limited_qa.get_request(r["request_id"])["landing_check"]["state"] for r in records}
    assert states == {"not_ready"}


def test_check_that_raises_still_answers_200(checks, caplog):
    checks.error = RuntimeError("bug")
    record = finished()
    assert api().get(f"/api/limited-qa/requests/{record['request_id']}").status_code == 200
    wait_idle(record["request_id"])
    stored = limited_qa.get_request(record["request_id"])["landing_check"]
    assert (stored["state"], stored["reason"]) == ("error", "internal")
    body = api().get(f"/api/limited-qa/requests/{record['request_id']}")
    assert body.status_code == 200 and body.json()["landing_check"]["state"] == "error"


# ── B4/B6/R4: throttle and store ───────────────────────────────────────────────────────────────


def test_checks_throttled_to_once_per_30s_across_polls(checks, _landing):
    record = finished()
    rid = record["request_id"]
    api().get(f"/api/limited-qa/requests/{rid}")
    wait_idle(rid)
    for seconds in (5, 15, 29):
        _landing["now"] = T0 + timedelta(seconds=seconds)
        api().get(f"/api/limited-qa/requests/{rid}")
    assert len(checks.calls) == 1
    _landing["now"] = T0 + timedelta(seconds=30)
    api().get(f"/api/limited-qa/requests/{rid}")
    wait_idle(rid)
    assert len(checks.calls) == 2
    assert limited_qa.get_request(rid)["landing_check"]["attempts"] == 2


def test_failed_save_keeps_throttle(monkeypatch, checks, _landing):
    record = finished()
    rid = record["request_id"]

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(limited_qa, "save_landing_check", broken)
    api().get(f"/api/limited-qa/requests/{rid}")
    wait_idle(rid)
    _landing["now"] = T0 + timedelta(seconds=10)
    api().get(f"/api/limited-qa/requests/{rid}")
    assert len(checks.calls) == 1


def test_check_saved_without_dropping_a_concurrent_keitaro_link(checks):
    checks.gate = threading.Event()
    record = finished()
    rid = record["request_id"]
    api().get(f"/api/limited-qa/requests/{rid}")
    assert checks.started.wait(5)
    link = {"campaign_id": 7, "tracking_url": "https://track.example-landing.test/c"}
    limited_qa.save_request({**limited_qa.get_request(rid), "keitaro": link})
    checks.gate.set()
    wait_idle(rid)
    stored = limited_qa.get_request(rid)
    assert stored["keitaro"] == link and stored["landing_check"]["state"] == "not_ready"


def test_status_save_from_old_copy_keeps_landing_check():
    record = finished()
    old_copy = limited_qa.get_request(record["request_id"])
    limited_qa.save_landing_check(record["request_id"], {"state": "ok", "checked_at": T0.isoformat(),
                                                         "results": []})
    limited_qa.save_request(old_copy)  # e.g. a slow status save that read the row before the check
    assert limited_qa.get_request(record["request_id"])["landing_check"]["state"] == "ok"
    newer = {"state": "not_ready", "checked_at": (T0 + timedelta(seconds=40)).isoformat(), "results": []}
    limited_qa.save_request({**old_copy, "landing_check": newer})
    assert limited_qa.get_request(record["request_id"])["landing_check"]["state"] == "not_ready"


def test_save_link_keeps_landing_check():
    record = finished()
    old_copy = limited_qa.get_request(record["request_id"])
    limited_qa.save_landing_check(record["request_id"], {"state": "not_ready", "checked_at": T0.isoformat(),
                                                         "results": []})
    saved = limited_qa._save_link(record["request_id"], old_copy, {"campaign_id": 9})
    assert saved["landing_check"]["state"] == "not_ready"
    assert limited_qa.get_request(record["request_id"])["landing_check"]["state"] == "not_ready"


def test_save_landing_check_counts_attempts_and_keeps_the_first_time():
    record = finished()
    rid = record["request_id"]
    limited_qa.save_landing_check(rid, {"state": "not_ready", "checked_at": T0.isoformat(), "results": []})
    later = (T0 + timedelta(seconds=30)).isoformat()
    saved = limited_qa.save_landing_check(rid, {"state": "ok", "checked_at": later, "results": []})
    assert (saved["attempts"], saved["first_checked_at"], saved["checked_at"]) == (2, T0.isoformat(), later)
    assert limited_qa.save_landing_check("550e8400-e29b-41d4-a716-446655440000",
                                         {"state": "ok", "checked_at": later, "results": []}) is None


# ── window, manual route ───────────────────────────────────────────────────────────────────────


def test_no_automatic_check_after_the_window(checks, _landing):
    record = finished(landing_check={"state": "not_ready", "checked_at": T0.isoformat(), "results": []})
    _landing["now"] = T0 + timedelta(minutes=31)
    body = api().get(f"/api/limited-qa/requests/{record['request_id']}").json()
    assert checks.calls == [] and body["landing_check"]["auto"] is False
    assert body["landing_check"]["state"] == "not_ready"


def test_old_record_is_not_polled(checks, _landing):
    record = finished(ready_seen_at=None, completed_at=(T0 - timedelta(days=8)).isoformat())
    body = api().get(f"/api/limited-qa/requests/{record['request_id']}").json()
    assert checks.calls == [] and body["landing_check"] == {
        "state": "not_checked", "auto": False, "next_at": None, "checked_at": None, "attempts": 0, "results": []}


def test_pre_upgrade_record_is_checked_once(checks, _landing):
    record = finished(ready_seen_at=None, completed_at=(T0 - timedelta(days=2)).isoformat())
    api().get(f"/api/limited-qa/requests/{record['request_id']}")
    wait_idle(record["request_id"])
    _landing["now"] = T0 + timedelta(minutes=1)
    body = api().get(f"/api/limited-qa/requests/{record['request_id']}").json()
    assert len(checks.calls) == 1 and body["landing_check"]["auto"] is False


def test_manual_check_after_window(checks, _landing):
    record = finished(landing_check={"state": "not_ready", "checked_at": T0.isoformat(), "results": []})
    _landing["now"] = T0 + timedelta(minutes=40)
    response = api().post(f"/api/limited-qa/requests/{record['request_id']}/landing-check")
    assert response.status_code == 200 and response.json()["landing_check"]["state"] == "checking"
    wait_idle(record["request_id"])
    assert len(checks.calls) == 1


def test_manual_check_throttled(checks, _landing):
    record = finished(landing_check={"state": "not_ready", "checked_at": T0.isoformat(), "results": []})
    _landing["now"] = T0 + timedelta(seconds=10)
    response = api().post(f"/api/limited-qa/requests/{record['request_id']}/landing-check")
    body = response.json()
    assert response.status_code == 429 and body["throttled"] is True and "30 s" in body["error"]
    assert checks.calls == [] and body["landing_check"]["state"] == "not_ready"
    assert body["landing_check"]["next_at"] == (T0 + timedelta(seconds=30)).isoformat()


@pytest.mark.parametrize("rid, status", [("not-a-uuid", 400), ("550e8400-e29b-41d4-a716-446655440000", 404)])
def test_manual_check_bad_ids(checks, rid, status):
    assert api().post(f"/api/limited-qa/requests/{rid}/landing-check").status_code == status


def test_manual_check_of_an_unfinished_request_is_refused(checks):
    row = limited_qa.normalize_submission(submission(target_domain=DOMAIN))
    limited_qa.save_request({**row, "payload": dict(row), "status": "running", "created_at": T0.isoformat()})
    response = api().post(f"/api/limited-qa/requests/{row['request_id']}/landing-check")
    assert response.status_code == 409 and checks.calls == []


# ── public view ────────────────────────────────────────────────────────────────────────────────


def test_public_view_has_landing_check_and_no_secrets(checks):
    record = finished(landing_check={
        "state": "redirected", "checked_at": T0.isoformat(), "attempts": 3, "first_checked_at": T0.isoformat(),
        "secret": "x", "results": [
            {"url": LANDING, "state": "not_ready", "http_status": 302, "reason": "redirect_elsewhere",
             "location_host": "<img src=x onerror=alert(1)>", "cdn": {"cache_status": "<b>", "age": -1},
             "extra": "dropped"},
            "junk"]})
    listed = next(r for r in api().get("/api/limited-qa/requests").json()["requests"]
                  if r["request_id"] == record["request_id"])
    view = listed["landing_check"]
    assert set(view) == {"state", "checked_at", "attempts", "results", "auto", "next_at"}
    assert view["state"] == "error"  # an unknown stored state is not passed through
    assert view["results"] == [{"url": LANDING, "state": "not_ready", "http_status": 302,
                                "reason": "redirect_elsewhere", "location_host": None,
                                "cdn": {"cache_status": None, "age": None}}]
    for key in ("payload", "idempotency_key", "token"):
        assert key not in listed


def test_list_route_makes_no_network_call(checks):
    finished()
    assert api().get("/api/limited-qa/requests").status_code == 200
    assert checks.calls == [] and web_app._lqa_landing_inflight == {}


def test_tracking_link_is_created_although_the_landing_does_not_open(monkeypatch):
    """Q2-A: the server keeps the n8n-ready rule; a 404 check never refuses a Keitaro link (route level)."""
    from src.keitaro import client as keitaro
    from tests.test_keitaro_link_3045 import LINK
    record = finished(facebook_account="Demo Account",
                      landing_check={"state": "not_ready", "checked_at": T0.isoformat(), "results": []})
    calls = []
    monkeypatch.setattr(keitaro, "create_tracking_link", lambda *a: calls.append(a) or dict(LINK))
    monkeypatch.setattr(keitaro, "manager", lambda who: {"id": "1005", "initials": "XX", "name": "Manager A"})
    monkeypatch.setattr(keitaro, "offer_name", lambda *a: "Campaign name")
    response = api().post(f"/api/limited-qa/requests/{record['request_id']}/tracking-link",
                          json={"brand": "Asset", "domain_id": "230"})
    assert response.status_code == 200, response.text
    assert len(calls) == 1 and response.json()["keitaro"]["campaign_id"] == LINK["campaign_id"]
    assert lc.ready(record) is True


def test_manual_check_refuses_the_other_environment(checks):
    record = finished(environment="prod")
    response = api().post(f"/api/limited-qa/requests/{record['request_id']}/landing-check")
    assert response.status_code == 409 and checks.calls == []


def test_manual_check_when_switched_off(monkeypatch, checks):
    monkeypatch.setenv("ACL_LQA_LANDING_CHECK", "0")
    record = finished()
    response = api().post(f"/api/limited-qa/requests/{record['request_id']}/landing-check")
    assert response.status_code == 409 and checks.calls == []


# ── review fixes: isolation and honest states ─────────────────────────────────────────────────


BAD_CHECK = {"state": "not_ready", "checked_at": "9999-12-31T23:59:59+00:00", "attempts": "x",
             "results": [{"url": LANDING, "state": "not_ready", "reason": ["x"], "http_status": True,
                          "cdn": {"age": {"a": 1}}}]}


def test_bad_stored_check_never_breaks_the_list_status_or_tracking_link(monkeypatch, checks, caplog):
    from src.keitaro import client as keitaro
    from tests.test_keitaro_link_3045 import LINK
    record = finished(facebook_account="Demo Account", landing_check=BAD_CHECK)
    rid = record["request_id"]
    listed = api().get("/api/limited-qa/requests")
    assert listed.status_code == 200
    row = next(r for r in listed.json()["requests"] if r["request_id"] == rid)
    assert row["landing_check"]["state"] == "error"
    assert api().get(f"/api/limited-qa/requests/{rid}").status_code == 200
    monkeypatch.setattr(keitaro, "create_tracking_link", lambda *a: dict(LINK))
    monkeypatch.setattr(keitaro, "manager", lambda who: {"id": "1005", "initials": "XX", "name": "Manager A"})
    monkeypatch.setattr(keitaro, "offer_name", lambda *a: "Campaign name")
    made = api().post(f"/api/limited-qa/requests/{rid}/tracking-link", json={"brand": "Asset", "domain_id": "230"})
    assert made.status_code == 200 and made.json()["keitaro"]["campaign_id"] == LINK["campaign_id"]
    assert "could not be shown" in caplog.text


def test_unhashable_reason_is_dropped_not_raised():
    view = web_app._lqa_landing_result({"url": LANDING, "state": "error", "reason": {"a": 1}})
    assert view["reason"] is None and view["state"] == "error"


def test_status_route_survives_a_pool_that_cannot_start(monkeypatch, checks, caplog):
    def refuse(*args, **kwargs):
        raise RuntimeError("cannot schedule new futures after shutdown")

    monkeypatch.setattr(web_app._LQA_LANDING_POOL, "submit", refuse)
    record = finished()
    assert api().get(f"/api/limited-qa/requests/{record['request_id']}").status_code == 200
    assert "could not be started" in caplog.text
    response = api().post(f"/api/limited-qa/requests/{record['request_id']}/landing-check")
    assert response.status_code == 503


def test_a_stuck_check_is_shown_as_timed_out_not_checking(checks, _landing):
    checks.gate = threading.Event()
    record = finished()
    rid = record["request_id"]
    api().get(f"/api/limited-qa/requests/{rid}")
    assert checks.started.wait(5)
    _landing["now"] = T0 + timedelta(seconds=web_app._LQA_LANDING_STALE_S - 1)
    assert api().get(f"/api/limited-qa/requests/{rid}").json()["landing_check"]["state"] == "checking"
    _landing["now"] = T0 + timedelta(seconds=web_app._LQA_LANDING_STALE_S + 1)
    view = api().get(f"/api/limited-qa/requests/{rid}").json()["landing_check"]
    assert (view["state"], view["auto"], view["results"][0]["reason"]) == ("error", False, "timeout")
    assert len(checks.calls) == 1  # no second check while the thread still runs
    checks.gate.set()
    wait_idle(rid)


def test_a_result_that_could_not_be_saved_is_shown_from_memory(monkeypatch, checks, _landing):
    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(limited_qa, "save_landing_check", broken)
    record = finished()
    api().get(f"/api/limited-qa/requests/{record['request_id']}")
    wait_idle(record["request_id"])
    view = api().get(f"/api/limited-qa/requests/{record['request_id']}").json()["landing_check"]
    assert view["state"] == "not_ready" and view["results"][0]["http_status"] == 404


def test_switch_off_strips_a_stored_check(monkeypatch, checks):
    record = finished(landing_check={"state": "not_ready", "checked_at": T0.isoformat(), "results": []})
    monkeypatch.setenv("ACL_LQA_LANDING_CHECK", "0")
    body = api().get(f"/api/limited-qa/requests/{record['request_id']}").json()
    assert "landing_check" not in body


def test_thread_failure_outside_the_check_is_logged(monkeypatch, checks, caplog):
    def boom(*args, **kwargs):
        raise RuntimeError("bug after the check")

    monkeypatch.setattr(web_app, "_lqa_now", boom)
    future = web_app._LQA_LANDING_POOL.submit(web_app._lqa_landing_run, "550e8400-e29b-41d4-a716-446655440000",
                                              [LANDING], DOMAIN)
    web_app._lqa_landing_inflight["550e8400-e29b-41d4-a716-446655440000"] = future
    future.add_done_callback(lambda f: web_app._lqa_landing_done("550e8400-e29b-41d4-a716-446655440000", f))
    with pytest.raises(RuntimeError):
        future.result(timeout=10)
    for _ in range(100):
        if "thread failed" in caplog.text:
            break
        time.sleep(0.01)
    assert "thread failed" in caplog.text


# ── review R1211I: F1 (a request of the other environment) and S2 (a stored ok) ─────────────────


@pytest.mark.parametrize("changes", [
    {},  # ready a minute ago: inside the 30 min window
    {"ready_seen_at": None, "completed_at": (T0 - timedelta(days=3)).isoformat()},  # pre-upgrade row, 7 day window
    {"landing_check": {"state": "not_ready", "checked_at": T0.isoformat(), "results": []}},  # checked in DEV
], ids=["in-window", "pre-upgrade", "stored-check"])
def test_other_environment_request_has_no_landing_check(checks, _landing, changes):
    """F1: the status route never checks a request of the other environment, so neither route may show it
    as "checking"/auto (both pages would poll it every 30 s for up to 7 days) or offer "Check again"."""
    record = finished(environment="prod", **changes)  # the app runs DEV (enable); the row was sent to PROD
    rid = record["request_id"]
    for minutes in (0, 10, 25):
        _landing["now"] = T0 + timedelta(minutes=minutes)
        body = api().get(f"/api/limited-qa/requests/{rid}").json()
        assert body["request_id"] == rid and "landing_check" not in body, body.get("landing_check")
        listed = [r for r in api().get("/api/limited-qa/requests").json()["requests"] if r["request_id"] == rid]
        assert len(listed) == 1 and "landing_check" not in listed[0]
    assert checks.calls == [] and web_app._lqa_landing_inflight == {}


def test_same_environment_request_keeps_its_landing_check(checks, _landing):
    """F1 control: the row of this environment is still checked and shown."""
    record = finished(environment="dev")
    body = api().get(f"/api/limited-qa/requests/{record['request_id']}").json()
    assert body["landing_check"]["auto"] is True and body["landing_check"]["state"] == "checking"
    wait_idle(record["request_id"])
    assert len(checks.calls) == 1


def test_unreadable_configuration_shows_no_landing_check(monkeypatch, checks):
    """F1: with the configuration unreadable nothing is checked, so nothing says "checking"."""
    from tests.test_limited_qa import clear

    record = finished(landing_check={"state": "not_ready", "checked_at": T0.isoformat(), "results": []})
    clear(monkeypatch)
    assert limited_qa.availability()["enabled"] is False
    view = web_app._limited_qa_public(record)
    assert "landing_check" not in view and view["request_id"] == record["request_id"]
    assert checks.calls == []


def test_manual_check_of_an_ok_request_answers_the_current_view(checks, _landing):
    """S2: a stale page that still shows "not ready" asks again after the check found ok: 200 with the ok
    view, not a 429 "checked less than 30 s ago" (true or not)."""
    record = finished(landing_check={"state": "ok", "checked_at": (T0 - timedelta(minutes=20)).isoformat(),
                                     "results": []})
    _landing["now"] = T0 + timedelta(minutes=40)
    response = api().post(f"/api/limited-qa/requests/{record['request_id']}/landing-check")
    body = response.json()
    assert response.status_code == 200, body
    assert body["landing_check"]["state"] == "ok" and "error" not in body and "throttled" not in body
    assert checks.calls == []

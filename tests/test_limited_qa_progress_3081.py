"""ACL-3081: progress of a running Limited_QA request — estimate, n8n ``stage``, throttled status reads.

No network: the n8n client is a stub, history lives in the per-test ``ACL_CONFIG_DIR``.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

# ACL-3164: Keitaro and DEV Campaign Manager names come from the generic BI map of tests/conftest.py.
pytestmark = pytest.mark.usefixtures("generic_cm_map")
from fastapi.testclient import TestClient

from config.paths import get_local_config_dir, machine_file_lock
from src.keitaro import client as keitaro
from src.web import app as web_app
from src.web import limited_qa

DEV_URL = "https://n8n.maragents.cloud/webhook/acm-dev-0123456789abcdef"
NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _dev(monkeypatch):
    for name in ("ACL_LIMITED_QA_ENV", "ACL_LIMITED_QA_INTAKE_URL", "ACL_LIMITED_QA_TOKEN",
                 "ACM_LIMITED_QA_URL", "ACM_DEV_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ACL_LIMITED_QA_ENV", "dev")
    monkeypatch.setenv("ACL_LIMITED_QA_INTAKE_URL", DEV_URL)
    monkeypatch.setenv("ACL_LIMITED_QA_TOKEN", "t" * 48)
    web_app._lqa_status_cache.clear()
    web_app._lqa_status_inflight.clear()
    yield
    web_app._lqa_status_cache.clear()
    web_app._lqa_status_inflight.clear()


def _done(seconds, *, ago_days=1, status="succeeded", sources=1, **extra):
    end = NOW - timedelta(days=ago_days)
    row = {"request_id": str(uuid.uuid4()), "status": status,
           "source_urls": [f"https://s.example/{i}" for i in range(sources)],
           "created_at": (end - timedelta(seconds=seconds)).isoformat(),
           "completed_at": end.isoformat()}
    row.update(extra)
    return row


# ── estimate ────────────────────────────────────────────────────────────────

def test_estimate_needs_three_finished_runs():
    assert limited_qa.duration_estimate([_done(94), _done(119)], now=NOW) is None
    estimate = limited_qa.duration_estimate([_done(94), _done(119), _done(147)], now=NOW)
    assert estimate and estimate["samples"] == 3


def test_estimate_ignores_failed_unknown_paused_outliers_and_old_runs():
    good = [_done(94), _done(119), _done(147, status="mixed")]
    noise = [_done(100, status="failed"), _done(100, status="unknown"), _done(100, status="paused"),
             _done(10), _done(20 * 60), _done(100, ago_days=40),
             _done(100, created_at="not a date"), _done(100, completed_at=None), "junk", 5]
    estimate = limited_qa.duration_estimate(good + noise, now=NOW)
    assert estimate["samples"] == 3
    assert (estimate["low_s"], estimate["high_s"]) == (90, 150)


def test_estimate_prefers_same_source_count_when_enough():
    rows = [_done(90 + i, sources=1) for i in range(3)] + [_done(300 + i, sources=3) for i in range(3)]
    same = limited_qa.duration_estimate(rows, source_count=3, now=NOW)
    assert same["samples"] == 3 and same["low_s"] >= 270
    mixed = limited_qa.duration_estimate(rows, source_count=2, now=NOW)
    assert mixed["samples"] == 6 and mixed["low_s"] == 90


def test_estimate_rounds_range_to_half_minute():
    estimate = limited_qa.duration_estimate([_done(94), _done(119), _done(147)], now=NOW)
    assert estimate == {"samples": 3, "low_s": 90, "high_s": 150, "median_s": 119}


def test_estimate_low_bound_is_at_least_half_a_minute():
    estimate = limited_qa.duration_estimate([_done(21), _done(22), _done(25)], now=NOW)
    assert estimate["low_s"] == 30 and estimate["high_s"] == 30


def test_estimate_takes_newest_ten():
    newest = [_done(100, ago_days=1 + i / 100) for i in range(10)]
    oldest = [_done(800, ago_days=20), _done(810, ago_days=21)]
    estimate = limited_qa.duration_estimate(oldest + newest, now=NOW)
    assert estimate["samples"] == 10 and estimate["high_s"] == 120


def test_estimate_survives_a_broken_source_list():
    rows = [_done(94), _done(119), _done(147), _done(100, source_urls=5), _done(100, source_urls=None)]
    assert limited_qa.duration_estimate(rows, now=NOW)["samples"] == 5
    assert limited_qa.duration_estimate(rows, source_count=1, now=NOW)["samples"] == 3
    record = {"request_id": str(uuid.uuid4()), "status": "running", "source_urls": "not a list"}
    assert "estimate" in limited_qa.with_estimate(record, rows)


@pytest.mark.parametrize("payload", ["garbage{", "[]", json.dumps({"requests": 5}),
                                     json.dumps({"requests": {"a": 1}}), json.dumps({"requests": [5, "x", None]})])
def test_corrupt_history_lists_nothing_and_gives_no_estimate(payload):
    Path(get_local_config_dir(), "limited_qa_requests_dev.json").write_text(payload, encoding="utf-8")
    reply = TestClient(web_app.app, base_url="http://127.0.0.1:9090").get("/api/limited-qa/requests")
    assert reply.status_code == 200
    assert reply.json() == {"requests": []}


def test_rows_with_broken_fields_still_list(monkeypatch):
    good = [_done(94, ago_days=0), _done(119, ago_days=0), _done(147, ago_days=0)]
    broken = {"request_id": str(uuid.uuid4()), "status": "running", "source_urls": 7,
              "created_at": "2026-12-06T11:59:00+00:00", "completed_at": {"x": 1}}
    Path(get_local_config_dir(), "limited_qa_requests_dev.json").write_text(
        json.dumps({"version": 1, "requests": good + [broken]}), encoding="utf-8")
    reply = TestClient(web_app.app, base_url="http://127.0.0.1:9090").get("/api/limited-qa/requests")
    assert reply.status_code == 200
    rows = {row["request_id"]: row for row in reply.json()["requests"]}
    assert rows[broken["request_id"]]["estimate"]["samples"] == 3


def test_active_rows_carry_estimate_finished_and_unknown_do_not():
    now = datetime.now(timezone.utc)
    history = [_done(94, ago_days=0), _done(119, ago_days=0), _done(147, ago_days=0)]
    running = {"request_id": str(uuid.uuid4()), "status": "running", "source_urls": ["https://s.example/0"],
               "created_at": (now - timedelta(seconds=30)).isoformat(), "jira_issue_key": "MAR-1"}
    unknown = {"request_id": str(uuid.uuid4()), "status": "unknown", "source_urls": ["https://s.example/0"],
               "created_at": (now - timedelta(seconds=20)).isoformat()}
    stale = {"request_id": str(uuid.uuid4()), "status": "accepted", "source_urls": ["https://s.example/0"],
             "created_at": (now - timedelta(minutes=5)).isoformat()}
    for row in history + [running, unknown, stale]:
        limited_qa.save_request(row)
    rows = {row["request_id"]: row for row in
            TestClient(web_app.app, base_url="http://127.0.0.1:9090").get("/api/limited-qa/requests").json()["requests"]}
    assert rows[running["request_id"]]["estimate"] == {"samples": 3, "low_s": 90, "high_s": 150, "median_s": 119}
    assert "estimate" not in rows[history[0]["request_id"]]
    assert "estimate" not in rows[unknown["request_id"]]
    assert rows[stale["request_id"]]["status"] == "unknown" and "estimate" not in rows[stale["request_id"]]


def test_active_row_without_enough_history_has_a_null_estimate():
    row = {"request_id": str(uuid.uuid4()), "status": "running", "source_urls": ["https://s.example/0"]}
    assert limited_qa.with_estimate(row, [row]) == {**row, "estimate": None}


# ── stage ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("value, expected", [
    ("Copying_Landing ", "copying_landing"),
    ("publishing", "publishing"),
    ({"x": 1}, None),
    ("a" * 41, None),
    ("copy-landing!", None),
    ("<b>x</b>", None),
    ("", None),
    (7, None),
])
def test_merge_status_keeps_a_valid_stage_and_drops_junk(value, expected):
    merged = limited_qa.merge_status({"status": "running"}, {"status": "running", "stage": value,
                                                             "stage_updated_at": "2026-12-06T12:00:04Z"})
    assert merged["stage"] == expected
    assert merged["stage_updated_at"] == "2026-12-06T12:00:04Z"


def test_merge_status_without_stage_has_none():
    merged = limited_qa.merge_status({"status": "running"}, {"status": "running"})
    assert merged["stage"] is None and merged.get("stage_updated_at") is None
    bad = limited_qa.merge_status({"status": "running"}, {"status": "running", "stage_updated_at": "x" * 41})
    assert bad["stage_updated_at"] is None


# ── throttled n8n status reads ──────────────────────────────────────────────

class CountingClient:
    def __init__(self, *, fail=False, gate=None):
        self.calls = []
        self.fail = fail
        self.gate = gate

    def status(self, request_id):
        self.calls.append(request_id)
        if self.gate is not None:
            self.gate.wait(10)
        if self.fail:
            raise limited_qa.LimitedQaUpstreamError("Could not read the DEV automation status.", ambiguous=True)
        return {"request_id": request_id, "status": "running", "jira_issue_key": "MAR-7", "stage": "publishing"}

    def submit(self, payload):
        self.calls.append(("submit", payload["request_id"]))
        return {"request_id": payload["request_id"], "status": "running", "jira_issue_key": "MAR-8",
                "dispatch_state": "dispatched"}


def _running(**extra):
    row = {"request_id": str(uuid.uuid4()), "status": "running", "source_urls": ["https://s.example/0"],
           "target_domain": "domain.com", "country": "Mexico", "requester_id": "alex.alpha",
           "created_at": datetime.now(timezone.utc).isoformat(), "jira_issue_key": "MAR-7"}
    row.update(extra)
    return limited_qa.save_request(row)


def _asgi(coro_fn):
    async def run():
        transport = httpx.ASGITransport(app=web_app.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:9090") as client:
            return await coro_fn(client)
    return asyncio.run(run())


def test_status_reads_n8n_once_for_concurrent_and_repeated_polls_acl3081(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(web_app, "_lqa_clock", lambda: clock[0])
    gate = threading.Event()
    stub = CountingClient(gate=gate)
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: stub)
    rid = _running()["request_id"]

    async def five(client):
        tasks = [asyncio.ensure_future(client.get(f"/api/limited-qa/requests/{rid}")) for _ in range(5)]
        await asyncio.sleep(0.3)
        gate.set()
        return await asyncio.gather(*tasks)

    replies = _asgi(five)
    assert [r.status_code for r in replies] == [200] * 5
    assert {r.json()["stage"] for r in replies} == {"publishing"}
    assert len(stub.calls) == 1
    client = TestClient(web_app.app, base_url="http://127.0.0.1:9090")
    clock[0] += 5
    assert client.get(f"/api/limited-qa/requests/{rid.upper()}").status_code == 200
    assert len(stub.calls) == 1
    clock[0] += 6
    assert client.get(f"/api/limited-qa/requests/{rid}").status_code == 200
    assert len(stub.calls) == 2


def test_cancelled_poll_does_not_cancel_the_shared_read_acl3081(monkeypatch):
    gate = threading.Event()
    stub = CountingClient(gate=gate)
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: stub)
    rid = _running()["request_id"]

    async def run():
        first = asyncio.ensure_future(web_app._lqa_status_upstream(rid))
        second = asyncio.ensure_future(web_app._lqa_status_upstream(rid))
        await asyncio.sleep(0.1)
        first.cancel()
        gate.set()
        return await second

    assert asyncio.run(run())["status"] == "running"
    assert len(stub.calls) == 1
    assert not web_app._lqa_status_inflight


def test_status_error_is_throttled_and_reported(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(web_app, "_lqa_clock", lambda: clock[0])
    stub = CountingClient(fail=True)
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: stub)
    rid = _running()["request_id"]
    client = TestClient(web_app.app, base_url="http://127.0.0.1:9090")
    first = client.get(f"/api/limited-qa/requests/{rid}")
    clock[0] += 5
    second = client.get(f"/api/limited-qa/requests/{rid}")
    assert (first.status_code, second.status_code) == (502, 502)
    assert second.json()["error"] == "Could not read the DEV automation status."
    assert len(stub.calls) == 1
    assert limited_qa.get_request(rid)["status"] == "running"  # an error is never saved as progress
    clock[0] += 6
    assert client.get(f"/api/limited-qa/requests/{rid}").status_code == 502
    assert len(stub.calls) == 2


def test_unexpected_status_error_is_not_cached(monkeypatch):
    class Broken(CountingClient):
        def status(self, request_id):
            self.calls.append(request_id)
            raise RuntimeError("bug")

    stub = Broken()
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: stub)
    rid = _running()["request_id"]
    client = TestClient(web_app.app, base_url="http://127.0.0.1:9090", raise_server_exceptions=False)
    assert client.get(f"/api/limited-qa/requests/{rid}").status_code == 500
    assert client.get(f"/api/limited-qa/requests/{rid}").status_code == 500
    assert len(stub.calls) == 2
    assert rid not in web_app._lqa_status_cache


def test_resend_clears_the_status_cache_acl3081(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(web_app, "_lqa_clock", lambda: clock[0])
    stub = CountingClient(fail=True)
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: stub)
    row = _running(status="unknown", jira_issue_key=None)
    rid = row["request_id"]
    limited_qa.save_request({**row, "payload": limited_qa.normalize_submission(
        {"source_urls": row["source_urls"], "target_domain": "domain.com", "country": "Mexico",
         "facebook_account": None, "requester_id": "Alex Alpha"}, request_id=rid)})
    client = TestClient(web_app.app, base_url="http://127.0.0.1:9090")
    assert client.get(f"/api/limited-qa/requests/{rid}").status_code == 502
    assert rid in web_app._lqa_status_cache
    retried = client.post(f"/api/limited-qa/requests/{rid}/retry")
    assert retried.status_code == 202 and retried.json()["status"] == "running"
    assert rid not in web_app._lqa_status_cache
    stub.fail = False
    reply = client.get(f"/api/limited-qa/requests/{rid}")  # no cached error over the fresh "running"
    assert reply.status_code == 200 and reply.json()["status"] == "running"


def test_submit_clears_the_status_cache_and_answers_with_an_estimate(monkeypatch):
    stub = CountingClient()
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: stub)
    monkeypatch.setattr(web_app, "_limited_qa_known_cms", lambda: ["Alex Alpha"])
    for row in (_done(94, ago_days=0), _done(119, ago_days=0), _done(147, ago_days=0)):
        limited_qa.save_request(row)
    pops = []
    real_pop = web_app._lqa_forget_status
    monkeypatch.setattr(web_app, "_lqa_forget_status", lambda rid: pops.append(rid) or real_pop(rid))
    reply = TestClient(web_app.app, base_url="http://127.0.0.1:9090").post("/api/limited-qa/requests", json={
        "source_urls": ["https://s.example/0"], "target_domain": "domain.com", "country": "Mexico",
        "facebook_account": None, "requester_id": "Alex Alpha"})
    assert reply.status_code == 202
    body = reply.json()
    assert body["status"] == "running" and body["estimate"]["low_s"] == 90
    assert pops == [body["request_id"]]


def test_status_answer_carries_the_estimate(monkeypatch):
    stub = CountingClient()
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: stub)
    for row in (_done(94, ago_days=0), _done(119, ago_days=0), _done(147, ago_days=0)):
        limited_qa.save_request(row)
    rid = _running()["request_id"]
    body = TestClient(web_app.app, base_url="http://127.0.0.1:9090").get(f"/api/limited-qa/requests/{rid}").json()
    assert body["estimate"]["high_s"] == 150 and body["stage"] == "publishing"
    assert limited_qa.get_request(rid)["stage"] == "publishing"
    assert "estimate" not in limited_qa.get_request(rid)  # computed per answer, never stored


def test_hung_n8n_status_does_not_block_keitaro_domains_or_default_pool(monkeypatch):
    gate = threading.Event()
    stub = CountingClient(gate=gate)
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: stub)
    monkeypatch.setattr(keitaro, "list_tracking_domains", lambda requester: [{"id": 1, "name": "t.example"}])
    rids = [_running()["request_id"] for _ in range(3)]

    async def run():
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=2))
        transport = httpx.ASGITransport(app=web_app.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:9090") as client:
            hung = [asyncio.ensure_future(client.get(f"/api/limited-qa/requests/{rid}")) for rid in rids]
            await asyncio.sleep(0.3)
            try:
                started = time.monotonic()
                domains = await asyncio.wait_for(client.get("/api/keitaro/domains?requester_id=Alex%20Alpha"), 2)
                one = await asyncio.wait_for(asyncio.to_thread(lambda: 1), 2)
                elapsed = time.monotonic() - started
            finally:
                gate.set()
            statuses = await asyncio.gather(*hung)
        return domains, one, elapsed, statuses

    domains, one, elapsed, statuses = asyncio.run(run())
    assert domains.status_code == 200 and one == 1 and elapsed < 2
    assert [s.status_code for s in statuses] == [200, 200, 200]


def test_n8n_reads_use_their_own_two_threads(monkeypatch):
    seen = set()

    class Recording(CountingClient):
        def status(self, request_id):
            seen.add(threading.current_thread().name)
            return super().status(request_id)

    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: Recording())
    rid = _running()["request_id"]
    assert TestClient(web_app.app, base_url="http://127.0.0.1:9090").get(
        f"/api/limited-qa/requests/{rid}").status_code == 200
    assert seen and all(name.startswith("acl-lqa-n8n") for name in seen)
    assert web_app._LQA_UPSTREAM_POOL._max_workers == 2


def test_lqa_routes_do_not_hold_the_event_loop_on_the_history_lock(monkeypatch):
    stub = CountingClient()
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: stub)
    rid = _running()["request_id"]
    held, release = threading.Event(), threading.Event()

    def hold():
        with machine_file_lock(Path(get_local_config_dir()) / "limited_qa_requests_dev.lock"):
            held.set()
            release.wait(5)

    holder = threading.Thread(target=hold)
    holder.start()
    held.wait(5)

    async def probe(client):
        gaps, stop = [], asyncio.Event()

        async def tick():
            last = time.monotonic()
            while not stop.is_set():
                await asyncio.sleep(0.05)
                now = time.monotonic()
                gaps.append(now - last)
                last = now

        ticker = asyncio.ensure_future(tick())
        listing = asyncio.ensure_future(client.get("/api/limited-qa/requests"))
        status = asyncio.ensure_future(client.get(f"/api/limited-qa/requests/{rid}"))
        await asyncio.sleep(1.0)
        release.set()
        replies = await asyncio.gather(listing, status)
        stop.set()
        await ticker
        return max(gaps), replies

    worst, replies = _asgi(probe)
    holder.join(5)
    assert [r.status_code for r in replies] == [200, 200]
    assert worst < 0.3


def test_status_cache_is_pruned(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(web_app, "_lqa_clock", lambda: clock[0])
    stub = CountingClient()
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: stub)

    async def run():
        for _ in range(200):
            await web_app._lqa_status_upstream(str(uuid.uuid4()))
        clock[0] += 61
        await web_app._lqa_status_upstream(str(uuid.uuid4()))

    asyncio.run(run())
    assert len(web_app._lqa_status_cache) == 1


# ── review follow-ups (silent failures, coverage) ───────────────────────────

def test_out_of_range_timestamps_are_skipped_not_raised():
    odd = _done(100, created_at="0001-01-01T00:00:00+05:00", completed_at="0001-01-01T00:01:00+05:00")
    rows = [_done(94), _done(119), _done(147), odd]
    assert limited_qa.duration_estimate(rows, now=NOW)["samples"] == 3


def test_a_failing_estimate_never_fails_the_list(monkeypatch):
    _running()

    def boom(record, rows):
        raise RuntimeError("estimate bug")

    monkeypatch.setattr(limited_qa, "with_estimate", boom)
    reply = TestClient(web_app.app, base_url="http://127.0.0.1:9090").get("/api/limited-qa/requests")
    assert reply.status_code == 200 and reply.json()["requests"][0]["estimate"] is None


@pytest.mark.parametrize("payload", ["garbage{", json.dumps({"requests": 5})])
def test_submit_is_reported_as_sent_with_a_broken_history(monkeypatch, payload):
    stub = CountingClient()
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: stub)
    monkeypatch.setattr(web_app, "_limited_qa_known_cms", lambda: ["Alex Alpha"])
    history = Path(get_local_config_dir(), "limited_qa_requests_dev.json")
    history.write_text(payload, encoding="utf-8")
    client = TestClient(web_app.app, base_url="http://127.0.0.1:9090")
    reply = client.post("/api/limited-qa/requests", json={
        "source_urls": ["https://s.example/0"], "target_domain": "domain.com", "country": "Mexico",
        "facebook_account": None, "requester_id": "Alex Alpha"})
    assert reply.status_code == 202 and reply.json()["estimate"] is None
    history.write_text(payload, encoding="utf-8")
    assert client.get(f"/api/limited-qa/requests/{uuid.uuid4()}").status_code == 404


def test_submit_is_reported_as_sent_when_the_estimate_read_fails(monkeypatch):
    stub = CountingClient()
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: stub)
    monkeypatch.setattr(web_app, "_limited_qa_known_cms", lambda: ["Alex Alpha"])
    real = limited_qa.list_requests

    def flaky():
        if any(isinstance(c, tuple) for c in stub.calls):  # after the send
            raise TimeoutError("history locked")
        return real()

    monkeypatch.setattr(limited_qa, "list_requests", flaky)
    reply = TestClient(web_app.app, base_url="http://127.0.0.1:9090").post("/api/limited-qa/requests", json={
        "source_urls": ["https://s.example/0"], "target_domain": "domain.com", "country": "Mexico",
        "facebook_account": None, "requester_id": "Alex Alpha"})
    assert reply.status_code == 202
    assert reply.json()["status"] == "running" and reply.json()["estimate"] is None


def test_concurrent_polls_share_one_n8n_error(monkeypatch):
    gate = threading.Event()
    stub = CountingClient(fail=True, gate=gate)
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: stub)
    rid = _running()["request_id"]

    async def five(client):
        tasks = [asyncio.ensure_future(client.get(f"/api/limited-qa/requests/{rid}")) for _ in range(5)]
        await asyncio.sleep(0.3)
        gate.set()
        return await asyncio.gather(*tasks)

    replies = _asgi(five)
    assert [r.status_code for r in replies] == [502] * 5
    assert {r.json()["error"] for r in replies} == {"Could not read the DEV automation status."}
    assert len(stub.calls) == 1 and not web_app._lqa_status_inflight


def test_a_read_started_before_a_resend_does_not_refill_the_cache(monkeypatch):
    gate = threading.Event()

    class FirstFails(CountingClient):
        def status(self, request_id):
            self.calls.append(request_id)
            if len(self.calls) == 1:
                gate.wait(5)
                raise limited_qa.LimitedQaUpstreamError("old error")
            return {"request_id": request_id, "status": "running"}

    stub = FirstFails()
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: stub)
    rid = _running()["request_id"]

    async def run():
        old = asyncio.ensure_future(web_app._lqa_status_upstream(rid))
        await asyncio.sleep(0.1)
        web_app._lqa_forget_status(rid)       # what submit / resend do
        fresh = await web_app._lqa_status_upstream(rid)  # a new n8n call, not the old one
        gate.set()
        with pytest.raises(limited_qa.LimitedQaUpstreamError):
            await old
        return fresh

    assert asyncio.run(run())["status"] == "running"
    assert len(stub.calls) == 2
    assert web_app._lqa_status_cache[rid][1]["status"] == "running"  # the old error was not remembered


def test_a_bug_in_a_shared_read_is_logged_even_when_every_poll_left(monkeypatch, caplog):
    gate = threading.Event()

    class Buggy(CountingClient):
        def status(self, request_id):
            gate.wait(5)
            raise AttributeError("client bug")

    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: Buggy())
    rid = _running()["request_id"]

    async def run():
        poll = asyncio.ensure_future(web_app._lqa_status_upstream(rid))
        await asyncio.sleep(0.1)
        poll.cancel()
        gate.set()
        for _ in range(50):
            await asyncio.sleep(0.02)
            if not web_app._lqa_status_inflight:
                break
        await asyncio.sleep(0.05)

    with caplog.at_level("ERROR"):
        asyncio.run(run())
    assert any("failed unexpectedly" in r.getMessage() for r in caplog.records)


def test_non_object_n8n_answer_is_throttled_too(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(web_app, "_lqa_clock", lambda: clock[0])

    class Odd(CountingClient):
        def status(self, request_id):
            self.calls.append(request_id)
            return ["not", "an", "object"]

    stub = Odd()
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: stub)
    rid = _running()["request_id"]
    client = TestClient(web_app.app, base_url="http://127.0.0.1:9090")
    assert [client.get(f"/api/limited-qa/requests/{rid}").status_code for _ in range(3)] == [502] * 3
    assert len(stub.calls) == 1


def test_history_reads_do_not_use_the_shared_thread_pool_acl3081(monkeypatch):
    stub = CountingClient()
    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: stub)
    rid = _running()["request_id"]

    async def run():
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
        release = threading.Event()
        blocked = loop.run_in_executor(None, release.wait, 10)   # the shared pool is full
        try:
            transport = httpx.ASGITransport(app=web_app.app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:9090") as client:
                listing = await asyncio.wait_for(client.get("/api/limited-qa/requests"), 3)
                status = await asyncio.wait_for(client.get(f"/api/limited-qa/requests/{rid}"), 3)
        finally:
            release.set()
            await blocked
        return listing, status

    listing, status = asyncio.run(run())
    assert (listing.status_code, status.status_code) == (200, 200)


def test_status_save_waits_for_the_history_lock_off_the_event_loop_acl3081(monkeypatch):
    """Review gap S9: the status route saves the n8n answer in _LQA_POOL, not on the event loop."""
    lock_path = Path(get_local_config_dir()) / "limited_qa_requests_dev.lock"
    held, release = threading.Event(), threading.Event()

    def hold():
        with machine_file_lock(lock_path):
            held.set()
            release.wait(5)

    class LocksAfterReading(CountingClient):
        def status(self, request_id):
            # the history is locked by someone else between the n8n answer and the save
            threading.Thread(target=hold, daemon=True).start()
            held.wait(5)
            return super().status(request_id)

    monkeypatch.setattr(web_app, "_limited_qa_client", lambda: LocksAfterReading())
    rid = _running()["request_id"]

    async def probe(client):
        gaps, stop = [], asyncio.Event()

        async def tick():
            last = time.monotonic()
            while not stop.is_set():
                await asyncio.sleep(0.05)
                now = time.monotonic()
                gaps.append(now - last)
                last = now

        ticker = asyncio.ensure_future(tick())
        status = asyncio.ensure_future(client.get(f"/api/limited-qa/requests/{rid}"))
        while not held.is_set():
            await asyncio.sleep(0.02)
        await asyncio.sleep(1.0)              # the save is now waiting for the lock
        release.set()
        reply = await status
        stop.set()
        await ticker
        return max(gaps), reply

    worst, reply = _asgi(probe)
    assert reply.status_code == 200 and reply.json()["stage"] == "publishing"
    assert worst < 0.3

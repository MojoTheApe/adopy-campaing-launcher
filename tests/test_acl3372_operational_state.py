"""ACL-3372 worker emission through the actual local lifecycle boundaries, all synthetic."""
from __future__ import annotations

from datetime import datetime, timezone
from contextlib import nullcontext
from collections import OrderedDict

import pytest

from src.analysis_agent import campaign_inventory
from src.web import operational_auth, operational_state, publish_jobs, web_child, user_accounts, buyer_holds


EMAIL = "worker@example.test"
PROFILE = "11111111-1111-4111-8111-111111111111"
JOB = "33333333-3333-4333-8333-333333333333"
ACCOUNT = "Synthetic account"
NOW = datetime.now(timezone.utc).isoformat()


@pytest.fixture
def named(monkeypatch):
    grant = operational_auth.Grant(EMAIL, "buyer", ACCOUNT, EMAIL, "a" * 64, "100", PROFILE, "folder", "A")
    monkeypatch.setenv(web_child.USER_ENV, EMAIL)
    monkeypatch.setattr(user_accounts, "load_key", lambda: f"{EMAIL}.123.synthetic")
    sent = []
    monkeypatch.setattr(operational_state, "_SENT", OrderedDict())

    def submit(http, method, path, key, body=None):
        assert method == "POST" and path == "/v1/operational-state/events"
        assert key == f"{EMAIL}.123.synthetic"
        sent.append(body)
        return 200, {"ok": True}

    monkeypatch.setattr(operational_state.my_buyers, "_call", submit)
    monkeypatch.setattr(buyer_holds, "get", lambda profile: None)
    monkeypatch.setattr(campaign_inventory._as, "_profile_key", lambda account: PROFILE)
    return grant, sent


def graph_result():
    return {
        "backend": "api", "status": "PAUSED", "publishable": True, "success": True,
        "campaign_id": "501", "ts": NOW, "campaign_name": "private name", "token": "private token",
        "readback": {"ok": True, "mismatches": [], "checks": [{
            "object": "campaign", "field": "status", "expected": "PAUSED",
            "actual": "PAUSED", "ok": True
        }]},
    }


def test_actual_durable_job_emits_only_verified_campaign_and_lifecycle(named, monkeypatch):
    grant, sent = named
    monkeypatch.setitem(publish_jobs._job_grants, JOB, grant)
    monkeypatch.setattr(publish_jobs, "_write_draft_status", lambda *args, **kwargs: None)
    result = graph_result()
    unverified = {**result, "campaign_id": "502", "publishable": False}
    snapshot = {"job_id": JOB, "account_label": ACCOUNT, "fb_backend": "api", "status": "done",
                "status_revision": 3, "operational_source_at": NOW, "results": [result, unverified],
                "errors": [], "total": 2, "plan_revision": "synthetic"}
    assert publish_jobs._persist_job(snapshot) is None
    assert [item["kind"] for item in sent] == ["job", "campaign"]
    assert sent[0]["payload"] == {"phase": "failed"}
    assert sent[0]["revision"] == 3 and sent[0]["assignment_ref"] == "a" * 64
    assert sent[1]["payload"] == {"id": "501", "status": "PAUSED", "effective_status": "UNKNOWN", "desired_status": "PAUSED"}
    assert "private" not in str(sent)
    assert publish_jobs._persist_job(snapshot) is None
    assert len(sent) == 2  # No duplicate acknowledged events on repeated local persistence.
    operational_state.publish_job(grant, {**snapshot, "account_label": "Foreign account"})
    assert len(sent) == 2


def snapshot(state="ok"):
    return campaign_inventory.Snapshot(account=ACCOUNT, state=state, source="api", account_status=1,
        finished_at_utc=NOW, steps={"campaigns": "ok"}, campaigns=[{
            "id": "501", "name": "private name", "status": "ACTIVE", "effective_status": "ACTIVE",
            "tracking": "private tracking",
        }])


def test_actual_inline_read_emits_complete_or_partial_without_raw_provider_data(named, monkeypatch):
    grant, sent = named
    monkeypatch.setattr(campaign_inventory, "backend_ready", lambda: True)
    monkeypatch.setattr(campaign_inventory, "get_snapshot", lambda account: None)
    monkeypatch.setattr(campaign_inventory, "_machine_read", lambda *args, **kwargs: snapshot())
    with operational_auth.job_grant(grant):
        result = campaign_inventory.run_read(ACCOUNT, trigger="action")
    assert result.state == "ok"
    assert sent[0]["payload"] == {"outcome": "complete", "account_status": 1,
                                  "campaigns": [{"id": "501", "status": "ACTIVE", "effective_status": "ACTIVE"}]}
    assert sent[1]["payload"] == {"held_until": None}
    assert "private" not in str(sent)
    monkeypatch.setattr(campaign_inventory, "_machine_read", lambda *args, **kwargs: snapshot("partial"))
    with operational_auth.job_grant(grant):
        campaign_inventory.run_read(ACCOUNT, trigger="action")
    assert sent[2]["payload"] == {"outcome": "partial", "account_status": 1}


def test_explicit_inventory_worker_verifies_then_finishes_named_observation(named, monkeypatch):
    grant, sent = named
    monkeypatch.setattr(operational_auth, "account", lambda account: grant)
    monkeypatch.setattr(operational_auth, "run", lambda g, operation, *args, **kwargs: operation(*args))
    monkeypatch.setattr(campaign_inventory, "backend_ready", lambda: True)
    monkeypatch.setattr(campaign_inventory, "put_result", lambda row: None)
    monkeypatch.setattr(campaign_inventory.browser_operation, "reading", nullcontext)
    monkeypatch.setattr(campaign_inventory._as, "_lock_for", lambda account: nullcontext())

    class SynchronousThread:
        def __init__(self, target, args, **kwargs):
            self.target, self.args = target, args

        def start(self):
            self.target(*self.args)

    monkeypatch.setattr(campaign_inventory.threading, "Thread", SynchronousThread)
    result = campaign_inventory.start_read(ACCOUNT, "2026-12-01", reader=lambda *args: snapshot())
    assert result["started"]
    assert [item["kind"] for item in sent] == ["job", "observation", "hold", "job"]
    assert sent[0]["payload"] == {"phase": "verifying"} and sent[-1]["payload"] == {"phase": "done"}
    assert sent[0]["correlation_id"] == sent[-1]["correlation_id"]
    assert [sent[0]["revision"], sent[-1]["revision"]] == [1, 2]


def test_foreign_identity_desktop_and_unavailable_hub_do_not_break_local_worker(named, monkeypatch):
    grant, sent = named
    snap = {"job_id": JOB, "account_label": ACCOUNT, "fb_backend": "api", "status": "running", "status_revision": 1,
            "operational_source_at": NOW, "results": []}
    monkeypatch.setenv(web_child.USER_ENV, "foreign@example.test")
    operational_state.publish_job(grant, snap)
    monkeypatch.delenv(web_child.USER_ENV)
    operational_state.publish_job(grant, snap)
    assert sent == []
    monkeypatch.setenv(web_child.USER_ENV, EMAIL)
    monkeypatch.setattr(operational_state.my_buyers, "_call", lambda *args: (_ for _ in ()).throw(OSError("synthetic down")))
    operational_state.publish_job(grant, snap)


def test_same_completed_snapshot_replay_has_original_event_receipt_and_no_new_hold_probe(named, monkeypatch):
    grant, sent = named
    completed = snapshot()
    operational_state.stamp_actual_observation(completed, grant=grant)
    with operational_auth.job_grant(grant):
        operational_state.observed_inventory(completed)
    first, hold = sent
    original_time = completed.finished_at_utc
    # Simulate an independent client process receiving the same durable data.
    operational_state._SENT.clear()
    reconstructed = campaign_inventory.Snapshot(**completed.to_dict())
    with operational_auth.job_grant(grant):
        operational_state.observed_inventory(reconstructed)
    assert sent[-1] == first
    assert completed.finished_at_utc == original_time
    assert len(sent) == 3  # copied observation is idempotent at Hub; no new physical hold probe
    operational_state._SENT.clear()
    monkeypatch.setattr(buyer_holds, "get", lambda profile: (_ for _ in ()).throw(AssertionError("replayed hold probe")))
    with operational_auth.job_grant(grant):
        operational_state.observed_inventory(completed)
    assert sent[-2:] == [first, hold]


def test_distinct_actual_reads_with_same_second_keep_microsecond_source_time_and_hold_receipts(named, monkeypatch):
    from types import SimpleNamespace

    grant, sent = named
    from datetime import timedelta
    base = datetime.now(timezone.utc).replace(microsecond=0)
    first_at = (base + timedelta(microseconds=100)).isoformat(timespec="microseconds").replace("+00:00", "Z")
    second_at = (base + timedelta(microseconds=900)).isoformat(timespec="microseconds").replace("+00:00", "Z")
    times = iter([first_at, second_at])
    original = operational_state._source_time

    def source_time(value=None):
        return next(times) if value is None else original(value)

    monkeypatch.setattr(operational_state, "_source_time", source_time)
    first, second = snapshot(), snapshot()
    operational_state.stamp_actual_observation(first, grant=grant)
    expires = (base + timedelta(hours=1)).isoformat()
    monkeypatch.setattr(buyer_holds, "get", lambda profile: SimpleNamespace(damaged=False, expires_at=expires))
    operational_state.stamp_actual_observation(second, grant=grant)
    with operational_auth.job_grant(grant):
        operational_state.observed_inventory(second)
        operational_state.observed_inventory(first)
    first_event, first_hold = sent[2:]
    second_event, second_hold = sent[:2]
    assert first_event["source_at"] == first_at
    assert second_event["source_at"] == second_at
    assert first_event["correlation_id"] != second_event["correlation_id"]
    assert first_hold["payload"] == {"held_until": None}
    assert second_hold["payload"] == {"held_until": original(expires)}
    assert first_hold["correlation_id"] != second_hold["correlation_id"]

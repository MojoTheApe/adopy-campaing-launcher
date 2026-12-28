"""Verified Graph campaign results drive the Web progress and handoff counters."""
from __future__ import annotations

from copy import deepcopy

from src.fb_api.creator import Outcome
from src.web import publish_api, publish_jobs
from tests.test_acl1761_api_create import FakeMeta, _draft, _run


def _job(monkeypatch, names, results=()):
    job = {
        "job_id": "synthetic-job", "total": len(names), "campaign_names": names,
        "results": list(results), "errors": [], "done_count": len(results),
        "fb_backend": "api", "status": "done", "account_label": "Synthetic",
        "kept_kind": "review", "profile_problem": {"reason": "Synthetic review"},
    }
    monkeypatch.setattr(publish_jobs, "_jobs", {job["job_id"]: job})
    monkeypatch.setattr(publish_jobs, "_teach_of", lambda *_: {})
    return job


def _expected(total, *, created=0, reused=0, failed=0, partial=0):
    attempted = created + reused + failed + partial
    return dict(total=total, attempted=attempted, created=created, reused=reused,
                failed=failed, partial=partial, pending=total - attempted)


def test_real_paused_graph_result_updates_job_status_and_handoff_after_queue_receipt(monkeypatch, tmp_path):
    meta = FakeMeta()
    draft = _draft(tmp_path, ads=1)
    outcome, _ = _run(meta, draft)
    result = publish_api.result_dict(outcome)
    assert result["publishable"] and result["readback"]["ok"]
    assert result["created"]["campaign"] == 1 and result["status"] == "PAUSED"
    job = _job(monkeypatch, [draft.name])
    monkeypatch.setattr(publish_jobs, "_persist_job", lambda *args, **kw: None)
    monkeypatch.setattr(publish_jobs, "_log_event", lambda *args, **kw: None)
    assert publish_jobs.get_job(job["job_id"])["campaign_progress"] == _expected(1)
    publish_jobs._append_result(job["job_id"], result)
    publish_jobs._append_result(job["job_id"], deepcopy(result))  # duplicate receipt or polling replay
    for _ in range(2):
        snapshot = publish_jobs.get_job(job["job_id"])
        assert snapshot["campaign_progress"] == _expected(1, created=1)
        problem = publish_jobs._problem_of(job["job_id"])
        assert problem["created"] == problem["done"] == 1 and problem["pending"] == 0
    assert job["done_count"] == 2  # existing processed/event counter is not reinterpreted


def test_actual_graph_partial_retry_reuse_failed_and_pending_have_separate_counts(monkeypatch, tmp_path):
    meta = FakeMeta()
    first = _draft(tmp_path, ads=1)
    first.name = "Created separately"
    created, _ = _run(meta, first)
    second = _draft(tmp_path, ads=1)
    second.name = "Partial then resumed"
    meta.fail_next["ads"] = "unsent_stuck"
    partial, _ = _run(meta, second)
    assert partial.campaign_id and partial.error and not partial.readback.get("ok")
    failed = publish_api.result_dict(Outcome(campaign_name="Failed"), error="Synthetic refusal")
    pending = publish_api.result_dict(Outcome(campaign_name="Pending"), not_started=True,
                                      error="Not started")
    job = _job(monkeypatch, [first.name, second.name, "Failed", "Pending"],
               [publish_api.result_dict(created), publish_api.result_dict(partial), failed, pending])
    assert publish_jobs.get_job(job["job_id"])["campaign_progress"] == _expected(
        4, created=1, partial=1, failed=1)
    resumed, _ = _run(meta, second)
    assert resumed.campaign_id == partial.campaign_id and resumed.readback["ok"]
    assert "campaign" in resumed.reused and "campaign" not in resumed.created
    job["results"].append(publish_api.result_dict(resumed))
    job["results"].append(publish_api.result_dict(resumed))
    again, _ = _run(meta, first)
    assert again.campaign_id == created.campaign_id
    job["results"].append(publish_api.result_dict(again))
    assert publish_jobs.get_job(job["job_id"])["campaign_progress"] == _expected(
        4, created=1, reused=1, failed=1)
    problem = publish_jobs._problem_of(job["job_id"])
    assert tuple(problem[k] for k in ("created", "reused", "failed", "partial", "pending")) == (1, 1, 1, 0, 1)


def test_unverified_graph_receipt_and_duplicate_identity_do_not_count_as_new(monkeypatch, tmp_path):
    meta = FakeMeta()
    draft = _draft(tmp_path, ads=1)
    outcome, _ = _run(meta, draft)
    genuine = publish_api.result_dict(outcome)
    no_status_check = deepcopy(genuine)
    no_status_check["readback"]["checks"] = []
    job = _job(monkeypatch, [draft.name, "Other"], [no_status_check])
    assert publish_jobs.get_job(job["job_id"])["campaign_progress"] == _expected(2, partial=1)
    job["results"].append(genuine)
    job["results"].append(dict(genuine, campaign_name="Other"))
    assert publish_jobs.get_job(job["job_id"])["campaign_progress"] == _expected(2, created=1)


def test_actual_graph_readback_mismatch_is_partial_not_created(monkeypatch, tmp_path):
    meta = FakeMeta()
    meta.mutate_on_read[("adset", "targeting.age_max")] = 65
    draft = _draft(tmp_path, ads=1)
    outcome, _ = _run(meta, draft)
    result = publish_api.result_dict(outcome)
    assert result["campaign_id"] and result["created"]["campaign"] == 1
    assert result["readback"]["ok"] is False and not result["publishable"]
    job = _job(monkeypatch, [draft.name], [result])
    assert publish_jobs.get_job(job["job_id"])["campaign_progress"] == _expected(1, partial=1)

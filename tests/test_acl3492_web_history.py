"""ACL-3492: own finished runs only, across restarts. No publishing or Hub traffic."""
from dataclasses import replace
from pathlib import Path

from fastapi.testclient import TestClient
from playwright.sync_api import expect
import pytest

from src.web import app, web_child, builder_access, operational_auth as auth, publish_history as history, publish_jobs as jobs
from tests.test_acl3369_operational_auth import ACCOUNT, EMAIL, scoped  # noqa: F401
from tests.test_publish_history import _job
from tests.test_acl1819_preflight_browser import browser  # noqa: F401
from tests.profile_lease_fakes import fake_profile


@pytest.fixture
def grant(scoped, monkeypatch):
    monkeypatch.setattr(history, "_written", set())
    monkeypatch.setattr(jobs, "_jobs", {})
    monkeypatch.setattr(jobs, "_job_grants", {})
    monkeypatch.setattr(builder_access, "selected", lambda: {})
    return auth.account(ACCOUNT)


def get(path="/publish-history"):
    guarded = web_child.WebChildGuard(app.app, secret="synthetic", user=EMAIL)
    client = TestClient(guarded, base_url="http://127.0.0.1")
    return client.get(path, headers={web_child.GATEWAY_HEADER.decode(): "synthetic",
                                    web_child.USER_HEADER.decode(): EMAIL})


def record(jid, grant, **fields):
    assert history.record_job(_job(jid, account_label=ACCOUNT, **fields), grant=grant)


def test_finished_job_round_trip(grant, tmp_path):
    jobs._jobs["mine"] = _job("mine", account_label=ACCOUNT, errors=["Problem access_token=secret_value"],
                              error_details=[{"code": 42}])
    jobs._job_grants["mine"] = grant
    jobs._record_history("mine")
    assert get("/publish-jobs/mine").json()["job_id"] == "mine"
    jobs._jobs.clear()
    jobs._job_grants.clear()
    raw = (tmp_path / "publish_history.jsonl").read_text("utf8")
    assert EMAIL not in raw and grant.assignment not in raw and "secret_value" not in raw
    assert [r["job_id"] for r in get().json()["runs"]] == ["mine"]
    detail = get("/publish-jobs/mine").json()
    assert detail["from_history"] and "web_binding" not in detail and "secret_value" not in str(detail)
    assert detail["error_details"][0]["code"] == 42
    assert get("/publish-jobs/mine/progress").status_code == 404
    assert get("/publish-jobs/slots").json()["accounts"] == []


def test_no_fallback_for_missing_live_owner_or_modified_history(grant, tmp_path):
    record("mine", grant)
    jobs._jobs["mine"] = _job("mine", account_label=ACCOUNT)
    assert get("/publish-jobs/mine").status_code == 404
    jobs._jobs.clear()
    path = tmp_path / "publish_history.jsonl"
    path.write_text(path.read_text("utf8").replace("MX Test 1", "changed"), encoding="utf8")
    assert not get().json()["runs"]
    assert get("/publish-jobs/mine").status_code == 404


def test_mixed_filtered_before_limit(grant):
    assert get().json() == {"runs": []}
    record("older", grant)
    record("mine", grant, status="cancelled")
    record("legacy", None)
    record("foreign", replace(grant, actor="other@example.test"))
    record("stale", replace(grant, assignment="2" * 64))
    record("wrong", replace(grant, account="wrong"))
    record("pending", grant, status="running")
    assert [r["job_id"] for r in get("/publish-history?limit=1").json()["runs"]] == ["mine"]
    for jid in ("legacy", "foreign", "stale", "wrong", "pending"):
        assert get("/publish-jobs/" + jid).status_code == 404
    assert history.find_job("legacy")["from_history"]


@pytest.mark.parametrize("change", ["role", "revoked", "duplicate", "profile", "unavailable", "identity"])
def test_recheck_each_read(grant, scoped, change):
    record("mine", grant)
    assert get().json()["runs"]
    if change == "role":
        scoped["actor"]["role"] = "admin"
    elif change == "revoked":
        scoped["accounts"].clear()
    elif change == "duplicate":
        # The same account at two people is one account; rows that disagree about the profile are refused.
        scoped["accounts"].append(scoped["accounts"][0] | {"profile_id": fake_profile("other")})
    elif change == "profile":
        scoped["accounts"][0]["folder_id"] = "changed"
    elif change == "identity":
        scoped["actor"]["email"] = "other@example.test"
    else:
        scoped["status"] = 503
    deny = {"unavailable": 503, "identity": 403}.get(change)
    response = get()
    assert response.status_code == (deny or 200)
    assert not response.json().get("runs")
    assert get("/publish-jobs/mine").status_code == (deny or 404)


def test_selected_builder_grant(grant, monkeypatch):
    selected = {}
    monkeypatch.setattr(builder_access, "selected", lambda: selected)
    delegated = replace(grant, builder_only=True, owner="assigned@example.test")
    record("mine", delegated)
    assert not get().json()["runs"]
    selected[auth.account_key(ACCOUNT)] = (delegated, {}, "MX")
    assert get("/publish-jobs/mine").json()["from_history"]
    selected.clear()
    assert get("/publish-jobs/mine").status_code == 404


def test_recent_runs_popup_offline(grant, browser):
    record("mine", grant, errors=["Synthetic failure"], error_details=[{"code": 42}])
    record("foreign", replace(grant, actor="other@example.test"))
    responses = {"/publish-history?limit=50": get().json(), "/publish-jobs/mine": get("/publish-jobs/mine").json()}
    page = browser.new_page()
    origin = "http://127.0.0.1"

    def route(request):
        path = request.request.url.removeprefix(origin)
        if path == "/":
            request.fulfill(content_type="text/html", body="<body></body>")
        elif path in responses:
            request.fulfill(json=responses[path])
        else:
            request.fulfill(status=503, json={})

    try:
        page.route("**/*", route)
        page.goto(origin)
        page.add_script_tag(path=str(Path(history.__file__).parent / "static/recent_runs.js"))
        page.click("#recent-runs-link")
        expect(page.locator(".rr-run")).to_have_count(1)
        page.click('[data-job="mine"]')
        expect(page.locator(".rr-pre")).to_contain_text("Synthetic failure")
        expect(page.locator(".rr-pre")).to_contain_text("code: 42")
        responses["/publish-history?limit=50"] = {"runs": []}
        page.evaluate("aclRecentRunsOpen()")
        expect(page.locator(".rr-msg")).to_contain_text("No finished runs")
        responses.clear()
        page.evaluate("aclRecentRunsOpen()")
        expect(page.locator(".rr-msg")).to_contain_text("could not be read")
    finally:
        page.close()

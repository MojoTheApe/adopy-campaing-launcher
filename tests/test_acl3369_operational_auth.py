import asyncio
import copy
import threading
import time
from contextlib import nullcontext
from types import SimpleNamespace

import httpx
import pytest

from src.web import app as web, operational_auth as auth, publish_jobs as jobs, web_child
from src.fb_ads_rpa.draft import RpaPublishResult
from src.analysis_agent import account_spend
from tests.profile_lease_fakes import fake_profile


EMAIL = "buyer@example.test"
ACCOUNT = "SyntheticAccount"
ASSIGNMENT = "1" * 64


@pytest.fixture
def scoped(monkeypatch, tmp_path):
    monkeypatch.setenv("ACL_WEB_USER", EMAIL)
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(auth.user_accounts, "load_key", lambda: f"{EMAIL}.9999999999." + "a" * 64)
    state = {"status": 200, "actor": {"email": EMAIL, "role": "buyer"}, "accounts": [{
        "account_name": ACCOUNT, "user_email": EMAIL, "canonical_id": "101", "ad_account_id": "act_101",
        "profile_id": "profile-test", "folder_id": "folder-test", "multilogin_instance": "A",
        "assignment_ref": ASSIGNMENT, "ready": True,
    }]}
    from config import paths
    amap = tmp_path / "authorized-map.csv"
    amap.write_text("account_name,ad_account_id,profile_id,folder_id,multilogin_instance\n"
                    f"{ACCOUNT},act_101,profile-test,folder-test,A\n"
                    "Unassigned,act_999,profile-other,folder-test,A\n", encoding="utf-8")
    monkeypatch.setattr(paths, "get_ad_account_map_path", lambda: str(amap))
    monkeypatch.setattr(auth.my_buyers, "_transport", lambda: None)
    def call(_http, method, path, key, body=None):
        assert method == "GET" and path == "/v1/operational-scope"
        assert key.startswith(EMAIL + ".")
        return state["status"], copy.deepcopy({"actor": state["actor"], "accounts": state["accounts"], "users": []})
    monkeypatch.setattr(auth.my_buyers, "_call", call)
    return state


def test_named_account_and_profile_authority_fail_closed(scoped, monkeypatch):
    grant = auth.account(ACCOUNT)
    assert grant.actor == EMAIL and grant.owner == EMAIL and grant.assignment == ASSIGNMENT
    assert auth.profile("profile-test", "folder-test", "A") == grant
    for label in ("Unassigned", "unknown"):
        with pytest.raises(auth.Denied, match="outside"):
            auth.account(label)
    with pytest.raises(auth.Denied, match="binding differs"):
        auth.profile("profile-test", "wrong-folder", "A")
    scoped["status"] = 503
    with pytest.raises(auth.Denied) as denied:
        auth.revalidate(grant)
    assert denied.value.status == 503
    scoped["status"] = 200
    scoped["accounts"][0]["assignment_ref"] = "2" * 64
    with pytest.raises(auth.Denied, match="changed"):
        auth.revalidate(grant)
    scoped["accounts"][0]["profile_id"] = "new-binding"
    with pytest.raises(auth.Denied, match="not current"):
        auth.account(ACCOUNT)
    monkeypatch.setattr(auth.user_accounts, "load_key", lambda: "owner-key")
    with pytest.raises(auth.Denied, match="Sign in"):
        auth.account(ACCOUNT)


def client_call(method, path, **kwargs):
    async def run():
        transport = httpx.ASGITransport(app=web.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            return await client.request(method, path, **kwargs)
    return asyncio.run(run())


def test_direct_wrong_account_and_profile_routes_have_no_side_effect(scoped, monkeypatch):
    calls = []
    monkeypatch.setattr(account_spend, "open_for_automation", lambda *args: calls.append(args) or (True, "synthetic"))
    monkeypatch.setattr(account_spend, "open_profile_for_automation", lambda *args: calls.append(args) or (True, "synthetic"))
    assert client_call("POST", "/account-spend/open-profile", data={"account": "Unassigned"}).status_code == 403
    assert client_call("POST", "/mlx-profile-open", data={"profile_id": "profile-other", "folder_id": "folder-test"}).status_code == 403
    assert client_call("POST", "/mlx-profile-open", data={"profile_id": "profile-test", "folder_id": "wrong"}).status_code == 403
    assert client_call("POST", "/preview-publish", data={"account_label": "Unassigned", "country": "MX"}).status_code == 403
    assert client_call("POST", "/publish-jobs", data={"account_label": "Unassigned", "country": "MX"}).status_code == 403
    assert calls == []
    assert client_call("POST", "/account-spend/open-profile", data={"account": ACCOUNT}).status_code == 200
    assert calls == [(ACCOUNT,)]
    scoped["status"] = 503
    assert client_call("POST", "/account-spend/open-profile", data={"account": ACCOUNT}).status_code == 503
    assert calls == [(ACCOUNT,)]


def test_legacy_web_routes_refuse_even_gateway_admin_but_desktop_contract_stays(scoped):
    for path in ("/api/user-assign/send", "/api/lead-assign/transfer", "/api/limited-qa/requests/old/retry", "/campaign-commands/execute", "/account-refresh/request"):
        assert web_child.web_refusal(path, "POST", "admin")[0] == 403
    assert web_child.web_refusal("/publish-jobs", "POST", "buyer") is None
    assert web_child.web_refusal("/account-spend/open-profile", "POST", "buyer") is None


def test_explicit_projection_and_owner_key_isolation_preserve_existing_conflicts(scoped, monkeypatch):
    from src.web import user_assign
    from config.paths import get_ad_account_map_path
    from pathlib import Path

    monkeypatch.setenv("ACL_HUB_OWNER_KEY", "synthetic-owner")
    assert user_assign.owner_key() == ""
    path = Path(get_ad_account_map_path())
    before = path.read_text(encoding="utf-8")
    assert auth.project_account(ASSIGNMENT) == {"ok": True, "changed": False}
    assert path.read_text(encoding="utf-8") == before
    scoped["accounts"].append({**scoped["accounts"][0], "account_name": "TeamAccount", "canonical_id": "202",
                               "ad_account_id": "act_202", "profile_id": "profile-team", "assignment_ref": "3" * 64})
    assert auth.project_account("3" * 64) == {"ok": True, "changed": True}
    assert auth.account("TeamAccount").canonical_id == "202"
    scoped["accounts"][0]["profile_id"] = "different"
    snapshot = path.read_bytes()
    with pytest.raises(auth.Denied, match="not current"):
        auth.project_account(ASSIGNMENT)
    assert path.read_bytes() == snapshot


@pytest.fixture
def synthetic_queue(monkeypatch, scoped):
    from src.web.profile_slots import ProfileSlots, SlotSettings
    monkeypatch.setattr(jobs, "use_rpa_publish", lambda: True)
    monkeypatch.setattr(jobs, "_fb_backend", lambda: "rpa")
    monkeypatch.setattr(jobs, "keep_display_awake", lambda label: nullcontext())
    monkeypatch.setattr(jobs, "_watch_screen_lock", lambda job_id: nullcontext())
    monkeypatch.setattr(jobs, "profile_key_for", lambda label: fake_profile(label))
    monkeypatch.setattr(jobs, "_refuse_held_account", lambda label: None)
    monkeypatch.setattr(jobs, "_start_stuck_watch", lambda *args: None)
    monkeypatch.setattr(jobs, "_slots", ProfileSlots(memory=lambda: None, settings=lambda: SlotSettings(override=2), tick_s=0.01))
    monkeypatch.setattr("src.web.builder_lifecycle.check_publication", lambda *args: None)
    monkeypatch.setattr(web, "_mlx_batch_refusal", lambda *args: None)
    monkeypatch.setattr("src.fb_ads_rpa.build_draft.slots_to_campaign_drafts", lambda *args, **kwargs: [SimpleNamespace(name="Synthetic draft")])
    sent = []
    def synthetic_draft(job_id, slots, *, account_label, activate, **kwargs):
        auth.revalidate_job(account_label)
        assert not activate
        sent.append((account_label, "DRAFT"))
        jobs._append_result(job_id, jobs._job_result_from_rpa(RpaPublishResult("Synthetic draft", success=True)))
        jobs._finish(job_id)
    monkeypatch.setattr(jobs, "_run_rpa", synthetic_draft)
    return sent


def form(request_id):
    return {"country": "MX", "account_label": ACCOUNT, "camp_count": "1", "camp_0_name": "Synthetic draft",
            "camp_0_ad_count": "1", "camp_0_ad_0_creative_type": "Image", "camp_0_budget": "10", "user_confirmed": "1",
            "activate": "0", "request_id": request_id}


def finished(job_id):
    for _ in range(400):
        result = jobs.get_job(job_id)
        if result and result.get("status") not in {"queued", "pending", "running", "cancelling"}:
            return result
        time.sleep(0.01)
    pytest.fail("Synthetic draft job did not finish")


def test_real_builder_submit_queue_draft_and_reassignment_failure(scoped, synthetic_queue, monkeypatch):
    sent = synthetic_queue
    first = client_call("POST", "/publish-jobs", data=form("synthetic-before"))
    assert first.status_code == 200, first.text
    before = finished(first.json()["job_id"])
    assert sent == [(ACCOUNT, "DRAFT")]
    assert before["results"][0]["campaign_name"] == "Synthetic draft"
    replay = client_call("POST", "/publish-jobs", data=form("synthetic-before"))
    assert replay.status_code == 200 and replay.json()["job_id"] == first.json()["job_id"]
    scoped["accounts"].append({**scoped["accounts"][0], "account_name": "SecondAccount", "canonical_id": "202",
                               "ad_account_id": "act_202", "profile_id": "profile-second", "assignment_ref": "3" * 64})
    auth.project_account("3" * 64)
    cross = client_call("POST", "/publish-jobs", data={**form("synthetic-before"), "account_label": "SecondAccount"})
    assert cross.status_code == 403
    original_acquire = jobs._slots.acquire
    waiting, resume = threading.Event(), threading.Event()
    def acquire(*args, **kwargs):
        waiting.set()
        if not resume.wait(timeout=4):
            raise RuntimeError("Synthetic test queue did not resume")
        return original_acquire(*args, **kwargs)
    monkeypatch.setattr(jobs._slots, "acquire", acquire)
    second = client_call("POST", "/publish-jobs", data=form("synthetic-after"))
    assert second.status_code == 200, second.text
    try:
        assert waiting.wait(3)
        scoped["accounts"] = []
    finally:
        resume.set()
    result = finished(second.json()["job_id"])
    assert sent == [(ACCOUNT, "DRAFT")]
    assert not result["results"]
    assert any("scope" in error or "assignment" in error for error in result["errors"])

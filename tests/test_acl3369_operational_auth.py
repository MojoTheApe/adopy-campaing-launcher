import asyncio
import copy
from pathlib import Path
import threading
import time
from contextlib import nullcontext
from types import SimpleNamespace

import httpx
import pytest

from src.web import app as web, operational_auth as auth, publish_jobs as jobs, web_child
from src.fb_ads_rpa.draft import CampaignDraft
from src.analysis_agent import account_spend
from tests.profile_lease_fakes import fake_profile


EMAIL = "buyer@example.test"
ACCOUNT = "SyntheticAccount"
PROFILE = fake_profile(ACCOUNT)
OTHER_PROFILE = fake_profile("Unassigned")
ASSIGNMENT = "1" * 64


@pytest.fixture
def scoped(monkeypatch, tmp_path):
    monkeypatch.setenv("ACL_WEB_USER", EMAIL)
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(auth.user_accounts, "load_key", lambda: f"{EMAIL}.9999999999." + "a" * 64)
    state = {"status": 200, "actor": {"email": EMAIL, "role": "buyer"}, "accounts": [{
        "account_name": ACCOUNT, "user_email": EMAIL, "canonical_id": "101", "ad_account_id": "act_101",
        "profile_id": PROFILE, "folder_id": "folder-test", "multilogin_instance": "A",
        "assignment_ref": ASSIGNMENT, "ready": True,
    }]}
    from config import paths
    amap = tmp_path / "authorized-map.csv"
    amap.write_text("account_name,ad_account_id,profile_id,folder_id,multilogin_instance\n"
                    f"{ACCOUNT},act_101,{PROFILE},folder-test,A\n"
                    f"Unassigned,act_999,{OTHER_PROFILE},folder-test,A\n", encoding="utf-8")
    monkeypatch.setattr(paths, "get_ad_account_map_path", lambda: str(amap))
    monkeypatch.setattr(web, "get_ad_account_map_path", lambda: str(amap))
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
    assert auth.profile(PROFILE, "folder-test", "A") == grant
    for label in ("Unassigned", "unknown"):
        with pytest.raises(auth.Denied, match="outside"):
            auth.account(label)
    with pytest.raises(auth.Denied, match="binding differs"):
        auth.profile(PROFILE, "wrong-folder", "A")
    scoped["status"] = 503
    with pytest.raises(auth.Denied) as denied:
        auth.revalidate(grant)
    assert denied.value.status == 503
    scoped["status"] = 200
    scoped["accounts"][0]["assignment_ref"] = "2" * 64
    with pytest.raises(auth.Denied, match="changed"):
        auth.revalidate(grant)
    scoped["accounts"][0]["profile_id"] = fake_profile("new-binding")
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
    assert client_call("POST", "/mlx-profile-open", data={"profile_id": OTHER_PROFILE, "folder_id": "folder-test"}).status_code == 403
    assert client_call("POST", "/mlx-profile-open", data={"profile_id": PROFILE, "folder_id": "wrong"}).status_code == 403
    assert client_call("POST", "/preview-publish", data={"account_label": "Unassigned", "country": "MX"}).status_code == 403
    assert client_call("POST", "/publish-jobs", data={"account_label": "Unassigned", "country": "MX"}).status_code == 403
    assert calls == []
    assert client_call("POST", "/account-spend/open-profile", data={"account": ACCOUNT}).status_code == 200
    assert calls == [(ACCOUNT,)]
    scoped["status"] = 503
    assert client_call("POST", "/account-spend/open-profile", data={"account": ACCOUNT}).status_code == 503
    assert calls == [(ACCOUNT,)]


def test_legacy_web_routes_refuse_even_gateway_admin_but_desktop_contract_stays(scoped):
    for path in ("/api/user-assign/send", "/api/lead-assign/transfer", "/api/limited-qa/requests/old/retry", "/campaign-commands/execute", "/account-refresh/request", "/multilogin-search", "/multilogin-start-direct", "/api/page-forms", "/api/page-photos", "/api/form-photo-upload", "/rpa-codegen/start", "/rpa-website-lab/prepare", "/rpa-teach/resume", "/rules/evaluate-now"):
        assert web_child.web_refusal(path, "POST", "admin")[0] == 403
    assert web_child.web_refusal("/publish-jobs", "POST", "buyer") is None
    assert web_child.web_refusal("/account-spend/open-profile", "POST", "buyer") is None


def test_picker_and_deferred_connection_do_not_expose_revoked_or_unassigned_profiles(scoped, monkeypatch):
    from src.web import warm_api
    monkeypatch.setattr(warm_api, "prepare_connection", lambda *args: pytest.fail("Legacy preparation called"))
    response = client_call("GET", "/api/accounts-overview")
    assert response.status_code == 200
    assert [row["label"] for row in response.json()["accounts"]] == [ACCOUNT]
    assert client_call("POST", "/connection/prepare", json={"account": ACCOUNT}).json()["code"] == "deferred_to_authorized_job"
    assert client_call("POST", "/connection/prepare", json={"account": "Unassigned"}).status_code == 403
    report = {"countries": [{"open_recs": {ACCOUNT: [], "Unassigned": []}, "account_rows": [{"account_label": ACCOUNT}, {"account_label": "Unassigned"}]}]}
    web._drop_other_buyers_builder_rows(report)
    assert list(report["countries"][0]["open_recs"]) == [ACCOUNT]
    assert [r["account_label"] for r in report["countries"][0]["account_rows"]] == [ACCOUNT]
    scoped["accounts"] = []
    assert client_call("GET", "/api/accounts-overview").json()["accounts"] == []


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
                               "ad_account_id": "act_202", "profile_id": fake_profile("TeamAccount"), "assignment_ref": "3" * 64})
    assert auth.project_account("3" * 64) == {"ok": True, "changed": True}
    assert auth.account("TeamAccount").canonical_id == "202"
    scoped["accounts"][0]["profile_id"] = fake_profile("different")
    snapshot = path.read_bytes()
    with pytest.raises(auth.Denied, match="not current"):
        auth.project_account(ASSIGNMENT)
    assert path.read_bytes() == snapshot


@pytest.fixture
def synthetic_queue(monkeypatch, scoped, tmp_path):
    from src.web.profile_slots import ProfileSlots, SlotSettings
    from src.web import publish_api
    from src.fb_api import warm
    from src.meta_campaign_agent.ad_account_map import AccountMapEntry
    from tests.test_acl1761_api_create import ACT, FakeMeta, _draft
    from config import paths

    scoped["accounts"][0].update(canonical_id=ACT.removeprefix("act_"), ad_account_id=ACT)
    amap = Path(paths.get_ad_account_map_path())
    amap.write_text(amap.read_text(encoding="utf-8").replace("act_101", ACT), encoding="utf-8")
    monkeypatch.setenv("ACL_FB_BACKEND", "api")
    monkeypatch.setattr(jobs, "use_rpa_publish", lambda: True)
    monkeypatch.setattr(jobs, "_fb_backend", lambda: "api")
    monkeypatch.setattr(jobs, "keep_display_awake", lambda label: nullcontext())
    monkeypatch.setattr(jobs, "_watch_screen_lock", lambda job_id: nullcontext())
    monkeypatch.setattr(jobs, "profile_key_for", lambda label: fake_profile(label))
    monkeypatch.setattr(jobs, "_refuse_held_account", lambda label: None)
    monkeypatch.setattr(jobs, "_start_stuck_watch", lambda *args: None)
    monkeypatch.setattr(jobs, "_slots", ProfileSlots(memory=lambda: None, settings=lambda: SlotSettings(override=2), tick_s=0.01))
    monkeypatch.setattr(warm, "job_wait", lambda *args: nullcontext())
    monkeypatch.setattr("src.web.builder_lifecycle.check_publication", lambda *args: None)
    monkeypatch.setattr(web, "_mlx_batch_refusal", lambda *args: None)
    monkeypatch.setattr("src.fb_ads_rpa.build_draft.slots_to_campaign_drafts", lambda *args, **kwargs: [SimpleNamespace(name="Synthetic draft")])
    monkeypatch.setattr("src.web.publish_preflight.meta_rules_errors", lambda *args, **kwargs: {})
    monkeypatch.setattr(publish_api, "_env_number", lambda *args: 0)
    synthetic = FakeMeta()
    synthetic.write_act = ACT
    opened = []
    entry = AccountMapEntry(ACT, folder_id="folder-test", profile_id=PROFILE, multilogin_instance="A")
    monkeypatch.setattr(publish_api, "_resolve_entry", lambda *_: entry)
    def build(_self, *args, account_label, **kwargs):
        draft = _draft(tmp_path, ads=1)
        draft.account_label = account_label
        return [draft]
    monkeypatch.setattr(publish_api.ApiPublisher, "build_drafts", build)
    def open_synthetic(self, label):
        self.account_label = label
        self._entry = entry
        self.act = ACT
        auth.verify_entry(entry, label)
        opened.append((entry.ad_account_id, entry.profile_id, entry.folder_id, entry.multilogin_instance))
        self._finish_open(label, synthetic)
    monkeypatch.setattr(publish_api.ApiPublisher, "open", open_synthetic)
    monkeypatch.setattr(publish_api.ApiPublisher, "refresh_structure", lambda *_: None)
    return synthetic, opened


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
    meta, opened = synthetic_queue
    first = client_call("POST", "/publish-jobs", data=form("synthetic-before"))
    assert first.status_code == 200, first.text
    before = finished(first.json()["job_id"])
    assert any(path.endswith("/campaigns") and body.get("status") == "PAUSED" for path, body in meta.posts)
    assert opened == [(meta.write_act, PROFILE, "folder-test", "A")], before
    assert before["results"][0]["campaign_name"] == "MX Leads 1"
    assert before["results"][0]["success"], before
    posts_before = list(meta.posts)
    replay = client_call("POST", "/publish-jobs", data=form("synthetic-before"))
    assert replay.status_code == 200 and replay.json()["job_id"] == first.json()["job_id"]
    scoped["accounts"].append({**scoped["accounts"][0], "account_name": "SecondAccount", "canonical_id": "202",
                               "ad_account_id": "act_202", "profile_id": fake_profile("SecondAccount"), "assignment_ref": "3" * 64})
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
    assert meta.posts == posts_before
    assert opened == [(meta.write_act, PROFILE, "folder-test", "A")]
    assert not result["results"]
    assert any("scope" in error or "assignment" in error for error in result["errors"])
    assert client_call("GET", "/publish-jobs/" + first.json()["job_id"]).status_code == 403
    assert client_call("POST", "/publish-jobs/" + first.json()["job_id"] + "/cancel").status_code == 403
    assert client_call("POST", "/publish-jobs/" + first.json()["job_id"] + "/close-profile").status_code == 403


def test_graph_web_rejects_rpa_before_job(scoped, synthetic_queue, monkeypatch):
    meta, opened = synthetic_queue
    monkeypatch.setattr(jobs, "_fb_backend", lambda: "rpa")
    assert client_call("POST", "/publish-jobs", data=form("synthetic-rpa")).status_code == 403
    assert not opened and not meta.posts


def test_read_provider_checks_actual_binding_after_preparation(scoped, monkeypatch):
    from src.analysis_agent import account_spend_api as api
    from src.meta_campaign_agent.ad_account_map import AccountMapEntry

    calls = []
    entry = AccountMapEntry("act_101", profile_id=PROFILE, folder_id="folder-test")
    monkeypatch.setattr(api, "_probe_local", lambda *_: ("ready", None))
    monkeypatch.setattr(api, "_open_profile", lambda profile, folder, instance:
                        calls.append((profile, folder, instance)) or SimpleNamespace(started_now=False, profile_id=profile))
    monkeypatch.setattr(account_spend, "_take_over_pending", lambda *_: None)
    grant = auth.account(ACCOUNT)
    with auth.job_grant(grant):
        got = api._open_gated(entry, ACCOUNT, account_spend._ReadOpen(ACCOUNT))
        assert got.profile_id == PROFILE
    assert calls == [(PROFILE, "folder-test", "A")]
    def revoke_during_preparation(*_args):
        scoped["accounts"][0]["assignment_ref"] = "8" * 64
        return "ready", None
    monkeypatch.setattr(api, "_probe_local", revoke_during_preparation)
    with auth.job_grant(grant), pytest.raises(auth.Denied, match="changed"):
        api._open_gated(entry, ACCOUNT, account_spend._ReadOpen(ACCOUNT))
    assert calls == [(PROFILE, "folder-test", "A")]


def test_scoped_builder_saved_documents_keep_old_data_but_hide_revoked_metadata(scoped, monkeypatch):
    allowed = f"MX|{ACCOUNT}"
    foreign = "MX|Unassigned"
    stored = {"saved_at": 5, "data": {"v": 3, "forms": {allowed: {"campaigns": []}, foreign: {"campaigns": [{"id": "private-old"}]}},
                                     "removed": {foreign: 4}, "lifecycle": {foreign + "#old": {"state": "archived"}}}}
    original = copy.deepcopy(stored)
    monkeypatch.setattr(web._builder_drafts, "load", lambda *_: {"keep": stored, "jobs": {"saved_at": 1, "data": {"old": "job"}}})
    loaded = client_call("GET", "/api/builder-state").json()["docs"]
    assert set(loaded) == {"keep"} and set(loaded["keep"]["data"]["forms"]) == {allowed}
    assert "private-old" not in str(loaded)
    assert stored == original
    monkeypatch.setattr(web._builder_drafts, "save", lambda *_a, **_kw: pytest.fail("Unscoped state mutation reached disk"))
    assert client_call("POST", "/api/builder-state", json={"name": "keep", "saved_at": 6, "data": stored["data"]}).status_code == 403


def test_graph_provider_scope_revoked_after_open_before_write(scoped, synthetic_queue):
    from src.web import publish_api
    from src.fb_api import graph
    from tests.test_acl1761_api_create import ACT

    meta, opened = synthetic_queue
    grant = auth.account(ACCOUNT)
    publisher = publish_api.ApiPublisher()
    with auth.job_grant(grant):
        publisher.open(ACCOUNT)
        assert opened == [(ACT, PROFILE, "folder-test", "A")]
        scoped["accounts"][0]["assignment_ref"] = "7" * 64
        with pytest.raises(graph.GraphStop, match="assignment"):
            publisher._client.post(f"/{ACT}/campaigns", {"status": "PAUSED"})
        assert not meta.posts
        with pytest.raises(graph.GraphStop):
            publisher._client.post(f"/{ACT}/campaigns", {"status": "PAUSED"})
        assert not meta.posts


def test_graph_actual_wrong_profile_binding_refuses_before_provider(scoped, monkeypatch):
    from src.web import publish_api
    from src.meta_campaign_agent.ad_account_map import AccountMapEntry

    monkeypatch.setattr(publish_api, "_resolve_entry", lambda *_: AccountMapEntry(
        "act_999", folder_id="folder-test", profile_id=OTHER_PROFILE, multilogin_instance="A"))
    monkeypatch.setattr(publish_api, "_open_profile", lambda *_: pytest.fail("Unexpected provider open"))
    with auth.job_grant(auth.account(ACCOUNT)), pytest.raises(auth.Denied, match="actual provider"):
        publish_api.ApiPublisher(dry_run=True).open(ACCOUNT)


def test_profile_start_refuses_revocation_during_pacer_wait(scoped, monkeypatch):
    from contextlib import contextmanager
    from src.fb_api import profile

    starts = []

    @contextmanager
    def wait_then_revoke():
        scoped["accounts"][0]["assignment_ref"] = "8" * 64
        yield {}

    monkeypatch.setattr(profile._launch, "pacer", lambda: SimpleNamespace(slot=wait_then_revoke))
    launcher = SimpleNamespace(start_profile=lambda *args, **kwargs: starts.append(args))
    grant = auth.account(ACCOUNT)
    with auth.job_grant(grant), pytest.raises(auth.Denied, match="changed"):
        profile._start_with_one_retry(launcher, PROFILE, "folder-test", "A",
                                      local_probe=lambda *_: ("none", None), sleep=lambda *_: None)
    assert starts == []


def test_read_session_refuses_revocation_after_open(scoped, monkeypatch):
    from src.analysis_agent import account_spend_api as api
    from src.fb_api import account_blocks, graph
    from src.meta_campaign_agent.ad_account_map import AccountMapEntry
    from config import paths

    act = "act_1234567890"
    scoped["accounts"][0].update(canonical_id=act.removeprefix("act_"), ad_account_id=act)
    amap = Path(paths.get_ad_account_map_path())
    amap.write_text(amap.read_text(encoding="utf-8").replace("act_101", act), encoding="utf-8")
    entry = AccountMapEntry(act, profile_id=PROFILE, folder_id="folder-test")
    read_calls = []
    transport = SimpleNamespace(install=lambda: None, navigate=lambda *a, **k: None,
                                wait_ready=lambda **kw: {"has_token": True, "kind": "ads_manager"},
                                request=lambda *a, **k: read_calls.append(a) or {"status": 200, "body": {}})
    monkeypatch.setattr(api._as, "_entry_for", lambda *_: entry)
    monkeypatch.setattr(api, "_cooldown_state", lambda *_: (0, ""))
    monkeypatch.setattr(account_blocks, "refusal", lambda *a, **k: None)
    monkeypatch.setattr(api, "_open_gated", lambda *a: SimpleNamespace(cdp_url="synthetic", profile_id=PROFILE))
    monkeypatch.setattr(api, "_open_tab", lambda *_: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(api, "_make_graph", lambda *_a, **_k: transport)
    monkeypatch.setattr(api, "_launch_note_session", lambda *_a, **_k: None)
    monkeypatch.setattr(api, "_start_cooldown", lambda *a, **k: None)
    monkeypatch.setattr(api._as, "_finish_started", lambda *a, **k: None)
    grant = auth.account(ACCOUNT)
    with auth.job_grant(grant), api._open_session(ACCOUNT) as session:
        scoped["accounts"][0]["assignment_ref"] = "8" * 64
        with pytest.raises(graph.GraphStop, match="changed"):
            session.client.get("/synthetic")
    assert read_calls == []


def test_profile_retry_refuses_revocation_after_first_attempt(scoped, monkeypatch):
    from src.fb_api import profile

    starts = []

    def first_attempt(*args, **kwargs):
        starts.append(args)
        raise OSError("synthetic connection failure")

    def wait_and_revoke(_seconds):
        scoped["accounts"][0]["assignment_ref"] = "8" * 64

    monkeypatch.setattr(profile._launch, "pacer", lambda: SimpleNamespace(slot=lambda: nullcontext({})))
    monkeypatch.setattr(profile._launch, "record_start", lambda **kwargs: None)
    monkeypatch.setattr(profile._launch, "is_launcher_connection_error", lambda *_: True)
    monkeypatch.setattr(profile, "_adopt_after_abort", lambda *_: None)
    monkeypatch.setattr("src.fb_api.mlx_session.humanize", lambda *_: ("synthetic failure", ""))
    grant = auth.account(ACCOUNT)
    launcher = SimpleNamespace(start_profile=first_attempt)
    with auth.job_grant(grant), pytest.raises(auth.Denied, match="changed"):
        profile._start_with_one_retry(launcher, PROFILE, "folder-test", "A",
                                      local_probe=lambda *_: ("none", None), sleep=wait_and_revoke)
    assert len(starts) == 1

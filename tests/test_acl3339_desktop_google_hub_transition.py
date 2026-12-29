import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from urllib.parse import urlsplit

import pytest

from config import paths, token_vault
from src.analysis_agent import connection_settings as cs
from src.web import account_links, hidden_accounts
from src.web import user_accounts as ua

OLD = "previous@example.test"
NEW = "current@example.test"
WATCH = "buyer@example.test"


def key(email):
    return f"{email}.1999999999." + "a" * 64


def body(response):
    return json.loads(response.body.decode("utf-8"))


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    token = tmp_path / "token.json"
    workspace = tmp_path / "map.csv"
    workspace.write_bytes(b"account_name\nPrevious workspace account\n")
    active = {
        "next": OLD, "hub_fail": False, "verified": True, "calls": [], "userinfo": [],
        "accept_pending": False, "account_writes": [],
    }

    def select(email):
        token.write_text(json.dumps({"refresh_token": f"grant-for-{email}", "email": email}), encoding="utf-8")

    def read_team(service=None, *, interactive=False):
        assert interactive
        # Reuse the real sign-in function, replacing the browser/Sheets boundary only.
        assert not ua.load_key()
        select(active["next"])
        return {}

    def userinfo(request, timeout):
        from io import BytesIO

        assert request.full_url == cs.USERINFO_URL
        email = request.get_header("Authorization").removeprefix("Bearer access-for-")
        active["userinfo"].append(email)
        return BytesIO(json.dumps({"email": email, "email_verified": active["verified"]}).encode())

    def hub(method, url, headers, raw):
        path = urlsplit(url).path
        email = ua._email_of(headers.get("Authorization", "").removeprefix("Bearer "))
        if path == "/v1/session":
            email = json.loads(raw)["google_access_token"].removeprefix("access-for-")
            active["calls"].append((method, path, email))
            if active["hub_fail"]:
                return 503, {}, {}
            return 200, {}, {"email": email, "key": key(email)}
        active["calls"].append((method, path, email))
        assert email in {OLD, NEW}
        if path == "/v1/company-buyers":
            return 200, {}, {"buyers": [{"email": WATCH, "name": "Buyer"}]}
        if path == "/v1/my-watch":
            return (200, {}, {"buyers": [{"email": WATCH, "manageable": True}]}) if email == NEW else (403, {}, {})
        if path == "/api/users":
            assert email == OLD
            return 200, {}, {"users": [{"email": OLD, "role": "admin", "name": "Admin"}]}
        if path == "/v1/my-accounts":
            return 200, {}, {"accounts": []}
        if path in {"/v1/library-access", "/v1/my-settings"}:
            return 403, {}, {}
        if path == "/v1/my-accounts/seed":
            rows = json.loads(raw)["rows"]
            active["account_writes"].append(("seed", email, rows))
            return 200, {}, {"seeded": len(rows)}
        if path == "/v1/my-accounts/add":
            rows = json.loads(raw)["rows"]
            active["account_writes"].append(("add", email, rows))
            if not active["accept_pending"]:
                return 503, {}, {}
            return 200, {}, {"results": [
                {"account_name": row["account_name"], "status": "added"} for row in rows
            ]}
        pytest.fail(f"Unexpected Hub route: {path}")

    monkeypatch.setattr(paths, "get_local_config_dir", lambda: str(tmp_path))
    monkeypatch.setattr(paths, "get_google_oauth_token_path", lambda: str(token))
    monkeypatch.setattr(paths, "get_ad_account_map_path", lambda: str(workspace))
    monkeypatch.setattr(account_links, "get_local_config_dir", lambda: str(tmp_path))
    monkeypatch.setattr(account_links, "get_ad_account_map_path", lambda: str(workspace))
    monkeypatch.setattr(hidden_accounts, "get_hidden_accounts_path", lambda: str(tmp_path / "hidden.json"))
    monkeypatch.delenv("ACL_WEB_USER", raising=False)
    monkeypatch.delenv("ACL_LIBRARY_TOKEN", raising=False)
    monkeypatch.setattr(token_vault, "read_secret_text", lambda path: Path(path).read_text(encoding="utf-8"))
    monkeypatch.setattr(token_vault, "write_secret_text", lambda path, value: Path(path).write_text(value, encoding="utf-8"))
    monkeypatch.setattr(cs, "read_remote", read_team)
    monkeypatch.setattr(cs, "apply", lambda values, writer: {"updated": []})
    monkeypatch.setattr(cs, "check_all", lambda: [])
    monkeypatch.setattr("urllib.request.urlopen", userinfo)
    monkeypatch.setattr(ua, "_google_access_token", lambda: f"access-for-{ua._google_token_info()['email']}")
    monkeypatch.setattr(ua, "token_status", lambda: "ok" if token.is_file() else "none")
    monkeypatch.setattr(ua, "_urllib_http", hub)
    from src.web import app, my_buyers

    monkeypatch.setattr(app, "_after_connections_change", lambda: None)
    monkeypatch.setattr(my_buyers, "_transport", lambda: hub)
    my_buyers.forget_role()
    select(OLD)
    (tmp_path / "user_session.json").write_text(json.dumps({"key": key(OLD)}), encoding="utf-8")   # ACL-3603: worked here
    ua._save_key(key(OLD))
    cs.remember_account_email(OLD)
    return app, active, token, workspace, select


def run(endpoint):
    return asyncio.run(endpoint())


def test_switch_a_to_b_to_a_and_sign_out_keep_workspaces_separate(desktop, monkeypatch):
    app, active, token, workspace, _ = desktop
    before = workspace.read_bytes()
    from src.web import publish_jobs

    queue = workspace.parent / ua._PENDING_FILE
    queue.write_text(json.dumps({"by_email": {OLD: [{"account_name": "Pending A"}]}}), encoding="utf-8")
    original_queue = queue.read_bytes()
    draft = workspace.parent / "builder_drafts.json"
    draft.write_bytes(b'{"docs": {"keep": "original workspace"}}')
    original_draft = draft.read_bytes()
    job = {"job_id": "pending-fixture", "status": "queued", "account_label": "Original workspace account"}
    monkeypatch.setitem(publish_jobs._jobs, job["job_id"], job.copy())
    assert body(run(app.api_my_buyers_state))["role"] == "admin"

    active["next"] = NEW
    response = run(app.api_connections_sign_in)
    assert response.status_code == 200 and body(response)["account"]["email"] == NEW
    assert ua._email_of(ua.load_key()) == NEW
    assert active["userinfo"] == [NEW]
    state = body(run(app.api_my_buyers_state))
    assert state["role"] == "team_lead" and [row["email"] for row in state["watch"]] == [WATCH]
    # ACL-3603: the second person works, in their own files; the first person's stay as they were.
    assert ua.sync()["status"] == "updated" and ua.local_map_available()
    assert Path(paths.person_dir()).parent == workspace.parent / "people"
    assert workspace.read_bytes() == before and queue.read_bytes() == original_queue
    assert [(method, path) for method, path, email in active["calls"] if email == NEW and method == "POST"] == [
        ("POST", "/v1/session")]

    active["next"] = OLD
    assert body(run(app.api_connections_sign_in))["account"]["email"] == OLD
    assert ua._email_of(ua.load_key()) == OLD and ua.local_map_available()
    assert body(run(app.api_my_buyers_state))["role"] == "admin"
    assert body(run(app.api_connections_sign_out))["account"] == {"signed_in": False, "email": ""}
    assert not token.exists() and not ua.load_key() and Path(paths.person_dir()).name == "signed-out"
    assert body(run(app.api_my_buyers_state))["reason"] == "signed_out"
    assert workspace.read_bytes() == before and queue.read_bytes() == original_queue
    assert draft.read_bytes() == original_draft
    assert publish_jobs._jobs[job["job_id"]] == job


@pytest.mark.parametrize("failure", ["hub_fail", "unverified"])
def test_failed_rebind_never_resumes_old_key_or_sync(desktop, failure):
    app, active, _token, workspace, _ = desktop
    before = workspace.read_bytes()
    active["next"] = NEW
    if failure == "hub_fail":
        active["hub_fail"] = True
    else:
        active["verified"] = False
    assert run(app.api_connections_sign_in).status_code == 400
    assert not ua.load_key() and body(run(app.api_my_buyers_state))["reason"] == "signed_out"
    calls = list(active["calls"])
    assert ua.sync()["status"] == "signin_required"
    assert active["calls"] == calls and not any(email == OLD for _m, _p, email in calls)
    assert workspace.read_bytes() == before

    active.update(hub_fail=False, verified=True)
    assert body(run(app.api_connections_sign_in))["account"]["email"] == NEW
    assert ua._email_of(ua.load_key()) == NEW


def test_legacy_key_and_changed_google_grant_cannot_authorize_prior_user(desktop):
    _app, _active, _token, _workspace, select = desktop
    ua._write_key_record({"key": key(OLD)})
    select(NEW)
    assert not ua.load_key()
    assert ua.sync()["status"] == "updated"
    assert ua._email_of(ua.load_key()) == NEW
    select(OLD)
    assert not ua.load_key()


def test_web_child_keeps_gateway_key_without_desktop_google_token(desktop, monkeypatch):
    app, _active, token, _workspace, _ = desktop
    token.unlink()
    ua._write_key_record({"key": key(NEW)})
    monkeypatch.setenv("ACL_WEB_USER", NEW)
    assert ua.load_key() == key(NEW)
    assert run(app.api_connections_sign_in).status_code == 400
    assert run(app.api_connections_sign_out).status_code == 400
    assert ua.load_key() == key(NEW)


def test_requests_arriving_during_oauth_have_no_prior_authority(desktop, monkeypatch):
    app, active, _token, workspace, _select = desktop
    read_team = cs.read_remote
    oauth_started = Event()
    release_oauth = Event()

    def held_read(service=None, *, interactive=False):
        oauth_started.set()
        assert release_oauth.wait(10)
        return read_team(service, interactive=interactive)

    monkeypatch.setattr(cs, "read_remote", held_read)
    active["next"] = NEW
    contents = workspace.read_bytes()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(run, app.api_connections_sign_in)
        try:
            assert oauth_started.wait(10)
            assert not ua.load_key()
            assert ua.sync()["status"] == "busy"
            assert ua.add_to_hub([{"account_name": "During switch"}]) == {"status": "no_key"}
            assert body(run(app.api_my_buyers_state))["reason"] == "signed_out"
        finally:
            release_oauth.set()
        assert body(future.result(timeout=10))["account"]["email"] == NEW
    assert ua.sync()["status"] == "updated"
    assert workspace.read_bytes() == contents
    assert active["calls"][0] == ("POST", "/v1/session", NEW)
    assert {email for _m, _p, email in active["calls"]} == {NEW} and active["account_writes"] == []


def test_admitted_account_write_does_not_change_actor_during_login(desktop):
    app, active, _token, _workspace, _select = desktop
    write_started = Event()
    release_write = Event()
    admissions = []

    def held_add(method, url, headers, _data):
        key_email = ua._email_of(headers["Authorization"].removeprefix("Bearer "))
        admissions.append((method, urlsplit(url).path, key_email))
        write_started.set()
        assert release_write.wait(10)
        return 200, {}, {"results": [{"account_name": "Already admitted", "status": "added"}]}

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(ua.add_to_hub, [{"account_name": "Already admitted"}], held_add)
        try:
            assert write_started.wait(10)
            active["next"] = NEW
            assert body(run(app.api_connections_sign_in))["account"]["email"] == NEW
            by = []
            ua.add_to_hub([{"account_name": "New request"}], lambda _m, _u, headers, _d: (
                by.append(ua._email_of(headers["Authorization"].removeprefix("Bearer "))), (503, {}, {}))[1])
            assert by == [NEW]
        finally:
            release_write.set()
        assert future.result(timeout=10)["email"] == OLD
    assert admissions == [("POST", "/v1/my-accounts/add", OLD)]
    assert ua._email_of(ua.load_key()) == NEW


def test_running_job_retains_its_admitted_account_and_revision(desktop, monkeypatch):
    from src.web import publish_jobs as jobs

    app, active, _token, _workspace, _select = desktop
    account = "Previous workspace account"
    admitted = Event()
    release = Event()
    finished = []
    monkeypatch.setattr(jobs, "_jobs", {})
    monkeypatch.setattr(jobs, "_persist_job", lambda *args, **kwargs: None)
    monkeypatch.setattr(jobs, "_log_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(jobs, "use_rpa_publish", lambda: True)

    def fake_rpa(job_id, _slots, *, account_label, **_kwargs):
        with jobs._jobs_lock:
            jobs._jobs[job_id]["status"] = "running"
        admitted.set()
        assert release.wait(10)
        with jobs._jobs_lock:
            assert jobs._jobs[job_id]["account_label"] == account_label == account
            jobs._jobs[job_id]["status"] = "done"
        finished.append(job_id)

    monkeypatch.setattr(jobs, "_run_job_inner", fake_rpa)
    job_id = jobs.create_job(account, "BR", [], dry_run=True)
    revision = jobs.get_job(job_id)["plan_revision"]
    with ThreadPoolExecutor(max_workers=1) as pool:
        runner = pool.submit(
            jobs._run_job, job_id, [], account_label=account, country="BR",
            via_multilogin=True, activate=False, dry_run=True,
        )
        try:
            assert admitted.wait(10)
            active["next"] = NEW
            assert body(run(app.api_connections_sign_in))["account"]["email"] == NEW
            running = jobs.get_job(job_id)
            assert (running["status"], running["account_label"], running["plan_revision"]) == ("running", account, revision)
        finally:
            release.set()
        runner.result(timeout=10)
    assert finished == [job_id]


def test_each_person_sends_only_their_own_queue_and_list(desktop):
    app, active, _token, workspace, _select = desktop
    pending = workspace.parent / ua._PENDING_FILE
    old_rows = [{"account_name": "Pending from A"}]
    new_rows = [{"account_name": "Pending from B"}]
    pending.write_text(json.dumps({"by_email": {OLD: old_rows, NEW: new_rows}}), encoding="utf-8")
    before_queue = pending.read_bytes()
    before_map = workspace.read_bytes()
    active.update(next=NEW, hub_fail=True, accept_pending=True)

    assert run(app.api_connections_sign_in).status_code == 400
    assert ua.sync()["status"] == "signin_required"
    assert pending.read_bytes() == before_queue
    assert workspace.read_bytes() == before_map
    assert active["account_writes"] == []

    active["hub_fail"] = False
    assert body(run(app.api_connections_sign_in))["account"]["email"] == NEW
    ua.sync()
    assert ua.load_pending(OLD) == old_rows and ua.load_pending(NEW) == []
    assert workspace.read_bytes() == before_map

    active["next"] = OLD
    assert body(run(app.api_connections_sign_in))["account"]["email"] == OLD
    sent = [(operation, email, [row["account_name"] for row in rows])
            for operation, email, rows in active["account_writes"]]
    assert sent == [
        ("add", NEW, ["Pending from B"]),
        ("add", OLD, ["Previous workspace account"]),
        ("add", OLD, ["Pending from A"]),
    ]
    assert ua.load_pending(OLD) == []
    assert workspace.read_bytes() == before_map

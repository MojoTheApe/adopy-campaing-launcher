import asyncio
import json
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from config import paths, token_vault
from src.analysis_agent import connection_settings as cs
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
    active = {"next": OLD, "hub_fail": False, "verified": True, "calls": [], "userinfo": []}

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
        pytest.fail(f"Unexpected Hub route: {path}")

    monkeypatch.setattr(paths, "get_local_config_dir", lambda: str(tmp_path))
    monkeypatch.setattr(paths, "get_google_oauth_token_path", lambda: str(token))
    monkeypatch.setattr(paths, "get_ad_account_map_path", lambda: str(workspace))
    monkeypatch.setattr(token_vault, "read_secret_text", lambda path: Path(path).read_text(encoding="utf-8"))
    monkeypatch.setattr(token_vault, "write_secret_text", lambda path, value: Path(path).write_text(value, encoding="utf-8"))
    monkeypatch.setattr(cs, "read_remote", read_team)
    monkeypatch.setattr(cs, "apply", lambda values, writer: {"updated": []})
    monkeypatch.setattr(cs, "check_all", lambda: [])
    monkeypatch.setattr("urllib.request.urlopen", userinfo)
    monkeypatch.setattr(ua, "_google_access_token", lambda: f"access-for-{ua._google_token_info()['email']}")
    monkeypatch.setattr(ua, "token_status", lambda: "ok" if token.is_file() else "none")
    monkeypatch.setattr(ua, "_urllib_http", hub)
    monkeypatch.setattr(ua, "_sync_with_key", lambda *_args, **_kw: {"ok": True, "status": "updated"})
    from src.web import app, my_buyers

    monkeypatch.setattr(app, "_after_connections_change", lambda: None)
    monkeypatch.setattr(my_buyers, "_transport", lambda: hub)
    my_buyers.forget_role()
    select(OLD)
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
    assert ua.sync()["status"] == "other_workspace" and not ua.local_map_available()
    from src.web import account_snapshot

    assert account_snapshot.send([], None)["status"] == "other_workspace"
    assert workspace.read_bytes() == before and queue.read_bytes() == original_queue
    assert [(method, path) for method, path, email in active["calls"] if email == NEW and method == "POST"] == [
        ("POST", "/v1/session")]

    active["next"] = OLD
    assert body(run(app.api_connections_sign_in))["account"]["email"] == OLD
    assert ua._email_of(ua.load_key()) == OLD and ua.local_map_available()
    assert body(run(app.api_my_buyers_state))["role"] == "admin"
    assert body(run(app.api_connections_sign_out))["account"] == {"signed_in": False, "email": ""}
    assert not token.exists() and not ua.load_key()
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
    assert ua.sync()["status"] == "other_workspace"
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

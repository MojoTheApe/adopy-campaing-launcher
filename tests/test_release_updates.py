"""Updates of the installed ACL.exe from GitHub Releases (ACL-1240).

A local HTTP server plays GitHub: the releases API wants the token, a release
asset answers with a redirect to "storage", and storage must NOT receive the
token — exactly how a private repository's assets behave.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from src.web import release_updates as ru

INSTALLER = b"MZ" + b"\x00" * 4096


@pytest.fixture(autouse=True)
def reset_update_reservations(monkeypatch):
    from src.web import publish_jobs as jobs, update_queue
    from src.fb_ads_rpa.operations import browser_operation
    monkeypatch.setattr(jobs, "_update_reserved", False)
    monkeypatch.setattr(jobs, "_jobs", {})
    monkeypatch.setattr(update_queue, "POLL_SECONDS", 0.01)
    update_queue.reset()
    yield
    update_queue.reset()
    browser_operation.release()
    jobs.release_update()
    if ru.apply_lock.locked():
        ru.apply_lock.release()


class FakeGitHub:
    def __init__(self):
        self.version = "2026-09-20"
        self.installer = INSTALLER
        self.published_sha = hashlib.sha256(INSTALLER).hexdigest()
        self.storage_saw_token: list[bool] = []
        self.api_calls = 0
        self.down = False
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body=b"", headers=None):
                self.send_response(code)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                base = f"http://127.0.0.1:{fake.port}"
                if self.path.startswith("/storage/"):
                    fake.storage_saw_token.append("Authorization" in self.headers)
                    return self._send(200, fake.installer if self.path.endswith(".exe") else fake.release_json())
                if fake.down:
                    return self._send(503)
                if self.headers.get("Authorization") != "Bearer read-token":
                    return self._send(401)
                fake.api_calls += 1
                if self.path == "/repos/adopy/acl-releases/releases/latest":
                    return self._send(200, json.dumps({"assets": [
                        {"name": "release.json", "url": f"{base}/assets/1"},
                        {"name": fake.name(), "url": f"{base}/assets/2"}]}).encode())
                if self.path == "/assets/1":
                    return self._send(302, headers={"Location": f"{base}/storage/release.json"})
                if self.path == "/assets/2":
                    return self._send(302, headers={"Location": f"{base}/storage/{fake.name()}"})
                return self._send(404)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def name(self):
        return f"Adopy-Campaign-Launcher-Setup-{self.version}.exe"

    def release_json(self):
        return json.dumps({"schema": 1, "version": self.version, "tag": f"acl-release-{self.version}",
                           "installer": {"name": self.name(), "size": len(INSTALLER), "sha256": self.published_sha,
                                         "url": "unused"},
                           "fixed": [{"issue": "ACL-1241", "pull_requests": [244], "notes": ["Team library"]}]}).encode()


@pytest.fixture
def github(tmp_path, monkeypatch):
    fake = FakeGitHub()
    monkeypatch.setattr(ru, "API", f"http://127.0.0.1:{fake.port}")
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("ACL_RELEASES_REPO", "adopy/acl-releases")
    monkeypatch.setenv("ACL_UPDATE_TOKEN", "read-token")
    monkeypatch.setattr(ru, "installed_version", lambda: "2026-09-03e")
    yield fake
    fake.server.shutdown()


def test_a_newer_release_is_offered_with_what_it_fixes(github):
    state = ru.check()
    assert state["available"] and state["channel"] == "release"
    assert state["candidate"]["version"] == "2026-09-20"
    assert state["fixed"][0]["issue"] == "ACL-1241"
    assert "read-token" not in json.dumps(state)
    assert github.storage_saw_token == [False], "the token must not travel to asset storage"


def test_github_is_asked_at_most_every_minute(github):
    ru.check(now=1000.0)
    calls = github.api_calls
    ru.check(now=1000.0 + 30)
    assert github.api_calls == calls
    ru.check(now=1000.0 + 25 * 3600)
    assert github.api_calls > calls
    ru.check(now=1000.0 + 25 * 3600 + 60, force=True)
    assert github.api_calls > calls + 2


def test_the_same_version_is_up_to_date(github, monkeypatch):
    monkeypatch.setattr(ru, "installed_version", lambda: "2026-09-20")
    state = ru.check()
    assert not state["available"] and state["note"] == "ACM is up to date."


def test_an_outage_keeps_the_last_known_release_and_says_why(github):
    ru.check(now=1000.0)
    github.down = True
    state = ru.check(now=1000.0 + 25 * 3600)
    assert state["available"], "the release seen yesterday is still offered"
    github.down = True
    ru._state_path().unlink()
    state = ru.check(now=5000.0 + 50 * 3600)
    assert not state["ok"] and "503" in state["note"]


def test_without_a_channel_nothing_is_offered(github, monkeypatch):
    monkeypatch.delenv("ACL_UPDATE_TOKEN")
    state = ru.check()
    assert not state["available"] and "not configured" in state["note"]


def test_a_rejected_token_is_named_plainly(github, monkeypatch):
    monkeypatch.setenv("ACL_UPDATE_TOKEN", "wrong")
    state = ru.check(force=True)
    assert not state["ok"] and "token" in state["note"] and "wrong" not in state["note"]


def test_the_installer_is_kept_only_when_its_sha256_matches(github):
    setup, manifest = ru.download()
    assert setup.read_bytes() == INSTALLER and manifest["version"] == "2026-09-20"
    calls = github.api_calls
    ru.download()  # второй раз уже скачанный и проверенный файл не качается
    assert github.api_calls == calls + 2  # только latest + release.json
    setup.unlink()
    github.installer = INSTALLER + b"tampered"
    with pytest.raises(ru.UpdateError, match="SHA-256"):
        ru.download()
    assert not setup.exists()


@pytest.mark.parametrize("field,value", [
    ("sha256", "not-a-hash"), ("name", "..\\evil.exe"), ("name", "setup.msi"), ("size", 0)])  # linux-ok: a hostile file name rejected by a whitelist, runs on any OS
def test_a_suspicious_release_json_is_refused(field, value):
    good = {"schema": 1, "version": "2026-09-20",
            "installer": {"name": "Setup.exe", "size": 10, "sha256": "a" * 64}}
    ru.parse_release(json.dumps(good).encode())
    good["installer"][field] = value
    with pytest.raises(ru.UpdateError):
        ru.parse_release(json.dumps(good).encode())


def test_the_helper_is_started_only_from_the_installed_exe(tmp_path, monkeypatch):
    monkeypatch.setattr(ru.sys, "frozen", False, raising=False)
    with pytest.raises(ru.UpdateError, match="installed ACL.exe"):
        ru.start_helper(tmp_path / "Setup.exe", {"version": "2026-09-20"})


def test_installed_build_update_route(github, monkeypatch):
    from src.web import app as web
    from src.web import acl_update

    monkeypatch.setattr(web.sys, "frozen", True, raising=False)
    started, exited = [], []
    monkeypatch.setattr(ru, "start_helper", lambda setup, manifest: started.append((setup.name, manifest["version"])))
    monkeypatch.setattr(acl_update, "schedule_exit", lambda *a, **k: exited.append(True))
    ok = asyncio.run(web.acl_update_apply())
    assert json.loads(ok.body) == {"ok": True, "target": "2026-09-20"}
    assert started == [(github.name(), "2026-09-20")] and exited == [True]


def test_installed_build_update_waits_for_publishing(github, monkeypatch):
    """ACL-2668 №11: no refusal while a campaign job runs — the update queues,
    survives a page reload (server state) and starts by itself after the job."""
    from src.web import app as web, acl_update, update_queue
    import src.web.publish_jobs as jobs

    monkeypatch.setattr(web.sys, "frozen", True, raising=False)
    started, exited = [], threading.Event()
    monkeypatch.setattr(ru, "start_helper", lambda setup, manifest: started.append(manifest["version"]))
    monkeypatch.setattr(acl_update, "schedule_exit", lambda *a, **k: exited.set())
    jobs._jobs["run"] = {"status": "running"}

    queued = json.loads(asyncio.run(web.acl_update_apply()).body)
    assert queued["ok"] and queued["queued"] and queued["target"] == "2026-09-20"
    assert queued["message"] == update_queue.WAITING_TEXT
    assert not exited.wait(0.2) and started == []
    # Second click: still the same queued update, no second download or helper.
    assert json.loads(asyncio.run(web.acl_update_apply()).body)["queued"]

    class _Req:
        query_params = {"fetch": "0"}
    seen = json.loads(asyncio.run(web.acl_update_check(_Req())).body)
    assert seen["queued"]["state"] == "waiting"

    jobs._jobs["run"]["status"] = "done"
    assert exited.wait(5)
    assert started == ["2026-09-20"]
    assert jobs._update_reserved and ru.apply_lock.locked()
    assert update_queue.status()["state"] == "starting"


def test_queued_update_that_fails_to_start_frees_everything(github, monkeypatch):
    from src.web import app as web, update_queue
    import src.web.publish_jobs as jobs

    monkeypatch.setattr(web.sys, "frozen", True, raising=False)
    def fail(*args): raise ru.UpdateError("helper did not start")
    monkeypatch.setattr(ru, "start_helper", fail)
    jobs._jobs["run"] = {"status": "running"}
    assert json.loads(asyncio.run(web.acl_update_apply()).body)["queued"]
    jobs._jobs["run"]["status"] = "done"
    for _ in range(500):
        if update_queue.status()["state"] == "failed":
            break
        threading.Event().wait(0.01)
    state = update_queue.status()
    assert state["state"] == "failed" and state["error"] == "helper did not start"
    assert not ru.apply_lock.locked() and not jobs._update_reserved


def test_health_names_the_running_version(monkeypatch):
    from src.web import app as web

    monkeypatch.setattr(web, "_installed_release", lambda: {"tag": "2026-09-20"})
    body = json.loads(asyncio.run(web.health()).body)
    # `config` — чей это дешборд (ACL-1309); его проверяет
    # tests/test_the_dashboard_says_whose_it_is.py.
    from config.paths import config_identity

    assert body == {"app": "ACL", "ok": True, "version": "2026-09-20", "config": config_identity()}


def test_an_older_latest_release_is_not_an_update(github):
    github.version = "2026-09-01"
    assert not ru.check(force=True)["available"]
    with pytest.raises(ru.UpdateError):
        ru.download()


@pytest.mark.parametrize("payload", [[], None, {"schema": 1, "version": "v", "installer": []}])
def test_non_object_manifests_fail_cleanly(payload):
    with pytest.raises(ru.UpdateError):
        ru.parse_release(json.dumps(payload).encode())


def test_queued_publish_is_still_busy(monkeypatch):
    from src.web import publish_jobs as jobs
    monkeypatch.setattr(jobs, "_jobs", {"one": {"status": "queued"}})
    assert jobs.active_job_count() == 1


def test_update_reservation_blocks_new_jobs(monkeypatch):
    from src.web import publish_jobs as jobs
    monkeypatch.setattr(jobs, "use_rpa_publish", lambda: True)
    assert jobs.reserve_update()
    with pytest.raises(RuntimeError, match="restarting"):
        jobs.create_job("account", "country", [])
    jobs.release_update()
    assert jobs.create_job("account", "country", [])


def test_duplicate_update_does_not_launch_another_helper(github, monkeypatch):
    from src.web import app as web, acl_update
    monkeypatch.setattr(web.sys, "frozen", True, raising=False)
    started = []
    monkeypatch.setattr(ru, "start_helper", lambda *args: started.append(1))
    monkeypatch.setattr(acl_update, "schedule_exit", lambda: None)
    assert asyncio.run(web.acl_update_apply()).status_code == 200
    assert asyncio.run(web.acl_update_apply()).status_code == 409
    assert started == [1]


def test_failed_helper_releases_reservations(github, monkeypatch):
    from src.web import app as web, publish_jobs as jobs
    monkeypatch.setattr(web.sys, "frozen", True, raising=False)
    def fail(*args): raise ru.UpdateError("helper did not start")
    monkeypatch.setattr(ru, "start_helper", fail)
    assert asyncio.run(web.acl_update_apply()).status_code == 400
    assert not ru.apply_lock.locked()
    assert jobs.reserve_update()


def test_running_account_read_does_not_block_the_update(github, monkeypatch):
    """ACL-2668 №11: the restart interrupts the read; the read queue runs it again."""
    from src.web import app as web, acl_update
    from src.fb_ads_rpa.operations import browser_operation
    monkeypatch.setattr(web.sys, "frozen", True, raising=False)
    started = []
    monkeypatch.setattr(ru, "start_helper", lambda *args: started.append(1))
    monkeypatch.setattr(acl_update, "schedule_exit", lambda *a, **k: None)
    ready, finish = threading.Event(), threading.Event()
    def reader():
        with browser_operation.reading():
            ready.set()
            finish.wait(15)
    thread = threading.Thread(target=reader)
    thread.start()
    try:
        assert ready.wait(5)
        response = asyncio.run(web.acl_update_apply())
        assert response.status_code == 200 and not json.loads(response.body).get("queued")
        assert started == [1]
    finally:
        finish.set()
        thread.join(5)


def test_channel_cache_is_not_reused_for_another_repository(github, monkeypatch):
    assert ru.check(force=True)["available"]
    monkeypatch.setenv("ACL_RELEASES_REPO", "adopy/other-releases")
    assert not ru.check()["available"]


def test_token_is_never_sent_to_an_asset_url_on_another_host(monkeypatch):
    calls = []
    monkeypatch.setattr(ru.urllib.request, "build_opener", lambda *a: calls.append(a))
    with pytest.raises(ru.UpdateError):
        ru._request("https://example.invalid/asset", ru.Channel("owner/repo", "secret"), accept="application/octet-stream")
    assert not calls


@pytest.mark.parametrize("name", ["drive:Setup.exe", "CON.exe", "bad?name.exe"])
def test_windows_unsafe_installer_names_are_rejected(github, name):
    manifest = json.loads(github.release_json())
    manifest["installer"]["name"] = name
    with pytest.raises(ru.UpdateError):
        ru.parse_release(json.dumps(manifest).encode())


def test_update_interface_uses_runtime_results():
    from pathlib import Path
    import shutil
    import subprocess
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for the dashboard behavior harness")
    subprocess.run([node, str(Path(__file__).with_name("release_updates_ui_harness.cjs"))], check=True, timeout=20)


def test_helper_launch_failure_leaves_the_dashboard_running(tmp_path, monkeypatch):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(ru.sys, "frozen", True, raising=False)
    def fail(*args, **kwargs):
        assert kwargs["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
        assert (ru.updates_dir() / "pending.json").exists()
        raise OSError("launch failed")
    monkeypatch.setattr(ru.subprocess, "Popen", fail)
    with pytest.raises(ru.UpdateError, match="still running"):
        ru.start_helper(tmp_path / "Setup.exe", {"version": "2026-09-20"})
    assert not (ru.updates_dir() / "pending.json").exists()


def test_job_started_during_the_download_makes_the_update_wait(github, monkeypatch):
    """ACL-2890: a publish job that starts while the installer downloads is not a
    refusal — the update queues behind it and installs once it ends."""
    from src.web import app as web, acl_update, update_queue
    import src.web.publish_jobs as jobs

    monkeypatch.setattr(web.sys, "frozen", True, raising=False)
    started, exited = [], threading.Event()
    monkeypatch.setattr(ru, "start_helper", lambda setup, manifest: started.append(manifest["version"]))
    monkeypatch.setattr(acl_update, "schedule_exit", lambda *a, **k: exited.set())
    real_download = ru.download

    def download_while_a_job_starts(*args, **kwargs):
        result = real_download(*args, **kwargs)
        jobs._jobs["late"] = {"status": "running"}
        return result
    monkeypatch.setattr(ru, "download", download_while_a_job_starts)

    response = asyncio.run(web.acl_update_apply())
    body = json.loads(response.body)
    assert response.status_code == 200 and body["ok"] and body["queued"]
    assert body["message"] == update_queue.WAITING_TEXT
    assert not exited.wait(0.2) and started == []

    jobs._jobs["late"]["status"] = "done"
    assert exited.wait(5)
    assert started == ["2026-09-20"]


def test_release_update_path_has_no_busy_refusals():
    """ACL-2890: reads and publish jobs never turn into a 409 on the release path."""
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "src" / "web" / "app.py").read_text(encoding="utf-8")
    for refusal in ("Wait for browser reading to finish", "Wait for campaign jobs to finish",
                    "Campaign jobs started during the download"):
        assert refusal not in source


# ── ACL-3001: настоящая причина, почему помощник не запустился ───────────

def _helper_fails(monkeypatch, tmp_path, error):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(ru.sys, "frozen", True, raising=False)
    monkeypatch.setattr(ru.sys, "executable", str(tmp_path / "ACL.exe"))

    def popen(*args, **kwargs):
        raise error
    monkeypatch.setattr(ru.subprocess, "Popen", popen)
    with pytest.raises(ru.UpdateError) as caught:
        ru.start_helper(tmp_path / "Setup.exe", {"version": "2026-09-20"})
    return str(caught.value), json.loads((tmp_path / "updates" / "last_update.json").read_text(encoding="utf-8"))


def test_denied_helper_start_is_recorded_with_winerror(tmp_path, monkeypatch, caplog):
    error = PermissionError(13, "Access is denied")
    error.winerror = 5
    with caplog.at_level("ERROR"):
        message, record = _helper_fails(monkeypatch, tmp_path, error)
    assert message == "The update helper could not start (WinError 5: access is denied). ACM is still running."
    assert record["result"] == "not_started"
    assert record["error_class"] == "PermissionError" and record["winerror"] == 5 and record["errno"] == 13
    assert record["strerror"] == "Access is denied" and record["executable_exists"] is False
    assert "winerror=5" in caplog.text and "PermissionError" in caplog.text
    assert not (tmp_path / "updates" / "pending.json").exists()


def test_missing_helper_file_is_recorded_with_errno(tmp_path, monkeypatch):
    (tmp_path / "ACL.exe").write_bytes(b"MZ")
    message, record = _helper_fails(monkeypatch, tmp_path, FileNotFoundError(2, "No such file or directory"))
    assert message == "The update helper could not start (errno 2: no such file or directory). ACM is still running."
    assert record["error_class"] == "FileNotFoundError" and record["errno"] == 2 and record["winerror"] is None
    assert record["executable_exists"] is True


def test_helper_failure_record_holds_no_paths_or_tokens(tmp_path, monkeypatch):
    secret = "tok" + "en-" + "x" * 12
    monkeypatch.setenv("ACL_UPDATE_TOKEN", secret)
    error = PermissionError(13, "Access is denied", str(tmp_path / "Users" / "someone" / "ACL.exe"))
    _, record = _helper_fails(monkeypatch, tmp_path, error)
    text = json.dumps(record)
    assert secret not in text and "someone" not in text and str(tmp_path) not in text
    assert set(record) == {"from", "to", "result", "reason", "error_class", "winerror", "errno",
                           "strerror", "executable_exists", "shown_inline", "finished_at"}


def test_helper_start_failure_is_not_alerted_a_second_time(tmp_path, monkeypatch):
    """The page already shows the error inline; the last-attempt alert must skip that record."""
    from pathlib import Path
    _, record = _helper_fails(monkeypatch, tmp_path, FileNotFoundError(2, "No such file or directory"))
    assert record["shown_inline"] is True
    html = (Path(ru.__file__).parent / "templates" / "report.html").read_text(encoding="utf-8")
    body = html[html.index("function aclLastAttempt"):]
    assert "a.shown_inline) return;" in body[:300]


# ── ACL-3145: где запущенная копия ─────────────────────────────────────────

def _foreign_exe(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Users" / "anna" / "AppData" / "Local"))  # linux-ok: fake env
    exe = tmp_path / "Users" / "olduser" / "AppData" / "Local" / "Programs" / "ACL" / "versions" / "2026-09-03e" / "ACL.exe"
    exe.parent.mkdir(parents=True)
    exe.write_text("old")
    monkeypatch.setattr(ru.sys, "executable", str(exe))
    return exe


def test_running_copy_is_reported_only_for_the_installed_exe(github, tmp_path, monkeypatch):
    import os
    exe = _foreign_exe(tmp_path, monkeypatch)
    monkeypatch.setattr(ru.sys, "frozen", True, raising=False)
    state = ru.check()
    assert state["available"]
    copy = state["running_copy"]
    assert copy["kind"] == "other_profile"
    assert copy["running"] == os.path.realpath(exe)
    assert copy["own_folder"] == os.path.realpath(tmp_path / "Users" / "anna" / "AppData" / "Local" / "Programs" / "ACL")
    # Не кэшируется: каждый check считает заново, в check.json путей нет.
    assert "running_copy" not in (tmp_path / "updates" / "check.json").read_text(encoding="utf-8")
    assert "olduser" not in (tmp_path / "updates" / "check.json").read_text(encoding="utf-8")

    monkeypatch.setattr(ru.sys, "frozen", False, raising=False)
    assert "running_copy" not in ru.check()


def test_running_copy_is_not_added_when_nothing_is_offered(github, tmp_path, monkeypatch):
    _foreign_exe(tmp_path, monkeypatch)
    monkeypatch.setattr(ru.sys, "frozen", True, raising=False)
    monkeypatch.setattr(ru, "installed_version", lambda: "2026-09-20")
    state = ru.check()
    assert not state["available"]
    assert "running_copy" not in state


def test_check_survives_a_failing_running_copy_probe(github, tmp_path, monkeypatch):
    _foreign_exe(tmp_path, monkeypatch)
    monkeypatch.setattr(ru.sys, "frozen", True, raising=False)

    def broken(*args, **kwargs):
        raise RuntimeError("probe failed")

    monkeypatch.setattr(ru, "classify_running_copy", broken)
    state = ru.check()
    assert state["ok"] and state["available"]
    assert state["candidate"]["version"] == "2026-09-20"
    assert state.get("running_copy") is None
    monkeypatch.setattr(ru, "own_programs_dir", broken)
    assert ru.check()["available"]

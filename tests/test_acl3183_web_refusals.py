"""ACL-3183 (ACL-3098 PR2): в веб-режиме админские маршруты закрыты для сотрудников, машинные — для всех.

Прослойка проверяется напрямую (каждый маршрут таблиц, каждая роль), настоящее приложение — в отдельном
процессе веб-режима (как в `test_acl3098_child_guard.py`) и в этом процессе как десктоп: без переменных
веб-режима ничего не меняется.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from src.web import web_child
from src.web.web_child import (ADMIN_ONLY, ADMIN_ONLY_MESSAGE, UNSCOPED_WEB_MESSAGE, WEB_REFUSED,
                               WEB_REFUSED_MESSAGE, WebChildGuard)

ROOT = Path(__file__).resolve().parents[1]
SECRET = "gw-secret-" + "r" * 32
USER = "user.a@example.com"
GOOD = {"x-acl-gateway": SECRET, "x-acl-web-user": USER}


def _call(path: str, method: str, headers: dict[str, str]) -> tuple[int, dict, list[str]]:
    reached: list[str] = []

    async def inner(scope, receive, send):
        reached.append(scope["path"])
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": b"{\"ok\": true}"})

    guard = WebChildGuard(inner, secret=SECRET, user=USER)
    sent: list[dict] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg):
        sent.append(msg)

    scope = {"type": "http", "method": method, "path": path, "raw_path": path.encode(), "query_string": b"",
             "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()], "scheme": "http",
             "server": ("127.0.0.1", 9401), "client": ("127.0.0.1", 5000), "root_path": "", "http_version": "1.1"}
    asyncio.run(guard(scope, receive, send))
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return status, json.loads(body or b"{}"), reached


def _methods(methods: frozenset[str]) -> list[str]:
    return ["GET", "POST", "PUT", "DELETE"] if "*" in methods else sorted(methods)


ADMIN_CASES = [(p, m) for p, ms in sorted(ADMIN_ONLY.items()) for m in _methods(ms)]
REFUSED_CASES = [(p, m) for p, ms in sorted(WEB_REFUSED.items()) for m in _methods(ms)]
# ACL-3369 retires the legacy global assignment and hold operations for all Web users.
RETIRED_ADMIN_ROUTES = {
    "/api/user-assign/buyer-email", "/api/user-assign/preview", "/api/user-assign/remove",
    "/api/user-assign/send", "/api/buyer-holds/return-any",
}


# ── админские маршруты: каждый, каждая не-админская роль ─────────────────

@pytest.mark.parametrize("path,method", ADMIN_CASES)
@pytest.mark.parametrize("role", [None, "", "buyer", "viewer", "admin2", "admin,buyer", " buyer "])
def test_admin_route_refuses_a_non_admin_web_user(path, method, role):
    headers = dict(GOOD) if role is None else {**GOOD, "x-acl-web-role": role}
    status, body, reached = _call(path, method, headers)
    assert status == 403 and reached == []
    assert body == {"ok": False, "error": ADMIN_ONLY_MESSAGE}


@pytest.mark.parametrize("path,method", ADMIN_CASES)
@pytest.mark.parametrize("role", ["admin", "Admin", " ADMIN "])
def test_admin_route_lets_the_admin_through(path, method, role):
    status, body, reached = _call(path, method, {**GOOD, "x-acl-web-role": role})
    if path in RETIRED_ADMIN_ROUTES:
        assert status == 403 and reached == []
        assert body == {"ok": False, "error": UNSCOPED_WEB_MESSAGE}
    else:
        assert status == 200 and reached == [path]


@pytest.mark.parametrize("path", sorted(p for p, ms in ADMIN_ONLY.items() if "*" not in ms))
def test_reading_an_admin_setting_stays_open_to_a_buyer(path):
    """Только изменение закрыто: страница сотрудника по-прежнему показывает текущие значения."""
    status, body, reached = _call(path, "GET", {**GOOD, "x-acl-web-role": "buyer"})
    if path in RETIRED_ADMIN_ROUTES:
        assert status == 403 and reached == []
        assert body == {"ok": False, "error": UNSCOPED_WEB_MESSAGE}
    else:
        assert status == 200 and reached == [path]


def test_admin_role_does_not_skip_the_gateway_secret():
    """Роль — заголовок шлюза: без секрета её никто не читает, ответ — 403 охраны."""
    path = sorted(ADMIN_ONLY)[0]
    status, body, reached = _call(path, "POST", {"x-acl-web-user": USER, "x-acl-web-role": "admin"})
    assert status == 403 and reached == [] and body == {"error": "gateway required"}


# ── машинные действия: отказ всем, админу тоже ──────────────────────────

@pytest.mark.parametrize("path,method", REFUSED_CASES)
@pytest.mark.parametrize("role", [None, "buyer", "admin"])
def test_machine_level_action_is_refused_in_web_mode_for_everyone(path, method, role):
    headers = dict(GOOD) if role is None else {**GOOD, "x-acl-web-role": role}
    status, body, reached = _call(path, method, headers)
    assert status == 409 and reached == []
    assert body == {"ok": False, "error": WEB_REFUSED_MESSAGE}


@pytest.mark.parametrize("path", ["/acl/update/apply/x", "/acl/update", "/api/run-limits/x", "/api/run-limitsx"])
def test_only_exact_paths_are_refused(path):
    status, _, reached = _call(path, "POST", {**GOOD, "x-acl-web-role": "buyer"})
    assert status == 200 and reached == [path]


def test_ordinary_buyer_routes_are_untouched():
    for path, method in [("/publish-jobs", "POST"), ("/api/operational-scope", "GET"),
                         ("/api/account-pages", "POST"), ("/", "GET")]:
        status, _, reached = _call(path, method, {**GOOD, "x-acl-web-role": "buyer"})
        assert status == 200 and reached == [path], path


@pytest.mark.parametrize("path,method", [
    ("/api/user-assign/local-add", "POST"), ("/warm/settings", "POST"),
    ("/api/page-forms", "GET"), ("/api/page-photos", "GET"), ("/api/form-photo-upload", "POST"),
    ("/multilogin-search", "GET"), ("/rpa-codegen", "POST"),
    ("/rules/run", "POST"), ("/campaign-commands/run", "POST"),
])
@pytest.mark.parametrize("role", ["buyer", "admin"])
def test_unbound_optional_web_operations_never_reach_application(path, method, role):
    status, body, reached = _call(path, method, {**GOOD, "x-acl-web-role": role})
    assert status == 403 and reached == []
    assert body == {"ok": False, "error": UNSCOPED_WEB_MESSAGE}


# ── таблицы совпадают с настоящим приложением ───────────────────────────

def _app_routes():
    from src.web.app import app

    return {(r.path, m) for r in app.routes for m in (getattr(r, "methods", None) or set())}, app


def test_every_listed_route_exists_in_the_dashboard():
    routes, _ = _app_routes()
    for path, methods in {**ADMIN_ONLY, **WEB_REFUSED}.items():
        wanted = {"GET", "POST"} if "*" in methods else set(methods)
        assert any((path, m) in routes for m in wanted), f"{path} is not a dashboard route any more"


# Признаки кода, который пишет настройки машины/команды или трогает общую установку.
MACHINE_MARKERS = ("update_machine_env", "machine_paths", "run_limits", "team_library_connect", "acl_update",
                   "release_updates", "_user_assign_guard", "mlx_slots", "save_token", "sign_in")
# Маршрут с признаком, но открытый сотруднику, — только с причиной.
REVIEWED_OPEN = {
    "/warm/settings": "writes connection_settings.json in the user's own config dir, not machine settings",
    "/api/my-drive/connect": "ACL-3521: starts the person's own read-only Google Drive sign-in, saved in their own folder",
}


def test_every_mutating_route_that_writes_machine_settings_is_classified():
    """Новый маршрут, меняющий настройки машины, не проскочит молча: его надо внести в таблицу или сюда."""
    _, app = _app_routes()
    unclassified = []
    for r in app.routes:
        methods = (getattr(r, "methods", None) or set()) - {"GET", "HEAD"}
        endpoint = getattr(r, "endpoint", None)
        if not methods or endpoint is None:
            continue
        try:
            source = inspect.getsource(endpoint)
        except (OSError, TypeError):
            continue
        if not any(m in source for m in MACHINE_MARKERS):
            continue
        if r.path in ADMIN_ONLY or r.path in WEB_REFUSED or r.path in REVIEWED_OPEN:
            continue
        unclassified.append(r.path)
    assert unclassified == []


# ── вход Google с браузером на ПК (M8) ──────────────────────────────────

class _FlowMustNotRun:
    @staticmethod
    def from_client_secrets_file(*a, **k):
        raise AssertionError("browser sign-in started in web mode")


class _FakeFlow:
    started: list[int] = []

    @classmethod
    def from_client_secrets_file(cls, *a, **k):
        return cls()

    def run_local_server(self, **k):
        _FakeFlow.started.append(1)
        raise RuntimeError("stop here")


def test_sheet_sign_in_opens_no_browser_in_web_mode(monkeypatch, tmp_path):
    pytest.importorskip("google_auth_oauthlib")
    import google_auth_oauthlib.flow as gflow

    from src.analysis_agent import gsheet_accounts

    client = tmp_path / "client.json"
    client.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(gflow, "InstalledAppFlow", _FlowMustNotRun)
    monkeypatch.setenv("ACL_WEB_USER", USER)
    assert gsheet_accounts._build_sheets_service_oauth(str(client), str(tmp_path / "token.json")) is None


def test_sheet_sign_in_still_opens_the_browser_on_the_desktop(monkeypatch, tmp_path):
    pytest.importorskip("google_auth_oauthlib")
    import google_auth_oauthlib.flow as gflow

    from src.analysis_agent import gsheet_accounts

    client = tmp_path / "client.json"
    client.write_text("{}", encoding="utf-8")
    _FakeFlow.started.clear()
    monkeypatch.setattr(gflow, "InstalledAppFlow", _FakeFlow)
    monkeypatch.delenv("ACL_WEB_USER", raising=False)
    with pytest.raises(RuntimeError, match="stop here"):
        gsheet_accounts._build_sheets_service_oauth(str(client), str(tmp_path / "token.json"))
    assert _FakeFlow.started == [1]


def test_telemetry_sign_in_opens_no_browser_in_web_mode(monkeypatch, tmp_path):
    pytest.importorskip("google_auth_oauthlib")
    import google_auth_oauthlib.flow as gflow

    from src.fb_ads_rpa import telemetry_sync

    monkeypatch.setattr(gflow, "InstalledAppFlow", _FlowMustNotRun)
    monkeypatch.setattr(telemetry_sync, "_local", lambda name: tmp_path / name)
    monkeypatch.setenv("ACL_WEB_USER", USER)
    with pytest.raises(RuntimeError, match="not available in web mode"):
        telemetry_sync._service_oauth("sheet-id")


def test_telemetry_sign_in_still_opens_the_browser_on_the_desktop(monkeypatch, tmp_path):
    pytest.importorskip("google_auth_oauthlib")
    import google_auth_oauthlib.flow as gflow

    from src.fb_ads_rpa import telemetry_sync

    client = tmp_path / "client.json"
    client.write_text("{}", encoding="utf-8")
    _FakeFlow.started.clear()
    monkeypatch.setattr(gflow, "InstalledAppFlow", _FakeFlow)
    monkeypatch.setattr(telemetry_sync, "_local", lambda name: tmp_path / name)
    monkeypatch.setattr(telemetry_sync, "_oauth_client_path", lambda: str(client))
    monkeypatch.delenv("ACL_WEB_USER", raising=False)
    with pytest.raises(RuntimeError, match="stop here"):
        telemetry_sync._service_oauth("sheet-id")
    assert _FakeFlow.started == [1]


def test_page_keeps_quiet_when_a_buyer_may_not_repair_multilogin_slots():
    page = (ROOT / "src" / "web" / "templates" / "report.html").read_text(encoding="utf-8")
    start = page.index("fetch('/multilogin-slots-repair'")
    assert "r.status === 403 ? null" in page[start:start + 400]


# ── десктоп: без переменных веб-режима всё как было ──────────────────────

async def _desktop(method: str, path: str, **kw) -> httpx.Response:
    from src.web.app import app

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        return await client.request(method, path, **kw)


def test_desktop_admin_routes_answer_as_before_without_any_role():
    assert web_child.SECRET_ENV not in os.environ and not web_child.web_user()
    headers = {"Origin": "http://127.0.0.1", "Sec-Fetch-Site": "same-origin", "content-type": "application/json"}
    for path in ("/api/run-limits", "/api/machine-paths"):
        res = asyncio.run(_desktop("POST", path, content=b"not json", headers=headers))
        assert res.status_code == 400 and res.json()["error"] == "Invalid JSON body", path
    res = asyncio.run(_desktop("GET", "/api/run-limits"))
    assert res.status_code == 200 and res.json()["ok"] is True


# ── веб-режим в настоящем приложении (отдельный процесс) ────────────────

CHILD_SCRIPT = r"""
import asyncio, json, os, sys
import httpx
sys.path.insert(0, os.getcwd())
from src.web.app import app

async def req(method, path, role, **kw):
    headers = {"x-acl-gateway": os.environ["T_SECRET"], "x-acl-web-user": os.environ["T_USER"],
               "Origin": "http://127.0.0.1:9401", "Sec-Fetch-Site": "same-origin",
               "content-type": "application/json"}
    if role is not None:
        headers["x-acl-web-role"] = role
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:9401") as c:
        r = await c.request(method, path, headers=headers, **kw)
        try:
            body = r.json()
        except Exception:
            body = None
        return [r.status_code, body]

cases = {
    "buyer_run_limits": ("POST", "/api/run-limits", "buyer"),
    "norole_machine_paths": ("POST", "/api/machine-paths", None),
    "admin_run_limits": ("POST", "/api/run-limits", "admin"),
    "buyer_read_run_limits": ("GET", "/api/run-limits", "buyer"),
    "admin_update_check": ("GET", "/acl/update/check", "admin"),
    "admin_update_apply": ("POST", "/acl/update/apply", "admin"),
    "buyer_sign_in": ("POST", "/api/connections/sign-in", "buyer"),
}
async def main():
    return {k: await req(m, p, role, content=b"not json") for k, (m, p, role) in cases.items()}
print("RESULT " + json.dumps(asyncio.run(main())))
"""


def test_real_dashboard_in_web_mode_refuses_by_role(tmp_path):
    lad = tmp_path / "LocalAppData"  # linux-ok: temp LOCALAPPDATA, same on Linux
    lad.mkdir()
    child_dir = tmp_path / "web" / "users" / "0123456789abcdef"
    child_dir.mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ACL_WEB_", "ACL_SLOT_"))}
    env.update({"ACL_CONFIG_DIR": str(child_dir), "LOCALAPPDATA": str(lad), "ACL_WEB_CHILD_SECRET": SECRET,  # linux-ok: temp LOCALAPPDATA, same on Linux
                "ACL_WEB_USER": USER, "T_SECRET": SECRET, "T_USER": USER, "PYTHONIOENCODING": "utf-8",
                "ACL_SHARED_ENV": str(tmp_path / "web" / "shared" / ".env")})
    proc = subprocess.run([sys.executable, "-c", CHILD_SCRIPT], cwd=str(ROOT), env=env, capture_output=True,
                          text=True, encoding="utf-8", timeout=240)
    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT ")), None)
    assert line, proc.stdout[-2000:] + proc.stderr[-4000:]
    st = json.loads(line[len("RESULT "):])
    refused_admin = [403, {"ok": False, "error": ADMIN_ONLY_MESSAGE}]
    refused_web = [409, {"ok": False, "error": WEB_REFUSED_MESSAGE}]
    assert st["buyer_run_limits"] == refused_admin
    assert st["norole_machine_paths"] == refused_admin
    assert st["admin_run_limits"][0] == 400 and st["admin_run_limits"][1]["error"] == "Invalid JSON body"
    assert st["buyer_read_run_limits"][0] == 200
    assert st["admin_update_check"] == refused_web
    assert st["admin_update_apply"] == refused_web
    assert st["buyer_sign_in"] == refused_web
    assert not (lad / "ACL").exists()

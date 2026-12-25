"""ACL-3098: охрана ребёнка веб-режима и неизменность десктопа.

Десктоп проверяется в этом процессе (переменных веб-режима нет). Веб-режим включается только
при импорте `src.web.app` с `ACL_WEB_CHILD_SECRET`, поэтому он проверяется в отдельном процессе
с временными ACL_CONFIG_DIR и LOCALAPPDATA.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
SECRET = "gw-secret-" + "q" * 32
USER = "user.a@example.com"


async def _request(app, method: str, path: str, **kwargs) -> httpx.Response:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        return await client.request(method, path, **kwargs)


# ── десктоп: без переменных веб-режима всё как было ──────────────────────

def test_desktop_has_no_guard_and_boundary_is_outermost():
    assert "ACL_WEB_CHILD_SECRET" not in os.environ
    from src.web import web_child
    from src.web.app import app

    kinds = [m.cls.__name__ for m in app.user_middleware]
    assert "WebChildGuard" not in kinds
    assert kinds == ["BaseHTTPMiddleware", "RequestBodyLimit"]
    assert web_child.install(type("A", (), {"add_middleware": lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("must not install"))})()) is False


def test_desktop_requests_need_no_gateway_header():
    from src.web.app import app

    ok = asyncio.run(_request(app, "GET", "/favicon.ico"))
    assert ok.status_code == 200
    bad_host = asyncio.run(_request(app, "GET", "/favicon.ico", headers={"Host": "attacker.example"}))
    assert bad_host.status_code == 400 and bad_host.json()["error"] == "Local dashboard host required"
    health = asyncio.run(_request(app, "GET", "/health"))
    assert health.status_code == 200 and health.json()["app"] == "ACL"


# ── веб-режим: отдельный процесс ────────────────────────────────────────

CHILD_SCRIPT = r"""
import asyncio, json, os, sys
import httpx
sys.path.insert(0, os.getcwd())
secret_seen_before = os.environ.get("ACL_WEB_CHILD_SECRET") is not None
from src.web.app import app
out = {"secret_seen_before": secret_seen_before,
       "secret_left_in_env": "ACL_WEB_CHILD_SECRET" in os.environ,
       "middleware": [m.cls.__name__ for m in app.user_middleware]}

async def req(method, path, headers=None, **kw):
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:9401") as c:
        r = await c.request(method, path, headers=headers or {}, **kw)
        return r.status_code

S, U = os.environ["T_SECRET"], os.environ["T_USER"]
good = {"x-acl-gateway": S, "x-acl-web-user": U, "x-acl-web-role": "buyer"}
cases = {
    "root_no_header": req("GET", "/"),
    "api_no_header": req("GET", "/api/jobs"),
    "health_no_header": req("GET", "/health"),
    "wrong_secret": req("GET", "/favicon.ico", {"x-acl-gateway": S[:-1] + "x", "x-acl-web-user": U}),
    "prefix_secret": req("GET", "/favicon.ico", {"x-acl-gateway": S[:10], "x-acl-web-user": U}),
    "other_user": req("GET", "/favicon.ico", {"x-acl-gateway": S, "x-acl-web-user": "user.b@example.com"}),
    "no_user": req("GET", "/favicon.ico", {"x-acl-gateway": S}),
    "good": req("GET", "/favicon.ico", good),
    "good_user_case": req("GET", "/favicon.ico", {**good, "x-acl-web-user": U.upper()}),
    "bad_host_no_secret": req("GET", "/favicon.ico", {"Host": "attacker.example"}),
    "bad_host_with_secret": req("GET", "/favicon.ico", {**good, "Host": "attacker.example"}),
    "post_no_header": req("POST", "/publish-jobs", data={}),
}
async def main():
    return {k: await v for k, v in cases.items()}
out["status"] = asyncio.run(main())
from config import paths
out["runtime"] = str(paths.get_runtime_workspace())
out["map"] = paths.get_ad_account_map_path()
out["env_files"] = paths.get_env_files()
from src.analysis_agent.account_refresh import auto_refresh_enabled
out["auto_refresh"] = auto_refresh_enabled(9090)
print("RESULT " + json.dumps(out))
"""


def run_child(tmp_path: Path, **extra) -> dict:
    lad = tmp_path / "LocalAppData"  # linux-ok: temp LOCALAPPDATA, same on Linux
    lad.mkdir(exist_ok=True)
    child_dir = tmp_path / "web" / "users" / "0123456789abcdef"
    child_dir.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ACL_WEB_", "ACL_SLOT_"))}
    env.update({"ACL_CONFIG_DIR": str(child_dir), "LOCALAPPDATA": str(lad), "ACL_WEB_CHILD_SECRET": SECRET,  # linux-ok: temp LOCALAPPDATA, same on Linux
                "ACL_WEB_USER": USER, "T_SECRET": SECRET, "T_USER": USER, "PYTHONIOENCODING": "utf-8",
                "META_AD_ACCOUNT_MAP_PATH": str(tmp_path / "team_map.csv"), "ACL_AUTO_REFRESH": "1",
                "ACL_SHARED_ENV": str(tmp_path / "web" / "shared" / ".env"), **extra})
    proc = subprocess.run([sys.executable, "-c", CHILD_SCRIPT], cwd=str(ROOT), env=env, capture_output=True,
                          text=True, encoding="utf-8", timeout=240)
    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT ")), None)
    assert line, proc.stdout[-2000:] + proc.stderr[-4000:]
    out = json.loads(line[len("RESULT "):])
    out["child_dir"] = str(child_dir)
    out["lad"] = lad
    return out


def test_web_child_guard(tmp_path):
    out = run_child(tmp_path)
    st = out["status"]
    # m12: секрет прочитан и убран из окружения
    assert out["secret_seen_before"] is True and out["secret_left_in_env"] is False
    # M5: охрана — самая внешняя прослойка
    assert out["middleware"][0] == "WebChildGuard"
    assert st["root_no_header"] == 403 and st["api_no_header"] == 403 and st["post_no_header"] == 403
    assert st["health_no_header"] == 200
    assert st["wrong_secret"] == 403 and st["prefix_secret"] == 403
    assert st["other_user"] == 403 and st["no_user"] == 403
    assert st["good"] == 200 and st["good_user_case"] == 200
    assert st["bad_host_no_secret"] == 403            # 403 охраны, а не 400 проверки Host
    assert st["bad_host_with_secret"] == 400          # проверка Host дальше работает как раньше
    # M7: своё рабочее место, своя карта (не общий путь из .env), без автообновления кабинетов
    assert Path(out["runtime"]) == Path(out["child_dir"]) / "runtime"
    assert Path(out["map"]) == Path(out["child_dir"]) / "ad_account_map.csv"
    assert out["auto_refresh"] is False
    # Ничего не создано в «настоящей» папке ACL
    assert not (out["lad"] / "ACL").exists()


def test_web_child_env_load_order_and_no_repo_env(tmp_path):
    shared = tmp_path / "web" / "shared"
    shared.mkdir(parents=True)
    (shared / ".env").write_text("A=shared\n", encoding="utf-8")
    out = run_child(tmp_path)
    assert out["env_files"] == [str(shared / ".env")]
    own = Path(out["child_dir"]) / ".env"
    own.write_text("A=own\n", encoding="utf-8")
    out = run_child(tmp_path)
    assert out["env_files"] == [str(own), str(shared / ".env")]
    (shared / ".env").unlink()
    own.unlink()
    out = run_child(tmp_path)
    assert out["env_files"] == []                     # .env checkout в веб-режиме не читается


def test_desktop_env_files_unchanged(tmp_path, monkeypatch):
    from config import paths

    monkeypatch.delenv("ACL_WEB_USER", raising=False)
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("ACL_SHARED_ENV", str(tmp_path / "shared.env"))
    (tmp_path / "shared.env").write_text("A=1\n", encoding="utf-8")
    repo_env = Path(paths.get_repo_env_path())
    expected_without_local = [str(repo_env)] if repo_env.exists() else []
    assert paths.get_env_files() == expected_without_local
    (tmp_path / ".env").write_text("A=2\n", encoding="utf-8")
    assert paths.get_env_files() == [str(tmp_path / ".env")]
    monkeypatch.setenv("META_AD_ACCOUNT_MAP_PATH", str(tmp_path / "x.csv"))
    assert paths.get_ad_account_map_path() == str(tmp_path / "x.csv")
    assert paths.get_runtime_workspace() == paths.PROJECT_ROOT


def test_web_mode_without_secret_refuses_everything_but_health(monkeypatch):
    """A workspace started in web mode without its secret is a broken start, not a desktop: no open port."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.web import web_child

    monkeypatch.delenv(web_child.SECRET_ENV, raising=False)
    monkeypatch.setenv(web_child.USER_ENV, "user.a@example.com")
    app = FastAPI()

    @app.get("/health")
    def health():
        return {"ok": True}

    @app.get("/api/jobs")
    def jobs():
        return {"jobs": []}

    assert web_child.install(app) is True
    client = TestClient(app)
    assert client.get("/health").status_code == 200
    assert client.get("/api/jobs").status_code == 403
    assert client.get("/api/jobs", headers={"x-acl-gateway": "", "x-acl-web-user": "user.a@example.com"}
                      ).status_code == 403


@pytest.mark.parametrize("path", ["/health/x", "/health/../x", "//health", "/health/", "/healthz", "/Health"])
def test_only_exact_health_is_open_without_the_secret(path):
    """M29 (R1210K): a prefix match on /health would open the whole child to any local process."""
    from src.web.web_child import WebChildGuard

    reached = []

    async def inner(scope, receive, send):
        reached.append(scope["path"])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    guard = WebChildGuard(inner, secret="s" * 40, user="user.a@example.com")

    def call(p):
        sent = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(msg):
            sent.append(msg)

        scope = {"type": "http", "method": "GET", "path": p, "raw_path": p.encode(), "query_string": b"",
                 "headers": [], "scheme": "http", "server": ("127.0.0.1", 9401), "client": ("127.0.0.1", 5000),
                 "root_path": "", "http_version": "1.1"}
        asyncio.run(guard(scope, receive, send))
        return sent[0]["status"]

    assert call(path) == 403 and reached == []
    assert call("/health") == 200 and reached == ["/health"]

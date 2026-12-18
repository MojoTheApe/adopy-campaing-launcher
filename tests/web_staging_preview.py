"""Run the real Web gateway and dashboard against isolated, synthetic data.

This is a local inspection harness. It never enables synthetic authentication
in the shipped application and intentionally refuses browser writes.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import date, timedelta
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import time


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def checkout_identity() -> dict[str, str]:
    """Report a clean, exact checkout as a staging build, never a release tag."""
    def git(*args: str) -> str:
        return subprocess.check_output(["git", "-C", str(ROOT), *args], text=True).strip()

    if Path(git("rev-parse", "--show-toplevel")).resolve() != ROOT:
        raise RuntimeError("Run from the dedicated staging checkout")
    if git("status", "--porcelain", "--untracked-files=all"):
        raise RuntimeError("The staging checkout must be clean")
    sha = git("rev-parse", "HEAD")
    tree = git("rev-parse", "HEAD^{tree}")
    return {"sha": sha, "short": sha[:12], "tag": f"staging-{sha[:12]}", "tree": tree}


def isolate(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=False)
    user = root / "workspace"
    for path in (user, root / "shared", root / "home", root / "local", root / "appdata", root / "tmp"):
        path.mkdir()
    (root / "shared" / ".env").write_text("# Synthetic staging only\n", encoding="utf-8")
    inherited = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "OS", "NUMBER_OF_PROCESSORS"}
    saved = {name: value for name, value in os.environ.items() if name.upper() in inherited}
    os.environ.clear()
    os.environ.update(saved)
    os.environ.update({
        "ACL_CONFIG_DIR": str(user), "ACL_WEB_USER": "buyer@example.com",
        "ACL_WEB_CHILD_SECRET": secrets.token_urlsafe(32),
        "ACL_SHARED_ENV": str(root / "shared" / ".env"), "ACL_AUTO_REFRESH": "0",
        "ACL_EVENT_LOG": "0", "ACL_SENTRY_DSN": "", "ACL_LIBRARY_TOKEN": "",
        "ACL_LIBRARY_REPO": "", "ACL_LIBRARY_BRANCH": "", "BI_MYSQL_PASSWORD": "",
        "BI_ARCHIVE_PATH": str(user / "archive.sqlite3"), "BI_STATS_ALL_CMS": "1",
        "MY_CM_NAME": "Test Manager", "FB_RPA_PROXY_GATE": "0",
        "HOME": str(root / "home"), "USERPROFILE": str(root / "home"),
        "LOCALAPPDATA": str(root / "local"), "APPDATA": str(root / "appdata"),
        "PROGRAMDATA": str(root / "local"),
        "TMP": str(root / "tmp"), "TEMP": str(root / "tmp"),
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    return user


def deny_outbound() -> None:
    # ASGI transport needs no network. All Python socket connects, DNS lookups
    # and child processes are prohibited in this read-only inspection harness.
    def denied(*args, **kwargs):
        raise OSError("Network and subprocess work is disabled in synthetic Web preview")

    socket.socket.connect = denied
    socket.socket.connect_ex = denied
    getaddrinfo = socket.getaddrinfo

    def numeric_loopback(host, *args, **kwargs):
        if host != "127.0.0.1":
            return denied()
        return getaddrinfo(host, *args, **kwargs)

    socket.getaddrinfo = numeric_loopback
    subprocess.Popen = denied


def restrict_filesystem(root: Path, tracked: set[Path]) -> None:
    # Guard Python file IO as well as redirecting the application's known data
    # roots. Code and the isolated Python environment may be read, never written.
    readonly = (Path(sys.prefix).resolve(), Path(sys.base_prefix).resolve())
    source_paths = {ROOT}
    for path in tracked:
        source_paths.add(path)
        source_paths.update(parent for parent in path.parents if parent == ROOT or ROOT in parent.parents)
    safe = root.resolve()

    def check(value, *, writing=False):
        if value is None or isinstance(value, int):
            return
        path = Path(os.fsdecode(value)).resolve()
        allowed = (safe,) if writing else (safe, *readonly)
        if not any(path == base or base in path.parents for base in allowed) and (writing or path not in source_paths):
            raise PermissionError("Synthetic preview filesystem boundary")

    def audit(event, args):
        if event == "open":
            path, mode, flags = args
            writing = bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND))
            check(path, writing=writing)
        elif event in ("os.listdir", "os.scandir"):
            check(args[0])
        elif event in ("os.mkdir", "os.remove", "os.rmdir", "os.chmod", "os.utime"):
            check(args[0], writing=True)
            if len(args) > 2 and isinstance(args[-1], int) and args[-1] not in (-1, 0):
                raise PermissionError("Synthetic preview does not allow directory descriptors")
        elif event in ("os.rename", "os.link", "os.symlink"):
            check(args[0], writing=True)
            check(args[1], writing=True)
        elif event == "sqlite3.connect" and args[0] != ":memory:":
            check(args[0], writing=True)

    sys.addaudithook(audit)


def create_preview(root: Path, identity: dict[str, str], port: int, tracked: set[Path]):
    user = isolate(root)
    deny_outbound()
    restrict_filesystem(root, tracked)
    from config import paths
    paths.get_real_local_appdata = lambda: str(root / "local")
    paths._bi_cm_map_sources = lambda: []
    from src.fb_ads_rpa import profile_lease
    profile_lease._lease_root = lambda: root / "leases"
    from src.fb_api import account_blocks
    account_blocks._PATH_OVERRIDE = user / "account_holds.json"
    from src.analysis_agent import account_refresh_machine, account_refresh_state
    machine_root = root / "machine-coordination"
    account_refresh_machine.default_root = lambda: machine_root
    account_refresh_state.machine_root = lambda: machine_root
    from src.fb_ads_rpa import run_telemetry
    run_telemetry.TELEMETRY_PATH = user / "rpa_telemetry.jsonl"
    from src.analysis_agent import gsheet_accounts, morning_service
    gsheet_accounts.fetch_account_rows = lambda *args, **kwargs: []
    morning_service.fetch_account_rows = lambda *args, **kwargs: []
    morning_service._fallback_accounts_from_csv = lambda *args, **kwargs: []
    import httpx
    from fastapi import Request
    from starlette.responses import JSONResponse
    from src.analysis_agent import bi_archive, bi_stats
    from tests.test_acl3094_stats_without_workbook import _raw
    from tests.test_acl3098_gateway_trust import AUD, TEAM, KEY_A, claims, FakeJwks, FakeHub, FakeChildren
    from src.web_gateway.app import create_app
    from src.web_gateway.config import GatewayConfig
    from src.web_gateway.hub_identity import HubSessions
    from src.web_gateway.trust import JwksCache
    from src.web_gateway.children import Child

    # Three fictional stats days through the real archive reader, no BI login.
    (Path(paths.get_bi_cm_map_path())).write_text(
        json.dumps({"codes": {"1106": "Test Manager"}}), encoding="utf-8")
    bi_archive.ingest_bi_window(bi_stats.normalize(_raw([
        date.today() - timedelta(days=days) for days in (1, 2, 3)
    ])))
    database = user / "archive.sqlite3"
    backup = root / "archive-backup.sqlite3"
    shutil.copyfile(database, backup)
    digest = hashlib.sha256(backup.read_bytes()).hexdigest()
    # Change the synthetic database, then restore the verified prior bytes.
    bi_archive.ingest_bi_window(bi_stats.normalize(_raw([date.today()])))
    assert len(bi_archive.read_archive()) == 4
    assert hashlib.sha256(database.read_bytes()).hexdigest() != digest
    restored = user / "archive-restored.sqlite3"
    shutil.copyfile(backup, restored)
    os.replace(restored, database)
    assert hashlib.sha256(database.read_bytes()).hexdigest() == digest
    assert len(bi_archive.read_archive()) == 3

    child_secret = os.environ["ACL_WEB_CHILD_SECRET"]
    from src.web import acl_update
    acl_update.installed = lambda: {key: identity[key] for key in ("sha", "short", "tag")}
    acl_update.release_badge = lambda: {"channel": "source", "known": False,
        "text": "SYNTHETIC read-only preview", "tooltip": "No real accounts or writes"}
    from src.web.app import app as dashboard

    class ChildFixture(FakeChildren):
        def ensure(self, email, key, fresh):
            if email != "buyer@example.com":
                raise ValueError("Unknown synthetic preview identity")
            return Child(email=email, config_dir=user, port=port + 1, secret=child_secret)

    cfg = GatewayConfig(web_root=root, public_host=f"127.0.0.1:{port}", team_domain=TEAM,
                        aud=AUD, allowed_email_domains=("example.com",), hub_url="https://hub.invalid")
    gateway = create_app(cfg, jwks=JwksCache(TEAM, fetch=FakeJwks()),
                         hub=HubSessions(cfg.hub_url, post=FakeHub()), children=ChildFixture(),
                         version=identity["tag"], client_factory=lambda: httpx.AsyncClient(
                             transport=httpx.ASGITransport(app=dashboard)))

    static_root = ROOT / "src" / "web" / "static"
    static_paths = {"/static/" + file.relative_to(static_root).as_posix()
                    for file in tracked if static_root in file.parents}
    @gateway.middleware("http")
    async def synthetic_boundary(request: Request, call_next):
        if request.headers.get("host") != cfg.public_host:
            return JSONResponse({"error": "Loopback preview only"}, status_code=400)
        if request.method not in {"GET", "HEAD"}:
            return JSONResponse({"error": "Synthetic preview is read-only"}, status_code=405)
        path = request.url.path
        if (request.scope.get("raw_path") != path.encode("utf-8")
                or path not in {"/", "/health", "/report/status", "/favicon.ico"} | static_paths):
            return JSONResponse({"error": "Route unavailable in synthetic preview"}, status_code=404)
        header = KEY_A.sign(claims(email="buyer@example.com"))
        request.scope["headers"] = [(k, v) for k, v in request.scope["headers"]
                                    if k.lower() not in (b"cf-access-jwt-assertion", b"cookie")]
        request.scope["headers"].append((b"cf-access-jwt-assertion", header.encode()))
        response = await call_next(request)
        # No remote browser assets or frames either; retain local inline UI.
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; connect-src 'self'; frame-src 'none'; form-action 'self'")
        return response

    return gateway, digest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path, help="An unused synthetic data directory")
    parser.add_argument("--port", type=int, default=19400)
    parser.add_argument("--check-only", action="store_true", help="Run offline boundary checks without listening")
    args = parser.parse_args()
    if not 19000 <= args.port <= 19999:
        parser.error("Choose a dedicated preview port from 19000 to 19999")
    identity = checkout_identity()
    tracked = {ROOT / name for name in subprocess.check_output(
        ["git", "-C", str(ROOT), "ls-files", "-z"]).decode("utf-8").split("\0") if name}
    import uvicorn
    # On Windows the event loop creates an internal socketpair; initialize it
    # before installing the external-connect guard.
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        app, digest = create_preview(args.root.resolve(), identity, args.port, tracked)
        print(json.dumps({"address": f"http://127.0.0.1:{args.port}", "staging_identity": identity,
                          "synthetic_restore_sha256": digest}), flush=True)
        if args.check_only:
            import httpx

            async def smoke():
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url=f"http://127.0.0.1:{args.port}") as client:
                    health = await client.get("/health")
                    assert health.status_code == 200 and health.json()["version"] == identity["tag"]
                    assert (await client.get("/account-refresh/state")).status_code == 404
                    assert (await client.get("/static/%2e%2e/account-refresh/state")).status_code == 404
                    assert (await client.get("/static/%5c..%5caccount-refresh/state")).status_code == 404

                    async def raw_traversal(scope, receive, send):
                        scope = dict(scope, path="/static/../account-refresh/state",
                                     raw_path=b"/static/../account-refresh/state")
                        await app(scope, receive, send)

                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=raw_traversal),
                                                 base_url=f"http://127.0.0.1:{args.port}") as direct:
                        assert (await direct.get("/")).status_code == 404
                    assert (await client.post("/api/user-accounts/sync")).status_code == 405
                    assert (await client.get("/", headers={"Host": "remote.invalid"})).status_code == 400
                    for _ in range(30):
                        page = await client.get("/")
                        if page.status_code == 200 and identity["tag"] in page.text:
                            assert "SYNTHETIC read-only preview" in page.text
                            assert "Test Manager" in page.text
                            return
                        await asyncio.sleep(1)
                    raise RuntimeError("Synthetic dashboard did not render")

            loop.run_until_complete(smoke())
            print("Offline preview smoke passed", flush=True)
        else:
            server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=args.port, access_log=False))
            loop.run_until_complete(server.serve())
    finally:
        loop.close()


if __name__ == "__main__":
    main()

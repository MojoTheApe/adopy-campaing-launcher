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


def create_preview(root: Path, identity: dict[str, str], port: int):
    user = isolate(root)
    deny_outbound()
    from config import paths
    paths.get_real_local_appdata = lambda: str(root / "local")
    paths._bi_cm_map_sources = lambda: []
    from src.fb_ads_rpa import profile_lease
    profile_lease._lease_root = lambda: root / "leases"
    from src.fb_api import account_blocks
    account_blocks._PATH_OVERRIDE = user / "account_holds.json"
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
    # Prove restoration of the synthetic local archive bytes before serving.
    restored = user / "archive-restored.sqlite3"
    shutil.copyfile(backup, restored)
    os.replace(restored, database)
    assert hashlib.sha256(database.read_bytes()).hexdigest() == digest
    assert len(bi_archive.read_archive()) == 3

    child_secret = os.environ["ACL_WEB_CHILD_SECRET"]
    from src.web import acl_update
    acl_update.installed = lambda: {key: identity[key] for key in ("sha", "short", "tag")}
    acl_update.release_badge = lambda: {"channel": "release"}
    from src.web.app import app as dashboard

    class ChildFixture(FakeChildren):
        def ensure(self, email, key, fresh):
            if email != "buyer@example.com":
                raise ValueError("Unknown synthetic preview identity")
            return Child(email=email, config_dir=user, port=9401, secret=child_secret)

    cfg = GatewayConfig(web_root=root, public_host=f"127.0.0.1:{port}", team_domain=TEAM,
                        aud=AUD, allowed_email_domains=("example.com",), hub_url="https://hub.invalid")
    gateway = create_app(cfg, jwks=JwksCache(TEAM, fetch=FakeJwks()),
                         hub=HubSessions(cfg.hub_url, post=FakeHub()), children=ChildFixture(),
                         version=identity["tag"], client_factory=lambda: httpx.AsyncClient(
                             transport=httpx.ASGITransport(app=dashboard)))

    @gateway.middleware("http")
    async def synthetic_boundary(request: Request, call_next):
        if request.headers.get("host") != cfg.public_host:
            return JSONResponse({"error": "Loopback preview only"}, status_code=400)
        if request.method not in {"GET", "HEAD"}:
            return JSONResponse({"error": "Synthetic preview is read-only"}, status_code=405)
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
    args = parser.parse_args()
    if not 19000 <= args.port <= 19999:
        parser.error("Choose a dedicated preview port from 19000 to 19999")
    identity = checkout_identity()
    import uvicorn
    # On Windows the event loop creates an internal socketpair; initialize it
    # before installing the external-connect guard.
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        app, digest = create_preview(args.root.resolve(), identity, args.port)
        print(json.dumps({"address": f"http://127.0.0.1:{args.port}", "staging_identity": identity,
                          "synthetic_restore_sha256": digest}), flush=True)
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=args.port, access_log=False))
        loop.run_until_complete(server.serve())
    finally:
        loop.close()


if __name__ == "__main__":
    main()

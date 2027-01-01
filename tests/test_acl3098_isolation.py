"""ACL-3098: два сотрудника разом — данные, ключ Hub и повторы не смешиваются.

Шлюз настоящий (`create_app`), JWT подписан локальным ключом, Hub подставной. Два «ребёнка» —
отдельные ASGI-приложения со своим хранилищем черновиков и истории; запрос попадает к тому, чей
порт поставил шлюз в Host.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from src.web_gateway.app import create_app
from src.web_gateway.children import Child
from src.web_gateway.config import GatewayConfig
from src.web_gateway.hub_identity import HubSessions
from src.web_gateway.trust import JwksCache
from tests.test_acl3098_gateway_trust import AUD, KEY_A, PUBLIC, TEAM, FakeJwks, claims

PORTS = {"user.a@example.com": 9401, "user.b@example.com": 9402}


def workspace(email: str) -> FastAPI:
    """Ребёнок одного сотрудника: черновик, выбранный байер и история публикаций — только его."""
    app = FastAPI()
    app.state.data = {"draft": None, "buyer": None, "history": []}
    app.state.posts = 0

    @app.post("/api/draft")
    async def save_draft(request: Request):
        app.state.posts += 1
        body = await request.json()
        app.state.data["draft"] = body.get("draft")
        app.state.data["buyer"] = body.get("buyer")
        app.state.data["history"].append(body.get("draft"))
        return {"ok": True, "user": request.headers["x-acl-web-user"]}

    @app.post("/api/fail")
    async def fail():
        app.state.posts += 1
        return JSONResponse({"ok": False}, status_code=500)

    @app.get("/api/state")
    async def state(request: Request):
        return {"user": request.headers["x-acl-web-user"], **app.state.data}

    return app


class Router:
    """ASGI: запрос уходит ребёнку по порту в Host (его ставит шлюз)."""

    def __init__(self) -> None:
        self.apps = {port: workspace(email) for email, port in PORTS.items()}

    async def __call__(self, scope, receive, send):
        host = dict(scope["headers"]).get(b"host", b"").decode()
        await self.apps[int(host.rsplit(":", 1)[1])](scope, receive, send)


class Children:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def ensure(self, email, key, fresh):
        self.calls.append((email, key, fresh))
        return Child(email=email, config_dir=Path("unused"), port=PORTS[email], secret="s-" + email)

    def get(self, email):
        return None

    def mark_unreachable(self, email, *, connect_failed=True, expected_proc=None):
        pass

    def mark_reachable(self, email, *, expected_proc=None):
        pass


class Hub:
    def __init__(self) -> None:
        self.n = 0

    def __call__(self, url, body):
        self.n += 1
        import base64

        email = json.loads(base64.urlsafe_b64decode(body["cf_access_jwt"].split(".")[1] + "=="))["email"]
        return 200, {"key": f"{email}.{self.n}.{'f' * 64}", "email": email, "role": "buyer",
                     "expires_at": "2099-01-01T00:00:00Z"}


@pytest.fixture()
def two(tmp_path):
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared" / ".env").write_text("X=1\n", encoding="utf-8")
    cfg = GatewayConfig(web_root=tmp_path, public_host=PUBLIC, team_domain=TEAM, aud=AUD,
                        allowed_email_domains=("example.com",), hub_url="https://hub.invalid")
    router, kids, hub = Router(), Children(), Hub()
    clock = {"t": time.time()}
    app = create_app(cfg, jwks=JwksCache(TEAM, fetch=FakeJwks()),
                     hub=HubSessions(cfg.hub_url, post=hub, clock=lambda: clock["t"]), children=kids,
                     client_factory=lambda: httpx.AsyncClient(transport=httpx.ASGITransport(app=router)))
    return TestClient(app), router, kids, hub, clock


def as_user(email: str) -> dict:
    return {"Cf-Access-Jwt-Assertion": KEY_A.sign(claims(email=email)), "Origin": f"https://{PUBLIC}"}


def test_user_a_draft_buyer_and_history_are_not_visible_to_user_b(two):
    client, router, *_ = two
    a, b = as_user("user.a@example.com"), as_user("user.b@example.com")
    assert client.post("/api/draft", json={"draft": "A-campaign", "buyer": "Buyer A"}, headers=a).json()["user"] \
        == "user.a@example.com"
    state_b = client.get("/api/state", headers=b).json()
    assert state_b == {"user": "user.b@example.com", "draft": None, "buyer": None, "history": []}
    client.post("/api/draft", json={"draft": "B-campaign", "buyer": "Buyer B"}, headers=b)
    state_a = client.get("/api/state", headers=a).json()
    assert state_a["draft"] == "A-campaign" and state_a["history"] == ["A-campaign"]
    assert router.apps[9402].state.data["history"] == ["B-campaign"]


def test_stale_hub_key_is_refreshed_on_the_next_verified_request(two):
    client, _, kids, hub, clock = two
    headers = as_user("user.a@example.com")
    client.get("/api/state", headers=headers)
    client.get("/api/state", headers=headers)
    clock["t"] += 301                      # кэш личности (5 мин) истёк
    client.get("/api/state", headers=headers)
    keys = [(k, fresh) for _, k, fresh in kids.calls]
    assert keys[0][1] is True and keys[1] == (keys[0][0], False)
    assert keys[2][1] is True and keys[2][0] != keys[0][0]
    assert hub.n == 2


def test_double_press_post_reaches_child_once_per_request_and_is_never_retried(two):
    client, router, *_ = two
    headers = as_user("user.a@example.com")
    for _ in range(2):
        client.post("/api/draft", json={"draft": "same", "buyer": "x"}, headers=headers)
    assert router.apps[9401].state.posts == 2
    res = client.post("/api/fail", headers=headers)
    assert res.status_code == 500
    assert router.apps[9401].state.posts == 3
    assert router.apps[9402].state.posts == 0


# ── B2: синхронизация «моих аккаунтов» в ребёнке без Google ──────────────

def _hub_http(calls, status=200, accounts=None):
    def http(method, url, headers, body):
        calls.append((method, url))
        if url.endswith("/v1/my-accounts"):
            if status != 200:
                return status, {}, None
            return 200, {"etag": '"e1"'}, {"accounts": accounts or []}
        if url.endswith("/v1/my-settings"):
            return 200, {}, {"hidden": [], "links": []}
        if url.endswith("/v1/library-access"):
            return 503, {}, None
        return 404, {}, None
    return http


def _web_child(monkeypatch, tmp_path):
    from src.web import user_accounts

    child = tmp_path / "users" / "0123456789abcdef"
    monkeypatch.setenv("ACL_CONFIG_DIR", str(child))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "LocalAppData"))  # linux-ok: temp LOCALAPPDATA, same on Linux
    monkeypatch.setenv("ACL_WEB_USER", "user.a@example.com")
    monkeypatch.setenv("ACL_HUB_URL", "https://hub.invalid")
    monkeypatch.delenv("META_AD_ACCOUNT_MAP_PATH", raising=False)
    monkeypatch.setattr(user_accounts, "token_status", lambda: (_ for _ in ()).throw(
        AssertionError("Google token must not be consulted in web mode")))
    monkeypatch.setattr(user_accounts, "_ensure_library", lambda http, key: None)
    user_accounts.save_key_for(child, "user.a@example.com.9999999999." + "a" * 64)
    return user_accounts, child


def test_web_sync_works_without_any_google_token(monkeypatch, tmp_path):
    ua, child = _web_child(monkeypatch, tmp_path)
    calls: list = []
    row = {"account_name": "Acc One", "ad_account_id": "act_1", "page_id": "", "page_name": "", "country": "",
           "multilogin_instance": "", "folder_id": "", "profile_id": "p1"}
    out = ua.sync(http=_hub_http(calls, accounts=[row]),
                  token_provider=lambda: (_ for _ in ()).throw(AssertionError("no Google in web mode")))
    assert out["status"] == "updated"
    assert (child / "ad_account_map.csv").is_file()
    assert not (tmp_path / "LocalAppData" / "ACL").exists()  # linux-ok: temp LOCALAPPDATA, same on Linux


def test_web_sync_expired_key_never_opens_google_session(monkeypatch, tmp_path):
    ua, _ = _web_child(monkeypatch, tmp_path)
    calls: list = []
    monkeypatch.setattr(ua, "open_session", lambda *a, **k: (_ for _ in ()).throw(AssertionError("open_session")))
    out = ua.sync(http=_hub_http(calls, status=401), token_provider=lambda: "")
    assert out["status"] == "web_key_expired"
    assert [u for _, u in calls if u.endswith("/v1/session")] == []


def test_web_sync_never_seeds_the_hub_from_a_machine_map(monkeypatch, tmp_path):
    ua, _ = _web_child(monkeypatch, tmp_path)
    from src.web import account_move

    calls: list = []
    monkeypatch.setattr(account_move, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("seed in web mode")))
    out = ua.sync(http=_hub_http(calls, accounts=[]), token_provider=lambda: "")
    assert out["status"] == "updated"


def test_web_sync_without_key_is_web_key_expired(monkeypatch, tmp_path):
    ua, child = _web_child(monkeypatch, tmp_path)
    (child / "user_session.json").unlink()
    assert ua.sync(http=_hub_http([]), token_provider=lambda: "")["status"] == "web_key_expired"

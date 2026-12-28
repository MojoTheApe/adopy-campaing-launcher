"""ACL-3098: шлюз верит только подписанному JWT Cloudflare Access.

Ключ RSA генерируется на месте, JWKS и Hub — подставные, «ребёнок» — ASGI-приложение, которое
возвращает полученные заголовки. Сети нет, портов не открывается.
"""
from __future__ import annotations

import base64
import json
import time
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from src.web_gateway.app import create_app
from src.web_gateway.children import Child
from src.web_gateway.config import GatewayConfig
from src.web_gateway.hub_identity import HubSessions
from src.web_gateway.trust import AccessError, JwksCache, csrf_ok, forward_headers

TEAM = "team-placeholder.cloudflareaccess.com"
AUD = "aud-placeholder-1234"
PUBLIC = "acl.example.com"
CHILD_PORT = 9401
CHILD_SECRET = "child-secret-" + "s" * 30


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


class Key:
    def __init__(self, kid: str) -> None:
        self.kid = kid
        self.private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        nums = self.private.public_key().public_numbers()
        self.jwk = {"kty": "RSA", "kid": kid, "alg": "RS256", "use": "sig",
                    "n": b64(nums.n.to_bytes((nums.n.bit_length() + 7) // 8, "big")),
                    "e": b64(nums.e.to_bytes(3, "big"))}

    def sign(self, claims: dict, kid: str | None = None) -> str:
        head = b64(json.dumps({"alg": "RS256", "kid": kid or self.kid, "typ": "JWT"}).encode())
        body = b64(json.dumps(claims).encode())
        sig = self.private.sign(f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
        return f"{head}.{body}.{b64(sig)}"


KEY_A = Key("kid-a")
KEY_B = Key("kid-b")


def claims(**over) -> dict:
    now = int(time.time())
    base = {"iss": f"https://{TEAM}", "aud": [AUD], "email": "user.a@example.com", "exp": now + 600,
            "nbf": now - 5, "iat": now - 5, "sub": "sub-a"}
    base.update(over)
    return base


class FakeJwks:
    def __init__(self) -> None:
        self.keys = [KEY_A.jwk]
        self.down = False
        self.calls = 0

    def __call__(self, url: str) -> dict:
        self.calls += 1
        assert url == f"https://{TEAM}/cdn-cgi/access/certs"
        if self.down:
            raise OSError("jwks down")
        return {"keys": list(self.keys)}


class FakeHub:
    def __init__(self) -> None:
        self.status = 200
        self.email = None
        self.down = False
        self.calls = 0

    def __call__(self, url: str, body: dict):
        self.calls += 1
        if self.down:
            raise OSError("hub down")
        if self.status != 200:
            return self.status, {"error": "refused"}
        payload = json.loads(base64.urlsafe_b64decode(body["cf_access_jwt"].split(".")[1] + "=="))
        email = self.email or payload["email"]
        return 200, {"key": f"{email}.9999999999.{'a' * 64}", "email": email, "role": "buyer",
                     "expires_at": "2099-01-01T00:00:00.000Z"}


class FakeChildren:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def ensure(self, email, key, fresh):
        self.calls.append((email, key, fresh))
        return Child(email=email, config_dir=Path("unused"), port=CHILD_PORT, secret=CHILD_SECRET)

    def get(self, email):
        return None                     # ни одного живого: запрос идёт через пул запусков (N4)

    def mark_unreachable(self, email, *, connect_failed=True, expected_proc=None):
        pass

    def mark_reachable(self, email, *, expected_proc=None):
        pass


def echo_child() -> FastAPI:
    child = FastAPI()
    child.state.requests = []

    @child.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    async def echo(request: Request, path: str):
        body = await request.body()
        child.state.requests.append({"path": "/" + path, "method": request.method, "query": request.url.query,
                                     "headers": dict(request.headers), "body": body})
        return JSONResponse({"path": "/" + path, "headers": dict(request.headers), "len": len(body)})

    return child


@pytest.fixture()
def gw(tmp_path):
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared" / ".env").write_text("X=1\n", encoding="utf-8")
    cfg = GatewayConfig(web_root=tmp_path, public_host=PUBLIC, team_domain=TEAM, aud=AUD,
                        allowed_email_domains=("example.com",), hub_url="https://hub.invalid")
    jwks_fetch, hub_post, kids, child = FakeJwks(), FakeHub(), FakeChildren(), echo_child()
    app = create_app(cfg, jwks=JwksCache(TEAM, fetch=jwks_fetch), hub=HubSessions(cfg.hub_url, post=hub_post),
                     children=kids, version="v-test",
                     client_factory=lambda: httpx.AsyncClient(transport=httpx.ASGITransport(app=child)))

    class G:
        pass

    g = G()
    g.cfg, g.jwks, g.hub, g.kids, g.child, g.client = cfg, jwks_fetch, hub_post, kids, child, TestClient(app)
    return g


def without(*keys: str) -> dict:
    body = claims()
    for k in keys:
        body.pop(k)
    return body


def forged(key: Key, alg: str, sig: bytes) -> str:
    """Well-formed token with a swapped algorithm: must be refused before any key is used."""
    head = b64(json.dumps({"alg": alg, "kid": key.kid, "typ": "JWT"}).encode())
    return f"{head}.{b64(json.dumps(claims()).encode())}.{b64(sig)}"


def jwt_headers(token: str, **extra) -> dict:
    return {"Cf-Access-Jwt-Assertion": token, **extra}


# ── /health ──────────────────────────────────────────────────────────────

def test_health_without_headers_has_no_user_data(gw):
    res = gw.client.get("/health")
    assert res.status_code == 200
    assert res.json() == {"app": "ACL-Web", "ok": True, "version": "v-test"}
    assert gw.hub.calls == 0 and gw.kids.calls == []


# ── нет / плохой JWT ─────────────────────────────────────────────────────

def test_no_jwt_is_401_and_nothing_is_called(gw):
    for path in ("/", "/api/jobs"):
        assert gw.client.get(path).status_code == 401
    assert gw.hub.calls == 0 and gw.kids.calls == [] and gw.child.state.requests == []


def test_spoofed_email_header_without_jwt_is_401(gw):
    res = gw.client.get("/", headers={"Cf-Access-Authenticated-User-Email": "user.b@example.com",
                                      "x-acl-web-user": "user.b@example.com"})
    assert res.status_code == 401
    assert gw.kids.calls == []


@pytest.mark.parametrize("token_factory", [
    pytest.param(lambda: KEY_B.sign(claims(), kid="kid-a"), id="other-key"),
    pytest.param(lambda: KEY_A.sign(claims(aud=["other-aud"])), id="wrong-aud"),
    pytest.param(lambda: KEY_A.sign(claims(iss="https://other.cloudflareaccess.com")), id="wrong-iss"),
    pytest.param(lambda: KEY_A.sign(claims(exp=int(time.time()) - 120)), id="expired"),
    pytest.param(lambda: KEY_A.sign(claims(nbf=int(time.time()) + 600)), id="not-yet"),
    pytest.param(lambda: KEY_A.sign(claims(email="user@other.test")), id="foreign-domain"),
    pytest.param(lambda: "a.b.c", id="garbage"),
    pytest.param(lambda: KEY_A.sign(without("aud")), id="aud-absent"),
    pytest.param(lambda: KEY_A.sign(claims(aud="other-aud")), id="aud-plain-string-other"),
    pytest.param(lambda: KEY_A.sign(without("exp")), id="exp-absent"),
    pytest.param(lambda: KEY_A.sign(without("email")), id="email-absent"),
    # placeholder-lookalike: must end in the allowed domain to test the exact match
    pytest.param(lambda: KEY_A.sign(claims(email="a@evilexample.com")), id="domain-prefix-lookalike"),
    pytest.param(lambda: KEY_A.sign(claims(email="a@sub.example.com")), id="subdomain"),
    pytest.param(lambda: KEY_A.sign(claims(email="a@example.com.invalid")), id="domain-suffix-lookalike"),
    pytest.param(lambda: forged(KEY_A, "none", b""), id="alg-none"),
    pytest.param(lambda: forged(KEY_A, "HS256", b"x" * 32), id="alg-hs256"),
    pytest.param(lambda: KEY_A.sign(claims()).rsplit(".", 1)[0] + "." + b64(b"x" * 256), id="bad-signature"),
])
def test_invalid_jwt_is_403_and_never_reaches_hub_or_child(gw, token_factory):
    res = gw.client.get("/", headers=jwt_headers(token_factory()))
    assert res.status_code == 403
    assert gw.hub.calls == 0 and gw.kids.calls == [] and gw.child.state.requests == []


@pytest.mark.parametrize("field,value", [("aud", ""), ("team_domain", ""), ("allowed_email_domains", ())])
def test_gateway_without_access_settings_is_503_not_open(gw, field, value):
    object.__setattr__(gw.cfg, field, value)  # frozen config; the app reads it per request
    res = gw.client.get("/", headers=jwt_headers(KEY_A.sign(claims())))
    assert res.status_code == 503
    assert gw.hub.calls == 0 and gw.kids.calls == [] and gw.child.state.requests == []


def test_unreachable_child_is_502_and_marked_for_restart(tmp_path):
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared" / ".env").write_text("X=1\n", encoding="utf-8")
    cfg = GatewayConfig(web_root=tmp_path, public_host=PUBLIC, team_domain=TEAM, aud=AUD,
                        allowed_email_domains=("example.com",), hub_url="https://hub.invalid")

    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    class Kids(FakeChildren):
        def __init__(self):
            super().__init__()
            self.unreachable = []

        def mark_unreachable(self, email, *, connect_failed=True, expected_proc=None):
            self.unreachable.append(email)

    kids = Kids()
    app = create_app(cfg, jwks=JwksCache(TEAM, fetch=FakeJwks()), hub=HubSessions(cfg.hub_url, post=FakeHub()),
                     children=kids, version="v-test",
                     client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(refuse)))
    client = TestClient(app)
    token = KEY_A.sign(claims())
    res = client.get("/", headers=jwt_headers(token))
    assert res.status_code == 502
    assert "not reachable" in res.text
    assert kids.unreachable == ["user.a@example.com"]
    # the next request asks for the child again (a restart), it does not reuse a dead one
    client.get("/", headers=jwt_headers(token))
    assert len(kids.calls) == 2


def test_aud_as_plain_string_of_this_app_is_accepted(gw):
    """Access may send aud as a string; the matching one passes, so the string branch is really checked."""
    res = gw.client.get("/", headers=jwt_headers(KEY_A.sign(claims(aud=AUD))))
    assert res.status_code == 200


def test_jwks_down_with_no_cache_is_503(gw):
    gw.jwks.down = True
    res = gw.client.get("/", headers=jwt_headers(KEY_A.sign(claims())))
    assert res.status_code == 503
    assert gw.kids.calls == []


def test_kid_rotation_refetches_jwks():
    clock = {"t": 100.0}
    fetch = FakeJwks()
    cache = JwksCache(TEAM, fetch=fetch, clock=lambda: clock["t"])
    assert cache.key("kid-a") is not None
    fetch.keys = [KEY_A.jwk, KEY_B.jwk]
    assert cache.key("kid-b") is None            # перезапрос ограничен 30 с
    clock["t"] += 31
    assert cache.key("kid-b") is not None
    assert fetch.calls == 2


def test_cached_keys_survive_jwks_outage():
    clock = {"t": 0.0}
    fetch = FakeJwks()
    cache = JwksCache(TEAM, fetch=fetch, clock=lambda: clock["t"])
    assert cache.key("kid-a") is not None
    fetch.down = True
    clock["t"] += 7200
    assert cache.key("kid-a") is not None


def test_empty_jwks_answer_keeps_working_keys_and_failures_back_off():
    clock = {"t": 0.0}
    fetch = FakeJwks()
    cache = JwksCache(TEAM, fetch=fetch, clock=lambda: clock["t"])
    assert cache.key("kid-a") is not None
    fetch.keys = []                       # Access answers with no usable key
    clock["t"] += 7200
    assert cache.key("kid-a") is not None  # good keys are not wiped
    calls = fetch.calls
    for _ in range(5):                    # no refetch per request while the source is failing
        cache.key("kid-unknown")
    assert fetch.calls == calls
    fetch.keys = [KEY_A.jwk, KEY_B.jwk]
    clock["t"] += 31
    assert cache.key("kid-b") is not None


def test_no_usable_jwks_ever_is_503_not_403():
    fetch = FakeJwks()
    fetch.keys = [{"kty": "RSA", "kid": "kid-x", "n": "!!", "e": "!!"}]
    with pytest.raises(AccessError) as err:
        JwksCache(TEAM, fetch=fetch).key("kid-x")
    assert err.value.status == 503


def test_hub_refusal_with_odd_body_is_still_a_refusal():
    hub = HubSessions("https://hub.invalid", post=lambda url, body: (403, ["not", "a", "dict"]))
    with pytest.raises(AccessError) as err:
        hub.resolve("jwt-token", "user.a@example.com", int(time.time()) + 600)
    assert err.value.status == 403


def test_jwt_in_cookie_is_accepted(gw):
    gw.client.cookies.set("CF_Authorization", KEY_A.sign(claims()))
    res = gw.client.get("/")
    assert res.status_code == 200


# ── личность ─────────────────────────────────────────────────────────────

def test_valid_jwt_for_a_with_spoofed_b_header_is_user_a(gw):
    res = gw.client.get("/", headers=jwt_headers(KEY_A.sign(claims()),
                                                 **{"Cf-Access-Authenticated-User-Email": "user.b@example.com",
                                                    "x-acl-web-user": "user.b@example.com"}))
    assert res.status_code == 200
    assert gw.kids.calls[0][0] == "user.a@example.com"
    seen = res.json()["headers"]
    assert seen["x-acl-web-user"] == "user.a@example.com"


def test_hub_email_differs_from_jwt_email_is_403(gw):
    gw.hub.email = "user.b@example.com"
    assert gw.client.get("/", headers=jwt_headers(KEY_A.sign(claims()))).status_code == 403
    assert gw.kids.calls == []


@pytest.mark.parametrize("status", [401, 403])
def test_hub_refusal_is_passed_back(gw, status):
    gw.hub.status = status
    assert gw.client.get("/", headers=jwt_headers(KEY_A.sign(claims()))).status_code == status
    assert gw.kids.calls == []


def test_hub_down_is_503_and_no_proxying(gw):
    gw.hub.down = True
    assert gw.client.get("/", headers=jwt_headers(KEY_A.sign(claims()))).status_code == 503
    assert gw.kids.calls == [] and gw.child.state.requests == []


def test_hub_answer_is_cached_per_jwt(gw):
    token = KEY_A.sign(claims())
    for _ in range(3):
        assert gw.client.get("/", headers=jwt_headers(token)).status_code == 200
    assert gw.hub.calls == 1
    assert [c[2] for c in gw.kids.calls] == [True, False, False]


# ── CSRF (M6) ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("headers,ok", [
    ({"Origin": f"https://{PUBLIC}"}, True),
    ({"Origin": "null", "Sec-Fetch-Site": "same-origin"}, True),
    ({"Sec-Fetch-Site": "same-origin"}, True),
    ({"Origin": "null", "Sec-Fetch-Site": "cross-site"}, False),
    ({}, False),
    ({"Origin": "https://evil.example.net"}, False),
    ({"Origin": f"https://{PUBLIC}", "Sec-Fetch-Site": "cross-site"}, False),
])
def test_csrf_rule(gw, headers, ok):
    res = gw.client.post("/api/thing", headers=jwt_headers(KEY_A.sign(claims()), **headers), content=b"x=1")
    assert (res.status_code == 200) is ok
    assert csrf_ok("GET", {}, f"https://{PUBLIC}") is True


# ── заголовки до ребёнка ─────────────────────────────────────────────────

def test_inbound_acl_and_cf_headers_never_reach_the_child(gw):
    res = gw.client.post("/api/x?a=1", content=b"payload", headers=jwt_headers(
        KEY_A.sign(claims()), Origin=f"https://{PUBLIC}",
        **{"x-acl-gateway": "forged", "x-acl-web-user": "user.b@example.com", "x-acl-web-role": "admin",
           "x-acl-anything": "1", "Cf-Access-Authenticated-User-Email": "user.b@example.com",
           "Cf-Connecting-Ip": "192.0.2.1", "Referer": f"https://{PUBLIC}/", "Cookie": "CF_Authorization=zzz",
           "X-Forwarded-For": "192.0.2.1"}))
    assert res.status_code == 200
    got = gw.child.state.requests[-1]["headers"]
    assert got["x-acl-gateway"] == CHILD_SECRET
    assert got["x-acl-web-user"] == "user.a@example.com"
    assert got["x-acl-web-role"] == "buyer"
    assert got["host"] == f"127.0.0.1:{CHILD_PORT}"
    assert got["origin"] == f"http://127.0.0.1:{CHILD_PORT}"
    for name in got:
        assert not name.startswith("cf-"), name
        assert name not in ("x-acl-anything", "referer", "cookie", "x-forwarded-for", "cf-access-jwt-assertion")
    assert gw.child.state.requests[-1]["body"] == b"payload"


def test_forward_headers_drops_every_acl_and_cf_header():
    kept = forward_headers([("X-ACL-Web-User", "b"), ("CF-Access-Jwt-Assertion", "t"), ("cf-ray", "r"),
                            ("Accept", "text/html"), ("Content-Type", "application/json")])
    assert kept == [("accept", "text/html"), ("content-type", "application/json")]


def test_missing_shared_settings_is_a_clear_503_page(gw):
    gw.cfg.shared_env.unlink()
    res = gw.client.get("/", headers=jwt_headers(KEY_A.sign(claims())))
    assert res.status_code == 503
    assert "not configured" in res.text
    assert gw.kids.calls == []


def test_access_error_carries_status():
    err = AccessError(503, "x")
    assert err.status == 503

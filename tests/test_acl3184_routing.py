"""ACL-3184: the primary routes every employee to their node; a node that is down gives a 503 page.

No network: children and nodes are ASGI apps behind one httpx transport that dispatches by host:port.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.testclient import TestClient

from src.web_gateway.app import create_app
from src.web_gateway.children import holder_of
from src.web_gateway.config import GatewayConfig
from src.web_gateway.hub_identity import HubSessions
from src.web_gateway.nodes import NO_NODE_MESSAGE, NodeHealth, NodeMap, node_down_message
from src.web_gateway.trust import JwksCache
from tests.test_acl3098_gateway_trust import (
    AUD, CHILD_PORT, KEY_A, PUBLIC, TEAM, FakeChildren, FakeHub, FakeJwks, claims, echo_child, jwt_headers,
)

USER_A, USER_B = "user.a@example.com", "user.b@example.com"
ADMIN = "admin.a@example.com"
# placeholder-lookalike: private-network fixtures, never a real machine
PRIMARY_IP, OTHER_IP = "10.0.0.1", "10.0.0.9"
# placeholder-lookalike: private-network fixture
NODE_HOST = "10.0.0.5:9400"
NODE_URL = f"http://{NODE_HOST}"
NODE_LABEL = "Second server"


def token(email: str = USER_A, **over) -> str:
    return KEY_A.sign(claims(email=email, sub=f"sub-{email}", **over))


class RoleHub(FakeHub):
    """Hub answers: admin for admin.* emails, buyer otherwise."""

    def __call__(self, url: str, body: dict):
        status, data = super().__call__(url, body)
        if status == 200 and str(data.get("email", "")).startswith("admin."):
            data = {**data, "role": "admin"}
        return status, data


class Kids(FakeChildren):
    def __init__(self) -> None:
        super().__init__()
        self.stopped: list[str] = []

    def stop_holder(self, holder: str) -> bool:
        self.stopped.append(holder)
        return True


class Router(httpx.AsyncBaseTransport):
    """One client for children (127.0.0.1:<port>) and nodes (<private-ip>:<port>), like the real gateway."""

    def __init__(self, routes: dict[str, Any]) -> None:
        self.routes = routes
        self.hosts: list[str] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        key = f"{request.url.host}:{request.url.port}"
        self.hosts.append(key)
        target = self.routes.get(key)
        if target is None:
            raise httpx.ConnectError("connection refused", request=request)
        if callable(target) and not hasattr(target, "handle_async_request"):
            return target(request)
        return await target.handle_async_request(request)


def node_echo() -> FastAPI:
    node = FastAPI()
    node.state.requests = []

    @node.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    async def echo(request: Request, path: str):
        body = await request.body()
        node.state.requests.append({"raw_path": request.scope["raw_path"], "headers": dict(request.headers),
                                    "query": request.url.query, "body": body, "method": request.method})
        return JSONResponse({"node": True, "len": len(body)}, headers={"location": "/after"})

    return node


def write_nodes(root: Path, assignments: dict[str, str] | None = None, **extra) -> Path:
    path = root / "gateway" / "nodes.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"nodes": [{"id": "local", "label": "Main server", "url": "local"},
                                          {"id": "n2", "label": NODE_LABEL, "url": NODE_URL}],
                                "assignments": assignments or {}, **extra}), encoding="utf-8")
    return path


class Primary:
    def __init__(self, tmp_path: Path, *, assignments=None, node_target: Any = "echo", node_up: bool = True,
                 node_free: int = 5, local_free: int = 0, hub: FakeHub | None = None, coordinator: Any = None,
                 node_call: Any = None, nodes: bool = True) -> None:
        root = tmp_path / "primary"
        (root / "shared").mkdir(parents=True, exist_ok=True)
        (root / "shared" / ".env").write_text("X=1\n", encoding="utf-8")
        self.cfg = GatewayConfig(web_root=root, public_host=PUBLIC, team_domain=TEAM, aud=AUD,
                                 allowed_email_domains=("example.com",), hub_url="https://hub.invalid")
        self.path = write_nodes(root, assignments) if nodes else root / "gateway" / "nodes.json"
        self.map = NodeMap.load(self.path, "local") if nodes else None
        self.fleet = {"up": node_up, "free": node_free}
        self.local = {"free": local_free}

        def fetch(url: str) -> dict:
            if not self.fleet["up"]:
                raise OSError("down")
            return {"app": "ACL-Web", "ok": True, "mode": "node", "node_id": "n2", "version": "v-node",
                    "free_slots": self.fleet["free"]}

        self.health = (NodeHealth(self.map, local_free=lambda: self.local["free"], fetch=fetch)
                       if nodes else None)
        if self.health is not None:
            self.health.poll_once()
        self.child = echo_child()
        self.node = node_echo()
        target = httpx.ASGITransport(app=self.node, client=(PRIMARY_IP, 50000)) if node_target == "echo" \
            else node_target
        self.router = Router({f"127.0.0.1:{CHILD_PORT}": httpx.ASGITransport(app=self.child),
                              NODE_HOST: target})
        self.kids = Kids()
        self.hub = hub or RoleHub()
        kwargs = {"node_call": node_call} if node_call is not None else {}
        self.app = create_app(self.cfg, jwks=JwksCache(TEAM, fetch=FakeJwks()),
                              hub=HubSessions(self.cfg.hub_url, post=self.hub), children=self.kids,
                              version="v-test", client_factory=lambda: httpx.AsyncClient(transport=self.router),
                              node_map=self.map, health=self.health, coordinator=coordinator, **kwargs)
        self.client = TestClient(self.app, base_url=f"https://{PUBLIC}")

    def assignments(self) -> dict:
        if not self.path.is_file():
            return {}
        return json.loads(self.path.read_text(encoding="utf-8")).get("assignments", {})


def pinned(email: str, node: str) -> dict[str, str]:
    return {holder_of(email): node}


# ── forwarding ──────────────────────────────────────────────────────────

def test_remote_buyer_is_forwarded_with_jwt(tmp_path):
    p = Primary(tmp_path, assignments=pinned(USER_A, "n2"))
    tok = token()
    res = p.client.post("/api/save?x=1", content=b"draft", headers=jwt_headers(
        tok, Origin=f"https://{PUBLIC}", **{"Sec-Fetch-Site": "same-origin", "X-Acl-Web-User": USER_B,
                                            "X-Acl-Gateway": "forged", "X-Acl-Web-Role": "admin",
                                            "Cf-Access-Authenticated-User-Email": USER_B,
                                            "Cookie": f"CF_Authorization={tok}; other=1",
                                            "X-Forwarded-For": "203.0.113.7"}))
    assert res.status_code == 200 and res.json() == {"node": True, "len": 5}
    assert res.headers["location"] == "/after"            # the node's Location as it is
    [seen] = p.node.state.requests
    h = seen["headers"]
    assert h["cf-access-jwt-assertion"] == tok
    assert h["origin"] == f"https://{PUBLIC}" and h["sec-fetch-site"] == "same-origin"
    assert h["host"] == NODE_HOST
    assert not [k for k in h if k.startswith("x-acl-") or k.startswith("x-forwarded-")]
    assert "cookie" not in h and "cf-access-authenticated-user-email" not in h
    assert seen["query"] == "x=1" and seen["body"] == b"draft"
    assert p.child.state.requests == [] and p.kids.calls == []


@pytest.mark.parametrize("raw", ["/a%3Fb%23c", "/files/x%2Fy"])
def test_raw_path_preserved_to_node(tmp_path, raw):
    p = Primary(tmp_path, assignments=pinned(USER_A, "n2"))
    assert p.client.get(raw, headers=jwt_headers(token())).status_code == 200
    assert p.node.state.requests[0]["raw_path"] == raw.encode()


def test_local_buyer_unchanged(tmp_path):
    p = Primary(tmp_path, assignments=pinned(USER_A, "local"))
    res = p.client.get("/report", headers=jwt_headers(token()))
    assert res.status_code == 200 and res.json()["path"] == "/report"
    assert p.node.state.requests == [] and NODE_HOST not in p.router.hosts
    assert [c[0] for c in p.kids.calls] == [USER_A]


def test_no_nodes_file_byte_identical(tmp_path):
    """Without nodes.json the child gets exactly what it got before; with one, a local buyer too."""
    seen = []
    for nodes, sub in ((False, "single"), (True, "multi")):
        p = Primary(tmp_path / sub, nodes=nodes, assignments=pinned(USER_A, "local"))
        res = p.client.post("/api/x?q=1", content=b"abc", headers=jwt_headers(
            token(), Origin=f"https://{PUBLIC}", **{"X-Acl-Web-User": USER_B}))
        assert res.status_code == 200
        req = dict(p.child.state.requests[0])
        req["headers"] = {k: v for k, v in req["headers"].items() if k != "x-acl-gateway"}
        seen.append(req)
        if not nodes:
            assert not p.path.exists()
            assert p.app.state.node_health is None
            assert [r.path for r in p.app.routes if "_gateway" in getattr(r, "path", "")] == []
    assert seen[0] == seen[1]


def test_new_buyer_pinned_by_free_slots_then_forwarded(tmp_path):
    p = Primary(tmp_path, node_free=5, local_free=1)
    assert p.client.get("/", headers=jwt_headers(token())).status_code == 200
    assert p.assignments() == pinned(USER_A, "n2") and len(p.node.state.requests) == 1
    p2 = Primary(tmp_path / "b", node_free=0, local_free=3)
    assert p2.client.get("/", headers=jwt_headers(token())).status_code == 200
    assert p2.assignments() == pinned(USER_A, "local") and p2.node.state.requests == []


# ── node down: 503, never moved or started elsewhere ───────────────────

def test_node_down_503_plain_page_for_its_buyers_only(tmp_path):
    p = Primary(tmp_path, assignments={**pinned(USER_A, "n2"), **pinned(USER_B, "local")}, node_up=False)
    res = p.client.get("/", headers=jwt_headers(token()))
    assert res.status_code == 503
    assert node_down_message(NODE_LABEL) in res.text.replace("&#x27;", "'")
    assert "10.0.0" not in res.text and res.headers["content-type"].startswith("text/html")
    assert p.client.get("/", headers=jwt_headers(token(USER_B))).status_code == 200


def test_no_child_spawned_anywhere_when_node_down(tmp_path):
    p = Primary(tmp_path, assignments=pinned(USER_A, "n2"), node_up=False)
    for _ in range(3):
        assert p.client.get("/", headers=jwt_headers(token())).status_code == 503
    assert p.kids.calls == [] and p.node.state.requests == [] and NODE_HOST not in p.router.hosts
    assert p.assignments() == pinned(USER_A, "n2")


def test_pin_unchanged_after_recovery(tmp_path):
    p = Primary(tmp_path, assignments=pinned(USER_A, "n2"), node_up=False)
    assert p.client.get("/", headers=jwt_headers(token())).status_code == 503
    p.fleet["up"] = True
    p.health.poll_once()
    assert p.client.get("/", headers=jwt_headers(token())).status_code == 200
    assert p.assignments() == pinned(USER_A, "n2") and len(p.node.state.requests) == 1


@pytest.mark.parametrize("exc", [httpx.ConnectError, httpx.ConnectTimeout])
def test_transport_error_marks_down_and_503(tmp_path, exc):
    def refuse(request):
        raise exc("refused", request=request)

    p = Primary(tmp_path, assignments=pinned(USER_A, "n2"), node_target=refuse)
    assert p.health.is_up("n2")
    res = p.client.get("/", headers=jwt_headers(token()))
    assert res.status_code == 503 and NODE_LABEL in res.text
    assert not p.health.is_up("n2") and p.kids.calls == []


def test_read_timeout_is_504_and_does_not_mark_down(tmp_path):
    def slow(request):
        raise httpx.ReadTimeout("slow report", request=request)

    p = Primary(tmp_path, assignments=pinned(USER_A, "n2"), node_target=slow)
    res = p.client.get("/", headers=jwt_headers(token()))
    assert res.status_code == 504 and p.health.is_up("n2")


def test_protocol_error_is_502_and_does_not_mark_down(tmp_path):
    def broken(request):
        raise httpx.RemoteProtocolError("bad answer", request=request)

    p = Primary(tmp_path, assignments=pinned(USER_A, "n2"), node_target=broken)
    assert p.client.get("/", headers=jwt_headers(token())).status_code == 502 and p.health.is_up("n2")


def test_mid_stream_drop_does_not_repin(tmp_path):
    node = FastAPI()

    @node.get("/{path:path}")
    async def stream(path: str):
        async def body():
            yield b"first"
            raise RuntimeError("node went away")

        return StreamingResponse(body())

    p = Primary(tmp_path, assignments=pinned(USER_A, "n2"),
                node_target=httpx.ASGITransport(app=node, client=(PRIMARY_IP, 50000)))
    with pytest.raises(Exception):
        p.client.get("/", headers=jwt_headers(token()))
    assert p.assignments() == pinned(USER_A, "n2") and p.kids.calls == []


def test_hub_refusal_writes_no_assignment(tmp_path):
    hub = RoleHub()
    hub.status = 403
    p = Primary(tmp_path, hub=hub, node_free=9)
    assert p.client.get("/", headers=jwt_headers(token())).status_code == 403
    assert p.assignments() == {} and p.node.state.requests == []


def test_invalid_jwt_never_routes_or_pins(tmp_path):
    p = Primary(tmp_path)
    assert p.client.get("/", headers=jwt_headers(token(aud=["other"]))).status_code == 403
    assert p.client.get("/").status_code == 401
    assert p.assignments() == {} and p.hub.calls == 0


def test_route_error_is_503_not_500(tmp_path, monkeypatch):
    p = Primary(tmp_path)

    def broken(holder, health):
        raise RuntimeError("bug")

    monkeypatch.setattr(p.map, "route", broken)
    res = p.client.get("/", headers=jwt_headers(token()))
    assert res.status_code == 503 and NO_NODE_MESSAGE in res.text


def test_pinned_to_a_removed_node_is_503(tmp_path):
    p = Primary(tmp_path, assignments=pinned(USER_A, "gone"))
    res = p.client.get("/", headers=jwt_headers(token()))
    assert res.status_code == 503 and "unknown server" in res.text and p.kids.calls == []


def test_cross_site_post_is_blocked_before_routing(tmp_path):
    p = Primary(tmp_path, assignments=pinned(USER_A, "n2"))
    res = p.client.post("/x", headers=jwt_headers(token(), Origin="https://evil.example"))
    assert res.status_code == 403 and p.node.state.requests == []


def run(coro):
    return asyncio.run(coro)


def test_primary_to_a_real_node_end_to_end(tmp_path):
    """Primary → real node app (peer + own JWT check) → the node's child: the node, not the browser, names the user."""
    from tests.test_acl3184_node_mode import Node

    node = Node(tmp_path / "n")
    p = Primary(tmp_path / "p", assignments=pinned(USER_A, "n2"),
                node_target=httpx.ASGITransport(app=node.app, client=(PRIMARY_IP, 50000)))
    tok = token()
    spoof = {"X-Acl-Web-User": USER_B, "X-Acl-Web-Role": "admin", "X-Acl-Gateway": "forged"}
    assert p.client.get("/report", headers=jwt_headers(tok, **spoof)).status_code == 200
    assert p.client.post("/api/save", content=b"x", headers=jwt_headers(
        tok, Origin=f"https://{PUBLIC}", **spoof)).status_code == 200
    p.client.cookies.set("CF_Authorization", tok)
    assert p.client.get("/cookie-only", headers=spoof).status_code == 200
    p.client.cookies.clear()
    seen = node.child.state.requests
    assert [r["path"] for r in seen] == ["/report", "/api/save", "/cookie-only"]
    for r in seen:
        assert r["headers"]["x-acl-web-user"] == USER_A and r["headers"]["x-acl-web-role"] == "buyer"
        assert r["headers"]["x-acl-gateway"] != "forged"
    assert p.client.post("/api/save", content=b"x", headers=jwt_headers(
        tok, Origin="https://evil.example")).status_code == 403
    assert len(node.child.state.requests) == 3 and p.kids.calls == []


def test_a_save_failure_says_so(tmp_path, monkeypatch):
    p = Primary(tmp_path)

    def broken(holder, health):
        raise OSError("file locked")

    monkeypatch.setattr(p.map, "route", broken)
    res = p.client.get("/", headers=jwt_headers(token()))
    assert res.status_code == 503 and "could not save" in res.text


def test_missing_team_settings_on_the_primary_blocks_only_its_own_buyers(tmp_path):
    p = Primary(tmp_path, assignments={**pinned(USER_A, "n2"), **pinned(USER_B, "local")})
    p.cfg.shared_env.unlink()
    assert p.client.get("/", headers=jwt_headers(token(USER_A))).status_code == 200
    res = p.client.get("/", headers=jwt_headers(token(USER_B)))
    assert res.status_code == 503 and "team settings" in res.text and p.kids.calls == []


def test_single_node_missing_team_settings_is_checked_before_the_hub(tmp_path):
    p = Primary(tmp_path, nodes=False)
    p.cfg.shared_env.unlink()
    assert p.client.get("/", headers=jwt_headers(token())).status_code == 503 and p.hub.calls == 0

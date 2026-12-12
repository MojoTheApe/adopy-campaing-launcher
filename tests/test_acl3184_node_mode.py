"""ACL-3184: a node answers only the primary, checks the Access JWT itself and has its own slot ceiling."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from src.web_gateway.app import create_app
from src.web_gateway.config import GatewayConfig
from src.web_gateway.hub_identity import HubSessions
from src.web_gateway.slots import SlotCoordinator
from src.web_gateway.trust import JwksCache
from src.web.profile_slots import SlotSettings
from tests.test_acl3098_gateway_trust import AUD, CHILD_PORT, PUBLIC, TEAM, FakeJwks, echo_child, jwt_headers
from tests.test_acl3184_routing import ADMIN, NODE_HOST, OTHER_IP, PRIMARY_IP, USER_A, Kids, RoleHub, token

ROOT = Path(__file__).resolve().parents[1]


def coordinator(ceiling: int = 2, **kw) -> SlotCoordinator:
    return SlotCoordinator(ceiling=ceiling, memory=lambda: None, measure=lambda ids: {}, settings=SlotSettings,
                           reattach_grace_s=0, **kw)


class Node:
    def __init__(self, tmp_path: Path, *, coord: SlotCoordinator | None = None) -> None:
        root = tmp_path / "node"
        (root / "shared").mkdir(parents=True, exist_ok=True)
        (root / "shared" / ".env").write_text("X=1\n", encoding="utf-8")
        (root / "gateway").mkdir(parents=True, exist_ok=True)
        (root / "gateway" / "nodes.json").write_text("{ not json", encoding="utf-8")   # never read by a node
        self.cfg = GatewayConfig(web_root=root, public_host=PUBLIC, team_domain=TEAM, aud=AUD,
                                 allowed_email_domains=("example.com",), hub_url="https://hub.invalid",
                                 mode="node", node_id="n2", bind_host=NODE_HOST.split(":")[0],
                                 allowed_peers=(PRIMARY_IP,))
        self.child = echo_child()
        self.kids = Kids()
        self.hub = RoleHub()
        self.coord = coord or coordinator()
        self.app = create_app(self.cfg, jwks=JwksCache(TEAM, fetch=FakeJwks()),
                              hub=HubSessions(self.cfg.hub_url, post=self.hub), children=self.kids, version="v-node",
                              client_factory=lambda: httpx.AsyncClient(transport=httpx.ASGITransport(app=self.child)),
                              coordinator=self.coord)

    def call(self, method: str, path: str, *, ip: str = PRIMARY_IP, headers: dict | None = None,
             **kw) -> httpx.Response:
        async def go():
            transport = httpx.ASGITransport(app=self.app, client=(ip, 50000))
            async with httpx.AsyncClient(transport=transport, base_url=f"http://{NODE_HOST}") as c:
                return await c.request(method, path, headers=headers or {}, **kw)

        return asyncio.run(go())


@pytest.fixture
def node(tmp_path):
    return Node(tmp_path)


def test_node_serves_a_buyer_from_the_primary(node):
    res = node.call("GET", "/report", headers=jwt_headers(token()))
    assert res.status_code == 200 and res.json()["path"] == "/report"
    assert [c[0] for c in node.kids.calls] == [USER_A]
    assert node.child.state.requests[0]["headers"]["x-acl-web-user"] == USER_A


def test_node_refuses_request_without_jwt_even_from_primary_ip(node):
    res = node.call("GET", "/", headers={"X-Acl-Web-User": USER_A, "Cf-Access-Authenticated-User-Email": USER_A})
    assert res.status_code == 401 and node.kids.calls == [] and node.hub.calls == 0


@pytest.mark.parametrize("bad", [{"aud": ["other-app"]}, {"iss": "https://other.cloudflareaccess.com"},
                                 {"exp": 1}, {"email": "user.a@other.example"}])
def test_node_refuses_bad_jwt_from_primary_ip(node, bad):
    assert node.call("GET", "/", headers=jwt_headers(token(**bad))).status_code == 403
    assert node.kids.calls == []


def test_node_refuses_a_forged_signature(node):
    tok = token()
    head, body, _sig = tok.split(".")
    assert node.call("GET", "/", headers=jwt_headers(f"{head}.{body}.AAAA")).status_code == 403


@pytest.mark.parametrize("ip", [OTHER_IP, "127.0.0.1", "203.0.113.7"])
def test_node_refuses_non_peer_ip_with_valid_jwt(node, ip):
    for path in ("/", "/health", "/_node/holder-status?holder=" + "a" * 16):
        assert node.call("GET", path, ip=ip, headers=jwt_headers(token(ADMIN))).status_code == 403
    assert node.kids.calls == [] and node.hub.calls == 0


def test_ipv4_mapped_peer_is_the_same_peer(node):
    assert node.call("GET", "/health", ip=f"::ffff:{PRIMARY_IP}").status_code == 200


def test_node_health_only_for_peers_and_has_free_slots(node):
    res = node.call("GET", "/health")
    assert res.status_code == 200
    assert res.json() == {"app": "ACL-Web", "ok": True, "mode": "node", "node_id": "n2", "version": "v-node",
                          "free_slots": 2}
    node.coord.acquire(holder="h", job_id="j", profile_id="p")
    assert node.call("GET", "/health").json()["free_slots"] == 1


def test_primary_public_health_has_no_slot_numbers(tmp_path):
    from tests.test_acl3184_routing import Primary

    p = Primary(tmp_path, coordinator=coordinator())
    assert set(p.client.get("/health").json()) == {"app", "ok", "version"}


def test_node_csrf_uses_browser_origin(node):
    ok = node.call("POST", "/api/x", content=b"1", headers=jwt_headers(token(), Origin=f"https://{PUBLIC}"))
    assert ok.status_code == 200
    bad = node.call("POST", "/api/x", content=b"1", headers=jwt_headers(token(), Origin="https://evil.example"))
    assert bad.status_code == 403
    none = node.call("POST", "/api/x", content=b"1", headers=jwt_headers(token()))
    assert none.status_code == 403


def test_node_csrf_still_applies_outside_node_prefix(node):
    assert node.call("POST", "/_nodex/stop-child", headers=jwt_headers(token(ADMIN))).status_code == 403
    assert node.call("DELETE", "/api/x", headers=jwt_headers(token(ADMIN))).status_code == 403


def test_node_has_no_admin_nodes_api(node):
    res = node.call("GET", "/_gateway/admin/nodes", headers=jwt_headers(token(ADMIN)))
    assert res.status_code == 200 and res.json()["path"] == "/_gateway/admin/nodes"   # just the child's route


def test_node_holder_status_needs_admin_jwt_and_peer(node):
    path = "/_node/holder-status?holder=" + "a" * 16
    assert node.call("GET", path).status_code == 401
    assert node.call("GET", path, headers=jwt_headers(token())).status_code == 403        # buyer
    assert node.call("GET", path, ip=OTHER_IP, headers=jwt_headers(token(ADMIN))).status_code == 403
    res = node.call("GET", path, headers=jwt_headers(token(ADMIN)))
    assert res.status_code == 200 and res.json() == {"busy": False, "running": 0, "waiting": 0, "kept": 0, "holds": 0}
    node.coord.acquire(holder="a" * 16, job_id="j", profile_id="p")
    assert node.call("GET", path, headers=jwt_headers(token(ADMIN))).json()["busy"] is True


def test_node_stop_child_needs_admin(node):
    body = {"holder": "a" * 16}
    assert node.call("POST", "/_node/stop-child", json=body, headers=jwt_headers(token())).status_code == 403
    assert node.kids.stopped == []
    res = node.call("POST", "/_node/stop-child", json=body, headers=jwt_headers(token(ADMIN)))
    assert res.status_code == 200 and node.kids.stopped == ["a" * 16]


def test_node_websocket_from_a_stranger_is_closed(node):
    sent = []

    async def go():
        async def receive():
            return {"type": "websocket.connect"}

        async def send(msg):
            sent.append(msg)

        await node.app({"type": "websocket", "path": "/ws", "raw_path": b"/ws", "query_string": b"",
                        "headers": [], "client": (OTHER_IP, 1), "server": ("x", 1), "scheme": "ws",
                        "root_path": "", "subprotocols": []}, receive, send)

    asyncio.run(go())
    assert sent == [{"type": "websocket.close", "code": 1008}]


# ── build / main in node mode ──────────────────────────────────────────

def gateway_json(root: Path, **data) -> None:
    (root / "gateway").mkdir(parents=True, exist_ok=True)
    (root / "gateway" / "gateway.json").write_text(json.dumps({"hub_url": "https://hub.invalid",
                                                               "slot_ceiling": 1, **data}), encoding="utf-8")


NODE_CFG = {"mode": "node", "node_id": "n2", "bind_host": "127.0.0.2", "allowed_peers": ["127.0.0.1"]}


def test_node_never_reads_nodes_file(tmp_path):
    import serve_gateway

    root = tmp_path / "web"
    gateway_json(root, **NODE_CFG)
    (root / "gateway" / "nodes.json").write_text("{ broken", encoding="utf-8")
    cfg, app, coord, _slots_app, _kids = serve_gateway.build(root)
    assert cfg.is_node and app.state.node_health is None
    gateway_json(tmp_path / "p", )
    (tmp_path / "p" / "gateway" / "nodes.json").write_text("{ broken", encoding="utf-8")
    from src.web_gateway.config import ConfigError

    with pytest.raises(ConfigError):                 # the primary does read it, and refuses a bad one
        serve_gateway.build(tmp_path / "p")


def test_primary_with_only_itself_in_nodes_file_routes_as_before(tmp_path):
    import serve_gateway

    root = tmp_path / "web"
    gateway_json(root)
    (root / "gateway" / "nodes.json").write_text(json.dumps({"nodes": [{"id": "local", "url": "local"}]}),
                                                 encoding="utf-8")
    _cfg, app, *_ = serve_gateway.build(root)
    assert app.state.node_health is None


def test_node_build_refuses_a_non_loopback_cli_host(tmp_path):
    import serve_gateway

    root = tmp_path / "web"
    gateway_json(root, **NODE_CFG)
    with pytest.raises(ValueError):
        serve_gateway.build(root, host="0.0.0.0")


def test_bind_host_and_uvicorn_options(tmp_path):
    import serve_gateway
    from src.web_gateway.config import load_config

    root = tmp_path / "web"
    gateway_json(root, **NODE_CFG)
    node_cfg = load_config(web_root=root, desktop_dir=tmp_path / "desk")
    assert serve_gateway.bind_host(node_cfg, "127.0.0.1") == "127.0.0.2"
    assert serve_gateway.uvicorn_extra(node_cfg) == {"proxy_headers": False}
    gateway_json(tmp_path / "p")
    primary = load_config(web_root=tmp_path / "p", desktop_dir=tmp_path / "desk")
    assert serve_gateway.bind_host(primary, "127.0.0.1") == "127.0.0.1"
    assert serve_gateway.uvicorn_extra(primary) == {}


MAIN_SCRIPT = r"""  # linux-ok: temp LOCALAPPDATA, same on Linux
import json, os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
import uvicorn
import serve_gateway
seen = {"configs": []}
real_config = uvicorn.Config

class Config(real_config):
    def __init__(self, app, **kw):
        seen["configs"].append({"host": kw.get("host"), "port": kw.get("port")})
        super().__init__(app, **kw)

def fake_run(app, **kw):
    seen["run"] = {"host": kw.get("host"), "proxy_headers": kw.get("proxy_headers", "default")}

uvicorn.Config = Config
uvicorn.run = fake_run
serve_gateway.start_slots_server = lambda server, **kw: True
from src.web_gateway import nodes
seen["poller"] = 0
def start(self, stop, interval_s=5.0):
    seen["poller"] += 1
nodes.NodeHealth.start = start
from src.web_gateway import slots_server
seen["sweeper"] = 0
def sweeper(stop, *a, **k):
    seen["sweeper"] += 1
slots_server.start_hold_sweeper = sweeper
code = serve_gateway.main(["--web-root", os.environ["WEB_ROOT"]])
Path(os.environ["RESULT_FILE"]).write_text(json.dumps({"code": code, **seen}), encoding="utf-8")
"""


TWO_NODES = {"nodes": [{"id": "local", "url": "local"}, {"id": "n2", "label": "Second", "url": "http://127.0.0.2:9471"}]}


def run_main(tmp_path: Path, nodes: dict | None = None, **data) -> dict:
    lad = tmp_path / "LocalAppData"  # linux-ok: temp LOCALAPPDATA, same on Linux
    lad.mkdir(parents=True)
    root = lad / "ACL-Web"
    gateway_json(root, **data)
    if nodes is not None:
        (root / "gateway" / "nodes.json").write_text(json.dumps(nodes), encoding="utf-8")
    result = tmp_path / "result.json"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ACL_WEB_", "ACL_SLOT_")) and k != "ACL_CONFIG_DIR"}
    env.update({"LOCALAPPDATA": str(lad), "PYTHONIOENCODING": "utf-8", "RESULT_FILE": str(result),  # linux-ok: temp
                "WEB_ROOT": str(root)})
    proc = subprocess.run([sys.executable, "-c", MAIN_SCRIPT], cwd=ROOT, env=env, capture_output=True, text=True,
                          timeout=120)
    assert result.is_file(), proc.stderr[-2000:]
    return json.loads(result.read_text(encoding="utf-8"))


def test_node_slot_server_still_loopback_and_gateway_binds_bind_host(tmp_path):
    got = run_main(tmp_path, **NODE_CFG)
    assert got["code"] == 0
    assert got["configs"] == [{"host": "127.0.0.1", "port": 9450}]
    assert got["run"] == {"host": "127.0.0.2", "proxy_headers": False}


def test_primary_main_binds_loopback_with_default_proxy_headers(tmp_path):
    got = run_main(tmp_path)
    assert got["run"] == {"host": "127.0.0.1", "proxy_headers": "default"}


# ── own ceiling per node ────────────────────────────────────────────────

def test_two_nodes_have_independent_ceilings(tmp_path):
    import serve_gateway

    coords = []
    for name in ("primary", "node"):
        root = tmp_path / name
        gateway_json(root, **(NODE_CFG if name == "node" else {}))
        coords.append(serve_gateway.build(root)[2])
    a, b = coords
    assert a is not b and a.ceiling == b.ceiling == 1
    a._memory = b._memory = lambda: None
    a._measure = b._measure = lambda ids: {}
    a._settings = b._settings = SlotSettings
    a._grace_until = b._grace_until = 0.0          # no reattach grace in this test
    assert a.acquire(holder="h1", job_id="j1", profile_id="p1")["granted"] is True
    assert b.acquire(holder="h2", job_id="j2", profile_id="p2")["granted"] is True
    assert a.acquire(holder="h3", job_id="j3", profile_id="p3")["granted"] is False
    assert b.acquire(holder="h4", job_id="j4", profile_id="p4")["granted"] is False
    assert (a.free_slots(), b.free_slots()) == (0, 0)


def test_per_node_multilogin_limit(tmp_path):
    import serve_gateway

    limits = []
    for name, limit in (("primary", 3), ("node", 7)):
        root = tmp_path / name
        gateway_json(root, multilogin_concurrency_limit=limit, **(NODE_CFG if name == "node" else {}))
        limits.append(serve_gateway.build(root)[2].multilogin_limit)
    assert limits == [3, 7]


def test_child_port_of_this_test_is_the_shared_fixture():
    assert CHILD_PORT == 9401


def test_main_starts_the_node_health_poller_only_on_a_multi_node_primary(tmp_path):
    assert run_main(tmp_path / "multi", nodes=TWO_NODES)["poller"] == 1
    assert run_main(tmp_path / "single")["poller"] == 0
    assert run_main(tmp_path / "node", nodes=TWO_NODES, **NODE_CFG)["poller"] == 0


def test_build_with_two_nodes_wires_routing(tmp_path):
    import serve_gateway

    root = tmp_path / "web"
    gateway_json(root)
    (root / "gateway" / "nodes.json").write_text(json.dumps(TWO_NODES), encoding="utf-8")
    (root / "users" / ("d" * 16)).mkdir(parents=True)
    _cfg, app, coord, _slots_app, _kids = serve_gateway.build(root)
    health = app.state.node_health
    assert health is not None
    data = json.loads((root / "gateway" / "nodes.json").read_text(encoding="utf-8"))
    assert data["assignments"] == {"d" * 16: "local"} and data["existing_pinned"] is True
    assert health.free_slots("local") == coord.free_slots() == 1
    assert [r.path for r in app.routes if getattr(r, "path", "").startswith("/_gateway/admin/nodes")]


def test_real_children_stop_holder_stops_only_that_employee(tmp_path):
    from src.web_gateway.children import holder_of
    from tests.test_acl3098_children import make

    _, sp, kids, _ = make(tmp_path)
    a = kids.ensure(USER_A, "key-a", True)
    b = kids.ensure("user.b@example.com", "key-b", True)
    proc_a, proc_b = sp.calls[0]["proc"], sp.calls[1]["proc"]
    assert kids.stop_holder(holder_of(USER_A)) is True
    assert proc_a.terminated is True and proc_b.terminated is False
    assert a.proc is None and a.ready is False and b.alive()
    assert kids.stop_holder(holder_of(USER_A)) is False
    assert kids.stop_holder("f" * 16) is False

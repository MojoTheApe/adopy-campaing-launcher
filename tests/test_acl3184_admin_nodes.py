"""ACL-3184: the admin's node list, moving an idle buyer, enabling/disabling a node (primary gateway)."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from src.web.profile_slots import KEPT_CONVENIENCE, KEPT_PROBLEM, KEPT_REVIEW
from src.web_gateway.app import MOVE_WARNING
from src.web_gateway.children import holder_of
from tests.test_acl3098_gateway_trust import PUBLIC, jwt_headers
from tests.test_acl3184_node_mode import Node, coordinator
from tests.test_acl3184_routing import ADMIN, NODE_URL, PRIMARY_IP, USER_A, USER_B, Primary, pinned, token

ORIGIN = {"Origin": f"https://{PUBLIC}"}
H_A = holder_of(USER_A)


def admin(**extra) -> dict:
    return jwt_headers(token(ADMIN), **ORIGIN, **extra)


def move(p: Primary, email: str, to: str, **headers):
    return p.client.post("/_gateway/admin/nodes/move", json={"email": email, "to": to},
                         headers=headers or admin())


def test_non_admin_gets_403(tmp_path):
    p = Primary(tmp_path)
    buyer = jwt_headers(token(USER_A), **ORIGIN)
    assert p.client.get("/_gateway/admin/nodes", headers=buyer).status_code == 403
    assert p.client.get("/_gateway/admin/nodes/page", headers=buyer).status_code == 403
    assert move(p, USER_B, "n2", **buyer).status_code == 403
    assert p.client.post("/_gateway/admin/nodes/enable", json={"node_id": "n2", "enabled": False},
                         headers=buyer).status_code == 403
    assert p.client.get("/_gateway/admin/nodes").status_code == 401
    assert p.assignments() == {} and p.map.node("n2").enabled


def test_admin_lists_nodes(tmp_path):
    p = Primary(tmp_path, assignments={**pinned(USER_A, "n2"), "c" * 16: "n2"}, local_free=3, node_free=7)
    p.client.get("/", headers=jwt_headers(token(USER_A)))          # the gateway has seen user A
    data = p.client.get("/_gateway/admin/nodes", headers=admin()).json()
    local, n2 = data["nodes"]
    assert (local["id"], local["free_slots"], local["up"], local["pinned"]) == ("local", 3, True, 0)
    assert (n2["id"], n2["free_slots"], n2["up"], n2["version"], n2["pinned"]) == ("n2", 7, True, "v-node", 2)
    assert {"holder": H_A, "email": USER_A} in n2["holders"] and {"holder": "c" * 16} in n2["holders"]
    assert "10.0.0" not in json.dumps(data)


def test_move_idle_buyer(tmp_path):
    p = Primary(tmp_path, assignments=pinned(USER_A, "local"), coordinator=coordinator())
    res = move(p, USER_A, "n2")
    assert res.status_code == 200 and res.json() == {"moved": True, "node": "n2", "warning": MOVE_WARNING, "stopped": True}
    assert p.assignments() == pinned(USER_A, "n2")
    assert p.kids.stopped == [H_A]
    assert "@" not in p.path.read_text(encoding="utf-8")
    assert p.client.get("/x", headers=jwt_headers(token(USER_A))).json() == {"node": True, "len": 0}


@pytest.mark.parametrize("state", ["running", "waiting", KEPT_REVIEW, KEPT_PROBLEM])
def test_move_with_a_busy_buyer_is_409(tmp_path, state):
    c = coordinator(ceiling=1)
    if state == "waiting":
        c.acquire(holder="other", job_id="j0", profile_id="p0")
    grant = c.acquire(holder=H_A, job_id="j1", profile_id="p1")
    if state in (KEPT_REVIEW, KEPT_PROBLEM):
        c.warm(grant["lease_id"], kind=state)
    p = Primary(tmp_path, assignments=pinned(USER_A, "local"), coordinator=c)
    res = move(p, USER_A, "n2")
    assert res.status_code == 409 and "running job or an open profile" in res.json()["error"]
    assert p.assignments() == pinned(USER_A, "local") and p.kids.stopped == []


def test_move_with_a_convenience_window_is_allowed(tmp_path):
    c = coordinator()
    c.warm(c.acquire(holder=H_A, job_id="j1", profile_id="p1")["lease_id"], kind=KEPT_CONVENIENCE)
    p = Primary(tmp_path, assignments=pinned(USER_A, "local"), coordinator=c)
    assert move(p, USER_A, "n2").status_code == 200


def test_move_when_source_node_down_409(tmp_path):
    calls = []

    def call(method, url, *, jwt, params=None, body=None):
        calls.append(url)
        return 200, {"busy": False}

    p = Primary(tmp_path, assignments=pinned(USER_A, "n2"), node_up=False, coordinator=coordinator(),
                node_call=call)
    res = move(p, USER_A, "local")
    assert res.status_code == 409 and "down" in res.json()["error"]
    assert p.assignments() == pinned(USER_A, "n2") and calls == []          # a down node is not even asked


@pytest.mark.parametrize("answer", ["raise", (500, {}), (200, {"busy": 0}), (200, {}), (200, {"busy": True})])
def test_move_from_a_node_that_cannot_confirm_idle_is_409(tmp_path, answer):
    def call(method, url, *, jwt, params=None, body=None):
        if answer == "raise":
            raise httpx.ConnectError("refused")
        return answer

    p = Primary(tmp_path, assignments=pinned(USER_A, "n2"), node_call=call, coordinator=coordinator())
    assert move(p, USER_A, "local").status_code == 409
    assert p.assignments() == pinned(USER_A, "n2")


def test_move_to_disabled_or_down_target_400(tmp_path):
    p = Primary(tmp_path, assignments=pinned(USER_A, "local"), coordinator=coordinator())
    p.map.set_enabled("n2", False)
    assert move(p, USER_A, "n2").status_code == 400
    p2 = Primary(tmp_path / "b", assignments=pinned(USER_A, "local"), node_up=False, coordinator=coordinator())
    assert move(p2, USER_A, "n2").status_code == 400
    assert p.assignments() == p2.assignments() == pinned(USER_A, "local")


def test_move_unknown_target_404_and_bad_email_400(tmp_path):
    p = Primary(tmp_path, coordinator=coordinator())
    assert move(p, USER_A, "nope").status_code == 404
    assert move(p, "not-an-email", "n2").status_code == 400


def test_move_same_node_noop(tmp_path):
    p = Primary(tmp_path, assignments=pinned(USER_A, "n2"), coordinator=coordinator())
    res = move(p, USER_A, "n2")
    assert res.status_code == 200 and res.json() == {"moved": False, "node": "n2"} and p.kids.stopped == []


def test_move_of_an_unpinned_buyer_just_pins(tmp_path):
    p = Primary(tmp_path, coordinator=coordinator())
    assert move(p, USER_A, "n2").json()["moved"] is True
    assert p.assignments() == pinned(USER_A, "n2") and p.kids.stopped == []


def test_disable_node_keeps_pinned_buyers(tmp_path):
    p = Primary(tmp_path, assignments=pinned(USER_A, "n2"), local_free=0, node_free=9)
    res = p.client.post("/_gateway/admin/nodes/enable", json={"node_id": "n2", "enabled": False}, headers=admin())
    assert res.status_code == 200 and p.map.node("n2").enabled is False
    assert json.loads(p.path.read_text(encoding="utf-8"))["nodes"][1]["enabled"] is False
    assert p.client.get("/", headers=jwt_headers(token(USER_A))).json() == {"node": True, "len": 0}
    p.client.get("/", headers=jwt_headers(token(USER_B)))
    assert p.assignments()[holder_of(USER_B)] == "local"         # new buyer: not to the disabled node
    assert p.client.post("/_gateway/admin/nodes/enable", json={"node_id": "nope", "enabled": True},
                         headers=admin()).status_code == 404


def test_admin_mutation_needs_csrf_origin(tmp_path):
    p = Primary(tmp_path, assignments=pinned(USER_A, "local"), coordinator=coordinator())
    no_origin = jwt_headers(token(ADMIN))
    assert move(p, USER_A, "n2", **no_origin).status_code == 403
    assert move(p, USER_A, "n2", **jwt_headers(token(ADMIN), Origin="https://evil.example")).status_code == 403
    assert p.client.post("/_gateway/admin/nodes/enable", json={"node_id": "n2", "enabled": False},
                         headers=no_origin).status_code == 403
    assert p.assignments() == pinned(USER_A, "local") and p.map.node("n2").enabled


def test_move_writes_hash_not_email(tmp_path):
    p = Primary(tmp_path, coordinator=coordinator())
    move(p, USER_B, "n2")
    text = p.path.read_text(encoding="utf-8")
    assert holder_of(USER_B) in text and USER_B not in text and "@" not in text


def test_move_stops_source_child_on_remote_node(tmp_path):
    """B5: the primary's server-made call reaches a real node app (peer + admin JWT, no browser Origin)."""
    node = Node(tmp_path / "n")
    calls = []

    def call(method, url, *, jwt, params=None, body=None):
        path = url.split(NODE_URL, 1)[1]
        calls.append((method, path))

        async def go():
            transport = httpx.ASGITransport(app=node.app, client=(PRIMARY_IP, 50000))
            async with httpx.AsyncClient(transport=transport, base_url=NODE_URL) as c:
                return await c.request(method, path, params=params, json=body,
                                       headers={"cf-access-jwt-assertion": jwt})

        res = asyncio.run(go())
        return res.status_code, res.json()

    p = Primary(tmp_path / "p", assignments=pinned(USER_A, "n2"), node_call=call, coordinator=coordinator())
    res = move(p, USER_A, "local")
    assert res.status_code == 200 and res.json()["moved"] is True
    assert calls == [("GET", "/_node/holder-status"), ("POST", "/_node/stop-child")]
    assert node.kids.stopped == [H_A] and p.kids.stopped == []
    # a busy buyer on the node: refused, nothing stopped
    node.coord.acquire(holder=holder_of(USER_B), job_id="j", profile_id="p")
    p.map.assign(holder_of(USER_B), "n2")
    assert move(p, USER_B, "local").status_code == 409 and node.kids.stopped == [H_A]


def test_admin_page_lists_nodes_without_emails_in_html_source_when_unknown(tmp_path):
    p = Primary(tmp_path, assignments={"c" * 16: "n2"})
    res = p.client.get("/_gateway/admin/nodes/page", headers=admin())
    assert res.status_code == 200 and res.headers["content-type"].startswith("text/html")
    assert "c" * 16 in res.text and "@" not in res.text and "10.0.0" not in res.text
    assert "Second server" in res.text and MOVE_WARNING in res.text
    assert "default-src 'none'" in res.headers["content-security-policy"]


def test_admin_page_forms_post_and_redirect(tmp_path):
    p = Primary(tmp_path, assignments=pinned(USER_A, "local"), coordinator=coordinator())
    res = p.client.post("/_gateway/admin/nodes/move", data={"email": USER_A, "to": "n2"}, headers=admin(),
                        follow_redirects=False)
    assert res.status_code == 303 and res.headers["location"] == "/_gateway/admin/nodes/page"
    assert p.assignments() == pinned(USER_A, "n2")
    res = p.client.post("/_gateway/admin/nodes/enable", data={"node_id": "n2", "enabled": "0"}, headers=admin(),
                        follow_redirects=False)
    assert res.status_code == 303 and p.map.node("n2").enabled is False
    busy = coordinator(ceiling=1)
    busy.acquire(holder=holder_of(USER_B), job_id="j", profile_id="p")
    p2 = Primary(tmp_path / "b", assignments=pinned(USER_B, "local"), coordinator=busy)
    res = p2.client.post("/_gateway/admin/nodes/move", data={"email": USER_B, "to": "n2"}, headers=admin(),
                         follow_redirects=False)
    assert res.status_code == 409                       # a refusal is shown, not swallowed by a redirect


def test_single_node_has_no_admin_nodes_routes(tmp_path):
    p = Primary(tmp_path, nodes=False)
    res = p.client.get("/_gateway/admin/nodes", headers=admin())
    assert res.status_code == 200 and res.json()["path"] == "/_gateway/admin/nodes"   # proxied to the child


def test_no_request_is_routed_while_a_move_runs(tmp_path):
    from src.web_gateway.nodes import MOVING_MESSAGE

    p = Primary(tmp_path, assignments=pinned(USER_A, "local"), coordinator=coordinator())
    assert p.map.begin_move(H_A) is True
    res = p.client.get("/", headers=jwt_headers(token(USER_A)))
    assert res.status_code == 503 and MOVING_MESSAGE in res.text.replace("&#x27;", "'") and p.kids.calls == []
    assert move(p, USER_A, "n2").status_code == 409                 # a second move of the same buyer waits
    p.map.end_move(H_A)
    assert p.client.get("/", headers=jwt_headers(token(USER_A))).status_code == 200


def test_move_refused_when_the_pin_changed_during_the_idle_check(tmp_path):
    holder_map = {}

    class Racing:
        def holder_busy(self, holder):
            holder_map["map"]._assignments[holder] = "n2"      # a pin changed meanwhile (simulated)
            return {"busy": False}

    p = Primary(tmp_path, assignments=pinned(USER_A, "local"), coordinator=Racing())
    holder_map["map"] = p.map
    res = move(p, USER_A, "n2")
    assert res.status_code == 409 and "changed" in res.json()["error"] and p.kids.stopped == []
    assert p.map.begin_move(H_A) is True                               # the flag was released


def test_a_failed_stop_is_reported_not_hidden(tmp_path):
    def call(method, url, *, jwt, params=None, body=None):
        return (200, {"busy": False}) if method == "GET" else (500, {})

    p = Primary(tmp_path, assignments=pinned(USER_A, "n2"), node_call=call, coordinator=coordinator())
    res = move(p, USER_A, "local")
    assert res.status_code == 200 and res.json()["stopped"] is False
    assert "did not confirm" in res.json()["warning"] and p.assignments() == pinned(USER_A, "local")
    p2 = Primary(tmp_path / "f", assignments=pinned(USER_A, "n2"), node_call=call, coordinator=coordinator())
    form = p2.client.post("/_gateway/admin/nodes/move", data={"email": USER_A, "to": "local"}, headers=admin(),
                          follow_redirects=False)
    assert form.status_code == 200 and form.json()["stopped"] is False    # shown, not a silent redirect

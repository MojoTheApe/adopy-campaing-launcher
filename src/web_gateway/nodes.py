"""ACL-3184 (ACL-3098 PR3): several computers ("nodes") behind one public address.

The primary node (gateway + Cloudflare Tunnel) pins every employee to one node and routes all of
their requests there. The pin never changes on its own: a node that is down gives its employees a
503 page; nothing is moved, re-pinned or started elsewhere. Only the admin moves an employee.

`<web-root>\\gateway\\nodes.json` (primary only)::

    {"nodes": [{"id": "local", "label": "Main server", "url": "local", "enabled": true},
               {"id": "<node-id>", "label": "<label>", "url": "http://<private-ip>:<port>", "enabled": true}],
     "assignments": {"<sha256(email)[:16]>": "<node-id>"},
     "default_policy": "most_free_slots"}

No file, or no node other than this computer, = single-node mode (routing exactly as before).
The file keeps hashes, never emails; it is written whole and atomically; unknown keys are kept.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from src.web_gateway.config import ConfigError, node_id_ok

log = logging.getLogger(__name__)

LOCAL_URL = "local"
MOST_FREE = "most_free_slots"
POLL_S = 5.0
FETCH_TIMEOUT_S = 3.0
#: A node is down when its /health has not answered ok for longer than this.
DOWN_AFTER_S = 10.0
HOLDER_RE = re.compile(r"^[0-9a-f]{16}$")
#: Set once the existing employee folders of the primary were pinned to it (M7).
EXISTING_PINNED = "existing_pinned"

NO_NODE_MESSAGE = "No workspace server is available right now. Tell the admin."
MOVING_MESSAGE = "Your workspace is being moved to another server. Try again in a minute."
UNKNOWN_LABEL = "unknown server"


def node_down_message(label: str) -> str:
    """D7: exact text of the page an employee sees when their node is down."""
    return (f"Your workspace server ({label}) is not available right now. Your drafts and accounts are on it; "
            "nothing was moved. Try again in a few minutes or tell the admin.")


def check_node_url(raw: Any) -> str:
    """`http://<private-ip>:<port>`: http only, an IP literal of the local network, an explicit port, no path."""
    text = str(raw or "").strip()
    parts = urlsplit(text)
    if parts.scheme != "http" or parts.username or parts.password or parts.query or parts.fragment:
        raise ConfigError("node url must be http://<private-ip>:<port>")
    if parts.path not in ("", "/"):
        raise ConfigError("node url must not have a path")
    try:
        ip = ipaddress.ip_address(parts.hostname or "")
        port = parts.port
    except ValueError:
        raise ConfigError("node url must use the node's local network IP address and port") from None
    if port is None:
        raise ConfigError("node url must name the port")
    if ip.is_unspecified or ip.is_link_local or ip.is_multicast or not (ip.is_private or ip.is_loopback):
        raise ConfigError("node url must point to a private (local network) address")
    host = f"[{ip}]" if ip.version == 6 else str(ip)
    return f"http://{host}:{port}"


@dataclass(frozen=True)
class Node:
    id: str
    label: str
    url: str
    enabled: bool = True

    @property
    def local(self) -> bool:
        return self.url == LOCAL_URL


class RouteError(Exception):
    """This request cannot be routed: the status and the text of the page."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class NodeMap:
    """`nodes.json` in memory. Thread-safe; every change is saved before it is used."""

    def __init__(self, path: Path, local_id: str, raw: dict[str, Any], nodes: list[Node],
                 assignments: dict[str, str], policy: str, exists: bool) -> None:
        self.path = Path(path)
        self.local_id = local_id
        self._raw = raw
        self._nodes = nodes
        self._assignments = assignments
        self.policy = policy
        self.exists = exists
        # Reentrant: `route` decides under it and asks NodeHealth for free slots.
        self.lock = threading.RLock()
        #: Employees an admin is moving right now: no request is routed for them until the move ends.
        self._moving: set[str] = set()

    # ── loading and saving ──────────────────────────────────────────────

    @classmethod
    def load(cls, path: Path, local_id: str, *, users_dir: Path | None = None) -> "NodeMap":
        """Read and check the file. No file = single node. A bad file = ConfigError (the gateway does not start)."""
        path = Path(path)
        if not path.is_file():
            return cls(path, local_id, {}, [Node(local_id, "This server", LOCAL_URL)], {}, MOST_FREE, False)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise ConfigError(f"{path.name} is not valid JSON") from exc
        if not isinstance(raw, dict):
            raise ConfigError(f"{path.name} must hold an object")
        nodes: list[Node] = []
        seen: set[str] = set()
        for item in raw.get("nodes") or []:
            if not isinstance(item, dict):
                raise ConfigError("every node in nodes.json must be an object")
            nid = node_id_ok(item.get("id"))
            if nid in seen:
                raise ConfigError(f"node id {nid!r} is listed twice")
            seen.add(nid)
            url = str(item.get("url") or "").strip()
            if nid == local_id:
                if url not in ("", LOCAL_URL):
                    raise ConfigError("this server's own node must have url \"local\"")
                url = LOCAL_URL
            else:
                url = check_node_url(url)
            enabled = item.get("enabled", True)
            if not isinstance(enabled, bool):
                raise ConfigError("node enabled must be true or false")
            label = str(item.get("label") or nid).strip()[:80] or nid
            nodes.append(Node(nid, label, url, enabled))
        if local_id not in seen:
            nodes.insert(0, Node(local_id, "This server", LOCAL_URL))
        else:   # this server first: ties go to it
            nodes.sort(key=lambda n: 0 if n.id == local_id else 1)
        assignments_raw = raw.get("assignments", {})
        if assignments_raw is None:
            assignments_raw = {}
        if not isinstance(assignments_raw, dict):
            raise ConfigError("assignments in nodes.json must be an object")
        assignments: dict[str, str] = {}
        for holder, nid in assignments_raw.items():
            if not HOLDER_RE.match(str(holder)):
                raise ConfigError("assignments in nodes.json must use employee hashes, not emails")
            assignments[str(holder)] = str(nid)
        policy = str(raw.get("default_policy") or MOST_FREE).strip()
        if policy != MOST_FREE:
            fixed = policy.split(":", 1)
            if len(fixed) != 2 or fixed[0] != "fixed" or fixed[1] not in {n.id for n in nodes}:
                raise ConfigError('default_policy must be "most_free_slots" or "fixed:<node id>"')
        found = cls(path, local_id, raw, nodes, assignments, policy, True)
        if users_dir is not None and not raw.get(EXISTING_PINNED):
            found._pin_existing(Path(users_dir))
        return found

    def _pin_existing(self, users_dir: Path) -> None:
        """M7: employees who already have a folder on this server stay on it (once, on the first load)."""
        with self.lock:
            if users_dir.is_dir():
                for entry in users_dir.iterdir():
                    if entry.is_dir() and HOLDER_RE.match(entry.name):
                        self._assignments.setdefault(entry.name, self.local_id)
            self._raw[EXISTING_PINNED] = True
            self._save_locked()

    def _save_locked(self) -> None:
        data = dict(self._raw)
        data["nodes"] = [self._node_raw(n) for n in self._nodes]
        data["assignments"] = dict(sorted(self._assignments.items()))
        data["default_policy"] = self.policy
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            os.replace(tmp, self.path)
        finally:
            if tmp.exists():
                tmp.unlink()
        self._raw = data
        self.exists = True

    def _node_raw(self, node: Node) -> dict[str, Any]:
        old = next((dict(item) for item in self._raw.get("nodes") or []
                    if isinstance(item, dict) and item.get("id") == node.id), {})
        old.update({"id": node.id, "label": node.label, "url": node.url, "enabled": node.enabled})
        return old

    # ── reading ─────────────────────────────────────────────────────────

    @property
    def multi(self) -> bool:
        """More than this server is configured: routing between nodes is on."""
        return any(not n.local for n in self._nodes)

    def nodes(self) -> list[Node]:
        with self.lock:
            return list(self._nodes)

    def node(self, node_id: str) -> Node | None:
        with self.lock:
            return next((n for n in self._nodes if n.id == node_id), None)

    def assignment(self, holder: str) -> str | None:
        with self.lock:
            return self._assignments.get(holder)

    def assignments(self) -> dict[str, str]:
        with self.lock:
            return dict(self._assignments)

    # ── changes ─────────────────────────────────────────────────────────

    def assign(self, holder: str, node_id: str) -> None:
        if not HOLDER_RE.match(holder):
            raise ValueError("holder must be an employee hash")
        with self.lock:
            old = self._assignments.get(holder)
            self._assignments[holder] = node_id
            try:
                self._save_locked()
            except Exception:
                if old is None:
                    self._assignments.pop(holder, None)
                else:
                    self._assignments[holder] = old
                raise

    def begin_move(self, holder: str) -> bool:
        """Mark a move as running (False: another move of this employee is running)."""
        with self.lock:
            if holder in self._moving:
                return False
            self._moving.add(holder)
            return True

    def end_move(self, holder: str) -> None:
        with self.lock:
            self._moving.discard(holder)

    def assign_if(self, holder: str, expected: str | None, node_id: str) -> bool:
        """Compare-and-set: pin to `node_id` only if the pin is still `expected` (False: it changed)."""
        with self.lock:
            if self._assignments.get(holder) != expected:
                return False
            self.assign(holder, node_id)
            return True

    def set_enabled(self, node_id: str, enabled: bool) -> bool:
        with self.lock:
            for i, n in enumerate(self._nodes):
                if n.id == node_id:
                    old = self._nodes[i]
                    self._nodes[i] = Node(n.id, n.label, n.url, bool(enabled))
                    try:
                        self._save_locked()
                    except Exception:
                        self._nodes[i] = old
                        raise
                    return True
            return False

    def route(self, holder: str, health: "NodeHealth") -> Node:
        """The node of this employee; a new employee is pinned by the policy (read-decide-write under the lock).

        RouteError: pinned to a node that no longer exists, or no node can take a new employee.
        """
        with self.lock:
            if holder in self._moving:
                raise RouteError(503, MOVING_MESSAGE)
            nid = self._assignments.get(holder)
            if nid is not None:
                node = next((n for n in self._nodes if n.id == nid), None)
                if node is None:
                    raise RouteError(503, node_down_message(UNKNOWN_LABEL))
                return node
            node = pick_node(self._nodes, health, self.policy)
            if node is None:
                raise RouteError(503, NO_NODE_MESSAGE)
            self._assignments[holder] = node.id
            try:
                self._save_locked()
            except Exception:
                self._assignments.pop(holder, None)
                raise
            log.info("Employee %s pinned to node %s", holder, node.id)
            return node


def pick_node(nodes: list[Node], health: "NodeHealth", policy: str) -> Node | None:
    """Node for a new employee: enabled and up; most free slots (ties: order in the file), or the fixed one."""
    candidates = [n for n in nodes if n.enabled and health.is_up(n.id)]
    if policy.startswith("fixed:"):
        want = policy.split(":", 1)[1]
        return next((n for n in candidates if n.id == want), None)
    best: Node | None = None
    best_free = -1
    for node in candidates:
        free = health.free_slots(node.id)
        free = -1 if free is None else int(free)
        if best is None or free > best_free:
            best, best_free = node, free
    return best


Fetch = Callable[[str], dict[str, Any]]


def _default_fetch(url: str) -> dict[str, Any]:
    import httpx

    with httpx.Client(timeout=FETCH_TIMEOUT_S, trust_env=False, follow_redirects=False) as client:
        resp = client.get(url)
        resp.raise_for_status()
        data = resp.json()
    return data if isinstance(data, dict) else {}


class NodeHealth:
    """Last known state of every remote node (polled `GET <url>/health`); this server is always up.

    Routing reads only this cache: a slow node never blocks a request of another employee.
    """

    def __init__(self, node_map: NodeMap, *, local_free: Callable[[], int | None] = lambda: None,
                 fetch: Fetch = _default_fetch, clock: Callable[[], float] = time.monotonic) -> None:
        self._map = node_map
        self._local_free = local_free
        self._fetch = fetch
        self._clock = clock
        self._lock = threading.Lock()
        self._state: dict[str, dict[str, Any]] = {}
        self.last_poll: float | None = None

    def _is_local(self, node_id: str) -> bool:
        # No map lock: this runs on the event loop, and `route` holds the lock while it writes the file.
        return node_id == self._map.local_id

    def is_up(self, node_id: str) -> bool:
        if self._is_local(node_id):
            return True
        with self._lock:
            st = self._state.get(node_id)
            if not st or st.get("failed") or st.get("ok_at") is None:
                return False
            return self._clock() - st["ok_at"] <= DOWN_AFTER_S

    def free_slots(self, node_id: str) -> int | None:
        if self._is_local(node_id):
            try:
                return self._local_free()
            except Exception:
                log.exception("Could not read this server's free profile slots")
                return None
        with self._lock:
            return (self._state.get(node_id) or {}).get("free_slots")

    def info(self, node_id: str) -> dict[str, Any]:
        with self._lock:
            st = dict(self._state.get(node_id) or {})
        return {"version": st.get("version"), "free_slots": self.free_slots(node_id), "up": self.is_up(node_id)}

    def mark_down(self, node_id: str) -> None:
        """A connection to the node failed: down at once (the next good poll brings it back)."""
        with self._lock:
            self._state.setdefault(node_id, {})["failed"] = True

    def poll_once(self) -> None:
        """All nodes at once: a hanging node never delays (and falsely downs) another one."""
        remote = [n for n in self._map.nodes() if not n.local]
        threads = [threading.Thread(target=self._poll_node, args=(n,), name=f"acl-node-health-{n.id}", daemon=True)
                   for n in remote]
        for t in threads:
            t.start()
        for t in threads:
            t.join(FETCH_TIMEOUT_S + 2.0)
        self.last_poll = self._clock()

    def _poll_node(self, node: Node) -> None:
        try:
            data = self._fetch(node.url + "/health")
            ok = data.get("ok") is True and data.get("mode") == "node"
            free = data.get("free_slots")
            free = int(free) if isinstance(free, int) and not isinstance(free, bool) else None
        except Exception as exc:
            log.warning("Node %s did not answer its health check: %s", node.id, type(exc).__name__)
            ok, data, free = False, {}, None
        with self._lock:
            st = self._state.setdefault(node.id, {})
            if ok:
                st.update({"ok_at": self._clock(), "failed": False, "free_slots": free,
                           "version": str(data.get("version") or "")})
            else:
                st["failed"] = True

    def run(self, stop: threading.Event, interval_s: float = POLL_S) -> None:
        """Poll until `stop`; an error in one round is logged and the next round runs (never dies)."""
        while not stop.is_set():
            try:
                self.poll_once()
            except Exception:
                log.exception("Node health check round failed")
            stop.wait(interval_s)

    def start(self, stop: threading.Event, interval_s: float = POLL_S) -> threading.Thread:
        thread = threading.Thread(target=self.run, args=(stop, interval_s), name="acl-node-health", daemon=True)
        thread.start()
        return thread

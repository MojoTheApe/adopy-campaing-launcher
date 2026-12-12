"""ACL-3184: pinning employees to nodes and node health (fake clock and fake health fetch, no network)."""
from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from src.web_gateway import nodes as nd
from src.web_gateway.nodes import NodeHealth, NodeMap, RouteError, node_down_message, pick_node
from src.web_gateway.slots import SlotCoordinator
from src.web.profile_slots import KEPT_CONVENIENCE, KEPT_PROBLEM, KEPT_REVIEW

# placeholder-lookalike: private-network fixtures, never a real machine
URL_A, URL_B = "http://10.0.0.5:9400", "http://10.0.0.6:9400"
HOLDER = "a" * 16


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class Fleet:
    """Fake /health answers per node url."""

    def __init__(self) -> None:
        self.free: dict[str, int] = {}
        self.down: set[str] = set()
        self.calls: list[str] = []

    def __call__(self, url: str) -> dict:
        self.calls.append(url)
        base = url.rsplit("/health", 1)[0]
        if base in self.down:
            raise OSError("connection refused")
        return {"app": "ACL-Web", "ok": True, "mode": "node", "node_id": "x", "version": "v1",
                "free_slots": self.free.get(base, 0)}


def setup(tmp_path: Path, *, local_free=0, policy="most_free_slots", nodes=None, assignments=None):
    path = tmp_path / "nodes.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"nodes": nodes or [{"id": "na", "label": "Node A", "url": URL_A},
                                                   {"id": "nb", "label": "Node B", "url": URL_B}],
                                "assignments": assignments or {}, "default_policy": policy}), encoding="utf-8")
    m = NodeMap.load(path, "local")
    clock, fleet = Clock(), Fleet()
    local = {"free": local_free}
    health = NodeHealth(m, local_free=lambda: local["free"], fetch=fleet, clock=clock)
    return m, health, fleet, clock, local, path


def test_first_login_pins_to_most_free_slots_and_stays(tmp_path):
    m, health, fleet, _, _, path = setup(tmp_path)
    fleet.free = {URL_A: 2, URL_B: 9}
    health.poll_once()
    assert m.route(HOLDER, health).id == "nb"
    assert json.loads(path.read_text(encoding="utf-8"))["assignments"] == {HOLDER: "nb"}
    fleet.free = {URL_A: 5, URL_B: 0}
    health.poll_once()
    assert m.route(HOLDER, health).id == "nb"          # sticky


def test_tie_goes_to_file_order_this_server_first(tmp_path):
    m, health, fleet, *_ = setup(tmp_path, local_free=3)
    fleet.free = {URL_A: 3, URL_B: 3}
    health.poll_once()
    assert m.route(HOLDER, health).id == "local"
    m2, health2, fleet2, *_ = setup(tmp_path / "x", local_free=0)
    fleet2.free = {URL_A: 3, URL_B: 3}
    health2.poll_once()
    assert m2.route(HOLDER, health2).id == "na"


def test_fixed_policy_and_no_fallback(tmp_path):
    m, health, fleet, *_ = setup(tmp_path, local_free=30, policy="fixed:nb")
    fleet.free = {URL_A: 9, URL_B: 0}
    health.poll_once()
    assert m.route(HOLDER, health).id == "nb"
    m2, health2, fleet2, *_ = setup(tmp_path / "x", local_free=30, policy="fixed:nb")
    fleet2.down = {URL_B}
    health2.poll_once()
    with pytest.raises(RouteError) as err:
        m2.route(HOLDER, health2)
    assert err.value.status == 503 and err.value.message == nd.NO_NODE_MESSAGE
    assert m2.assignment(HOLDER) is None


def test_disabled_node_gets_no_new_buyers_but_keeps_pinned(tmp_path):
    m, health, fleet, *_ = setup(tmp_path, assignments={HOLDER: "nb"})
    fleet.free = {URL_A: 1, URL_B: 9}
    health.poll_once()
    m.set_enabled("nb", False)
    assert m.route(HOLDER, health).id == "nb"
    assert m.route("b" * 16, health).id == "na"


def test_down_node_excluded_from_new_pins(tmp_path):
    m, health, fleet, *_ = setup(tmp_path)
    fleet.free = {URL_A: 1, URL_B: 9}
    fleet.down = {URL_B}
    health.poll_once()
    assert m.route(HOLDER, health).id == "na"


def test_pinned_to_a_down_node_still_routes_there(tmp_path):
    """The caller shows the 503 page: route() never re-pins."""
    m, health, fleet, *_ = setup(tmp_path, assignments={HOLDER: "nb"})
    fleet.down = {URL_B}
    health.poll_once()
    assert m.route(HOLDER, health).id == "nb" and not health.is_up("nb")


def test_health_down_after_10s_without_ok(tmp_path):
    m, health, fleet, clock, *_ = setup(tmp_path)
    health.poll_once()
    clock.t += 9
    assert health.is_up("na")
    clock.t += 2
    assert not health.is_up("na")
    health.poll_once()
    assert health.is_up("na")


def test_no_answer_yet_is_down_and_this_server_is_always_up(tmp_path):
    m, health, *_ = setup(tmp_path)
    assert not health.is_up("na") and health.is_up("local") and not health.is_up("missing")


def test_mark_down_until_the_next_good_poll(tmp_path):
    m, health, *_ = setup(tmp_path)
    health.poll_once()
    health.mark_down("na")
    assert not health.is_up("na")
    health.poll_once()
    assert health.is_up("na")


@pytest.mark.parametrize("answer", [{"ok": False, "mode": "node"}, {"ok": True}, {"ok": True, "mode": "primary"},
                                    {"ok": "yes", "mode": "node"}])
def test_health_answer_must_be_an_ok_node(tmp_path, answer):
    m, health, *_ = setup(tmp_path)
    health._fetch = lambda url: answer
    health.poll_once()
    assert not health.is_up("na")


def test_concurrent_first_requests_pin_once(tmp_path, monkeypatch):
    m, health, fleet, *_ = setup(tmp_path)
    fleet.free = {URL_A: 9, URL_B: 1}
    health.poll_once()
    saves: list[int] = []
    real = m._save_locked

    def counting():
        saves.append(1)
        real()

    monkeypatch.setattr(m, "_save_locked", counting)
    got: list[str] = []
    start = threading.Barrier(20)

    def go():
        start.wait()
        got.append(m.route(HOLDER, health).id)

    threads = [threading.Thread(target=go) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert got == ["na"] * 20 and len(saves) == 1


def test_assignment_to_removed_node_is_503_not_repin(tmp_path):
    m, health, fleet, *_ = setup(tmp_path, assignments={HOLDER: "gone"})
    health.poll_once()
    with pytest.raises(RouteError) as err:
        m.route(HOLDER, health)
    assert err.value.status == 503 and err.value.message == node_down_message("unknown server")
    assert m.assignment(HOLDER) == "gone"


def test_no_eligible_node_is_503(tmp_path):
    m, health, fleet, *_ = setup(tmp_path, nodes=[{"id": "local", "url": "local", "enabled": False},
                                                  {"id": "na", "url": URL_A}])
    fleet.down = {URL_A}
    health.poll_once()
    with pytest.raises(RouteError) as err:
        m.route(HOLDER, health)
    assert err.value.message == nd.NO_NODE_MESSAGE


def test_a_failing_health_round_never_kills_the_poller(tmp_path):
    m, health, fleet, *_ = setup(tmp_path)
    rounds = {"n": 0}
    stop = threading.Event()

    def boom():
        rounds["n"] += 1
        if rounds["n"] >= 3:
            stop.set()
        raise RuntimeError("bug")

    health.poll_once = boom
    thread = health.start(stop, interval_s=0.01)
    thread.join(timeout=5)
    assert rounds["n"] >= 3 and not thread.is_alive()


def test_local_free_slots_error_is_unknown_not_a_crash(tmp_path):
    m, health, fleet, *_ = setup(tmp_path)

    def broken():
        raise RuntimeError("bug")

    health._local_free = broken
    assert health.free_slots("local") is None
    assert pick_node(m.nodes(), health, "most_free_slots").id == "local"


# ── coordinator helpers ─────────────────────────────────────────────────

def coordinator(ceiling=3):
    return SlotCoordinator(ceiling=ceiling, memory=lambda: None, measure=lambda ids: {},
                           settings=lambda: __import__("src.web.profile_slots", fromlist=["SlotSettings"]).SlotSettings(),
                           reattach_grace_s=0)


def test_free_slots_counts_review_window_as_used():
    c = coordinator(ceiling=3)
    assert c.free_slots() == 3
    g1 = c.acquire(holder="h1", job_id="j1", profile_id="p1")
    assert g1["granted"] and c.free_slots() == 2
    c.warm(g1["lease_id"], kind=KEPT_REVIEW)
    assert c.free_slots() == 2
    g2 = c.acquire(holder="h1", job_id="j2", profile_id="p2")
    c.warm(g2["lease_id"], kind=KEPT_CONVENIENCE)
    assert c.free_slots() == 2


@pytest.mark.parametrize("kind,busy", [(KEPT_REVIEW, True), (KEPT_PROBLEM, True), (KEPT_CONVENIENCE, False)])
def test_holder_busy_by_window_kind(kind, busy):
    c = coordinator()
    g = c.acquire(holder="h1", job_id="j1", profile_id="p1")
    assert c.holder_busy("h1") == {"busy": True, "running": 1, "waiting": 0, "kept": 0, "holds": 0}
    c.warm(g["lease_id"], kind=kind)
    assert c.holder_busy("h1")["busy"] is busy
    assert c.holder_busy("other")["busy"] is False


def test_holder_busy_counts_a_held_convenience_window_and_a_waiting_request():
    c = coordinator(ceiling=1)
    g = c.acquire(holder="h1", job_id="j1", profile_id="p1")
    c.warm(g["lease_id"], kind=KEPT_CONVENIENCE, held=True)
    assert c.holder_busy("h1")["kept"] == 1
    c2 = coordinator(ceiling=1)
    c2.acquire(holder="h1", job_id="j1", profile_id="p1")
    assert c2.acquire(holder="h2", job_id="j2", profile_id="p2")["granted"] is False   # ceiling 1: waits
    c = c2
    assert c.holder_busy("h2") == {"busy": True, "running": 0, "waiting": 1, "kept": 0, "holds": 0}


def test_nodes_are_polled_in_parallel_so_a_hanging_node_never_downs_another(tmp_path):
    import time as _time

    m, health, fleet, clock, *_ = setup(tmp_path, nodes=[{"id": "na", "url": URL_A}, {"id": "nb", "url": URL_B},
                                                         {"id": "nc", "url": "http://127.0.0.3:9471"}])
    real = health._fetch

    def fetch(url):
        if not url.startswith("http://127.0.0.3"):
            _time.sleep(0.8)                         # two hanging nodes
            raise OSError("timed out")
        return real(url)

    health._fetch = fetch
    t0 = _time.monotonic()
    health.poll_once()
    assert _time.monotonic() - t0 < 1.5              # not 0.8 + 0.8
    assert health.is_up("nc") and not health.is_up("na") and not health.is_up("nb")


def test_is_up_never_waits_for_the_map_lock(tmp_path):
    m, health, *_ = setup(tmp_path)
    health.poll_once()
    done = []
    with m.lock:                                     # e.g. route() writing the file
        t = threading.Thread(target=lambda: done.append((health.is_up("na"), health.is_up("local"))))
        t.start()
        t.join(2)
    assert done == [(True, True)]

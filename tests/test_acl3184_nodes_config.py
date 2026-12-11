"""ACL-3184: node-mode settings in gateway.json and nodes.json (load, check, atomic save)."""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest

from src.web_gateway import nodes as nd
from src.web_gateway.config import ConfigError, load_config
from src.web_gateway.nodes import Node, NodeHealth, NodeMap, check_node_url

HOLDER_A = "a" * 16
HOLDER_B = "b" * 16
# placeholder-lookalike: private-network fixtures, never a real machine
NODE_URL = "http://10.0.0.5:9400"


def gateway_json(tmp_path: Path, **data) -> Path:
    root = tmp_path / "web"
    (root / "gateway").mkdir(parents=True, exist_ok=True)
    (root / "gateway" / "gateway.json").write_text(json.dumps(data), encoding="utf-8")
    return root


def load(tmp_path, **data):
    root = gateway_json(tmp_path, slot_ceiling=4, **data)
    return load_config(web_root=root, desktop_dir=tmp_path / "desktop-acl")


# ── gateway.json ────────────────────────────────────────────────────────

def test_defaults_are_primary_on_loopback(tmp_path):
    cfg = load(tmp_path)
    assert (cfg.mode, cfg.node_id, cfg.bind_host, cfg.allowed_peers) == ("primary", "local", "127.0.0.1", ())
    assert cfg.nodes_path == cfg.web_root / "gateway" / "nodes.json"


def test_node_mode_requires_allowed_peers(tmp_path):
    for peers in (None, [], "10.0.0.1"):  # placeholder-lookalike: private-network fixture
        with pytest.raises(ConfigError, match="allowed_peers"):
            load(tmp_path, mode="node", bind_host="10.0.0.5", allowed_peers=peers)  # placeholder-lookalike: fixture


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "8.8.8.8", "169.254.1.1", "node-pc", ""])
def test_node_mode_rejects_public_or_wildcard_bind(tmp_path, host):
    if host == "":
        return   # empty = default loopback, allowed
    with pytest.raises(ConfigError, match="bind_host"):
        load(tmp_path, mode="node", bind_host=host, allowed_peers=["10.0.0.1"])  # placeholder-lookalike: fixture


def test_node_mode_accepts_a_private_or_loopback_bind(tmp_path):
    # placeholder-lookalike: private-network fixtures
    cfg = load(tmp_path, mode="node", bind_host="10.0.0.5", allowed_peers=["10.0.0.1", "::ffff:10.0.0.2"])
    assert cfg.is_node and cfg.bind_host == "10.0.0.5"  # placeholder-lookalike: fixture
    assert cfg.allowed_peers == ("10.0.0.1", "10.0.0.2")  # placeholder-lookalike: fixture
    assert load(tmp_path, mode="node", bind_host="127.0.0.2", allowed_peers=["127.0.0.1"]).bind_host == "127.0.0.2"


@pytest.mark.parametrize("peer", ["8.8.8.8", "0.0.0.0", "primary-pc"])
def test_node_mode_rejects_public_peers(tmp_path, peer):
    with pytest.raises(ConfigError, match="allowed_peers"):
        load(tmp_path, mode="node", allowed_peers=[peer])


def test_primary_mode_keeps_loopback_only(tmp_path):
    with pytest.raises(ConfigError, match="loopback"):
        load(tmp_path, bind_host="10.0.0.5")  # placeholder-lookalike: fixture
    assert load(tmp_path, allowed_peers=["10.0.0.1"]).allowed_peers == ()  # placeholder-lookalike: ignored


@pytest.mark.parametrize("bad", [{"mode": "edge"}, {"node_id": "a b"}, {"node_id": ""}, {"node_id": "x" * 33}])
def test_bad_mode_or_node_id_refused(tmp_path, bad):
    with pytest.raises(ConfigError):
        load(tmp_path, **bad)


# ── nodes.json ──────────────────────────────────────────────────────────

def write_nodes(path: Path, **data) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_missing_nodes_file_is_single_node(tmp_path):
    m = NodeMap.load(tmp_path / "nodes.json", "local")
    assert m.exists is False and m.multi is False
    assert [(n.id, n.local) for n in m.nodes()] == [("local", True)]
    assert not (tmp_path / "nodes.json").exists()


@pytest.mark.parametrize("url", ["https://10.0.0.5:9400", "http://node-pc:9400", "http://10.0.0.5:9400/x",
                                 "http://8.8.8.8:9400", "http://10.0.0.5", "http://user@10.0.0.5:9400",
                                 "http://0.0.0.0:9400", "http://10.0.0.5:9400/?a=1"])  # placeholder-lookalike: fixtures
def test_invalid_node_url_refused(tmp_path, url):
    with pytest.raises(ConfigError):
        check_node_url(url)
    with pytest.raises(ConfigError):
        NodeMap.load(write_nodes(tmp_path / "nodes.json", nodes=[{"id": "n2", "url": url}]), "local")


def test_valid_node_url_is_normalised():
    assert check_node_url("http://10.0.0.5:9400/") == NODE_URL
    assert check_node_url("http://127.0.0.2:9471") == "http://127.0.0.2:9471"


def test_local_node_added_first_when_missing(tmp_path):
    m = NodeMap.load(write_nodes(tmp_path / "nodes.json", nodes=[{"id": "n2", "label": "Second", "url": NODE_URL}]),
                     "local")
    assert [n.id for n in m.nodes()] == ["local", "n2"] and m.multi is True
    assert m.node("local").local and not m.node("n2").local


def test_local_node_moved_first_and_keeps_local_url(tmp_path):
    path = write_nodes(tmp_path / "nodes.json", nodes=[{"id": "n2", "url": NODE_URL}, {"id": "main", "url": "local"}])
    assert [n.id for n in NodeMap.load(path, "main").nodes()] == ["main", "n2"]
    with pytest.raises(ConfigError):
        NodeMap.load(write_nodes(tmp_path / "x.json", nodes=[{"id": "main", "url": NODE_URL}]), "main")


@pytest.mark.parametrize("data", [
    {"nodes": [{"id": "n2", "url": NODE_URL}, {"id": "n2", "url": NODE_URL}]},
    {"nodes": "x"}, {"nodes": [1]}, {"assignments": {"user.a@example.com": "local"}}, {"assignments": []},
    {"default_policy": "random"}, {"default_policy": "fixed:nope"},
    {"nodes": [{"id": "n2", "url": NODE_URL, "enabled": "yes"}]}])
def test_bad_nodes_file_refused(tmp_path, data):
    with pytest.raises(ConfigError):
        NodeMap.load(write_nodes(tmp_path / "nodes.json", **data), "local")


def test_not_json_refused(tmp_path):
    path = tmp_path / "nodes.json"
    path.write_text("{", encoding="utf-8")
    with pytest.raises(ConfigError):
        NodeMap.load(path, "local")


def test_save_is_atomic(tmp_path, monkeypatch):
    path = write_nodes(tmp_path / "nodes.json", nodes=[{"id": "n2", "url": NODE_URL}], assignments={HOLDER_A: "n2"})
    before = path.read_text(encoding="utf-8")
    m = NodeMap.load(path, "local")

    def broken(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(nd.os, "replace", broken)
    with pytest.raises(OSError):
        m.assign(HOLDER_B, "local")
    assert path.read_text(encoding="utf-8") == before
    assert list(tmp_path.glob("*.tmp")) == [] and list(tmp_path.glob(".*.tmp")) == []
    assert m.assignment(HOLDER_B) is None                 # memory rolled back with the file


def test_assignments_store_hash_only(tmp_path):
    path = write_nodes(tmp_path / "nodes.json", nodes=[{"id": "n2", "url": NODE_URL}])
    m = NodeMap.load(path, "local")
    m.assign(HOLDER_A, "n2")
    assert "@" not in path.read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        m.assign("user.a@example.com", "n2")


def test_unknown_keys_kept_on_save(tmp_path):
    path = write_nodes(tmp_path / "nodes.json", nodes=[{"id": "n2", "url": NODE_URL, "note": "rack 2"}],
                       owner_note="keep me")
    m = NodeMap.load(path, "local")
    m.assign(HOLDER_A, "n2")
    m.set_enabled("n2", False)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["owner_note"] == "keep me"
    assert next(n for n in data["nodes"] if n["id"] == "n2")["note"] == "rack 2"
    assert data["assignments"] == {HOLDER_A: "n2"}
    assert NodeMap.load(path, "local").node("n2").enabled is False


def test_existing_user_folders_pinned_local_on_first_load(tmp_path):
    users = tmp_path / "users"
    for name in (HOLDER_A, HOLDER_B, "not-a-holder"):
        (users / name).mkdir(parents=True)
    path = write_nodes(tmp_path / "nodes.json", nodes=[{"id": "n2", "url": NODE_URL}], assignments={HOLDER_B: "n2"})
    m = NodeMap.load(path, "local", users_dir=users)
    assert m.assignments() == {HOLDER_A: "local", HOLDER_B: "n2"}
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data[nd.EXISTING_PINNED] is True and data["assignments"][HOLDER_A] == "local"
    # once: a folder created later is not pinned by a later load
    (users / ("c" * 16)).mkdir()
    assert "c" * 16 not in NodeMap.load(path, "local", users_dir=users).assignments()


def test_concurrent_saves_leave_a_valid_file(tmp_path):
    path = write_nodes(tmp_path / "nodes.json", nodes=[{"id": "n2", "url": NODE_URL}])
    m = NodeMap.load(path, "local")
    holders = [f"{i:016x}" for i in range(40)]
    threads = [threading.Thread(target=m.assign, args=(h, "n2")) for h in holders]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert set(json.loads(path.read_text(encoding="utf-8"))["assignments"]) == set(holders)


def test_node_dataclass_local_flag():
    assert Node("x", "X", "local").local and not Node("y", "Y", NODE_URL).local


def test_nodes_file_from_gateway_json(tmp_path):
    cfg = load(tmp_path, nodes_file=str(tmp_path / "elsewhere.json"))
    assert cfg.nodes_path == tmp_path / "elsewhere.json"
    assert os.path.basename(str(NodeHealth.__module__)) == "src.web_gateway.nodes"

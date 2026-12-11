"""ACL-3173 Task 6 and B4: the gateway sweeps expired holds; children learn about several servers."""
from __future__ import annotations

import json
import threading
from pathlib import Path

from src.web_gateway import slots_server
from src.web_gateway.children import child_env, multi_node
from src.web_gateway.config import GatewayConfig
from tests.test_acl3184_node_mode import NODE_CFG, TWO_NODES, run_main


def test_gateway_ticker_sweeps_expired_holds_and_survives_errors(caplog):
    stop = threading.Event()
    rounds = []
    done = threading.Event()

    def sweep():
        rounds.append(1)
        if len(rounds) == 1:
            raise OSError("disk")
        if len(rounds) >= 3:
            done.set()
        return []

    th = slots_server.start_hold_sweeper(stop, every_s=0.01, sweep=sweep)
    assert done.wait(5)
    stop.set()
    th.join(5)
    assert len(rounds) >= 3 and "buyer hold sweep failed" in caplog.text
    assert slots_server.HOLD_SWEEP_S == 60.0


def test_gateway_main_starts_the_sweeper(tmp_path):
    assert run_main(tmp_path / "single")["sweeper"] == 1


def cfg(tmp_path, **kw):
    return GatewayConfig(web_root=tmp_path / "web", install_dir=tmp_path / "install", **kw)


def env_of(c):
    return child_env(c, email="buyer@example.com", config_dir=Path("x"), secret="s", slot_url="u",
                     slot_token="t", base={})


def write_nodes(c, data):
    c.nodes_path.parent.mkdir(parents=True, exist_ok=True)
    c.nodes_path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")


def test_single_server_child_has_no_multi_node_flag(tmp_path):
    c = cfg(tmp_path)
    assert multi_node(c) is False and "ACL_MULTI_NODE" not in env_of(c)
    write_nodes(c, {"nodes": [{"id": "local", "url": "local"}]})
    assert "ACL_MULTI_NODE" not in env_of(c)


def test_two_listed_servers_even_one_disabled_set_the_flag(tmp_path):
    c = cfg(tmp_path)
    nodes = json.loads(json.dumps(TWO_NODES))
    nodes["nodes"][1]["enabled"] = False
    write_nodes(c, nodes)
    assert env_of(c)["ACL_MULTI_NODE"] == "1"


def test_unreadable_nodes_file_counts_as_several(tmp_path):
    c = cfg(tmp_path)
    write_nodes(c, "{broken")
    assert multi_node(c) is True


def test_a_node_always_sets_the_flag_and_its_id(tmp_path):
    c = cfg(tmp_path, **{k: (tuple(v) if isinstance(v, list) else v) for k, v in NODE_CFG.items()})
    env = env_of(c)
    assert env["ACL_MULTI_NODE"] == "1" and env["ACL_NODE_ID"] == c.node_id

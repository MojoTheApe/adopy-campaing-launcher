"""ACL-3173 Task 6 and B4: the gateway sweeps expired holds; children learn about several servers."""
from __future__ import annotations

import json
import threading
from pathlib import Path

from src.web_gateway import slots_server
from src.web_gateway.children import child_env, multi_node
from src.web_gateway.config import GatewayConfig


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


def test_gateway_main_starts_and_stops_the_sweeper(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import serve_gateway
    import uvicorn

    app = SimpleNamespace(state=SimpleNamespace())
    cfg = GatewayConfig(web_root=tmp_path)
    children = SimpleNamespace(stop_all=lambda: None)
    started = []
    monkeypatch.setattr(serve_gateway, "pin_gateway_config_dir", lambda root: None)
    monkeypatch.setattr(serve_gateway, "setup_gateway_logging", lambda root: None)
    monkeypatch.setattr(serve_gateway, "build", lambda *a, **kw: (cfg, app, object(), app, children))
    monkeypatch.setattr(serve_gateway, "start_slots_server", lambda server: True)
    monkeypatch.setattr(slots_server, "start_ticker", lambda *args: None)
    monkeypatch.setattr(slots_server, "start_hold_sweeper", started.append)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **kw: None)
    assert serve_gateway.main(["--web-root", str(tmp_path)]) == 0
    assert len(started) == 1 and started[0].is_set()


def cfg(tmp_path, **kw):
    return GatewayConfig(web_root=tmp_path / "web", install_dir=tmp_path / "install", **kw)


def env_of(c):
    return child_env(c, email="buyer@example.com", config_dir=Path("x"), secret="s", slot_url="u",
                     slot_token="t", base={})


def write_nodes(c, data):
    c.gateway_dir.mkdir(parents=True, exist_ok=True)
    (c.gateway_dir / "nodes.json").write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")


def test_single_server_child_has_no_multi_node_flag(tmp_path):
    c = cfg(tmp_path)
    assert multi_node(c) is False and "ACL_MULTI_NODE" not in env_of(c)
    write_nodes(c, {"nodes": [{"id": "local", "url": "local"}]})
    assert "ACL_MULTI_NODE" not in env_of(c)


def test_two_listed_servers_even_one_disabled_set_the_flag(tmp_path):
    c = cfg(tmp_path)
    write_nodes(c, {"nodes": [{"id": "local"}, {"id": "remote", "enabled": False}]})
    assert env_of(c)["ACL_MULTI_NODE"] == "1"


def test_unreadable_nodes_file_counts_as_several(tmp_path):
    c = cfg(tmp_path)
    write_nodes(c, "{broken")
    assert multi_node(c) is True

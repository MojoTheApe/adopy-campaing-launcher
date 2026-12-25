"""ACL-3098 M4: процесс шлюза не создаёт ничего в `%LOCALAPPDATA%\\ACL` владельца.

Отдельный процесс: LOCALAPPDATA — временная папка, шлюз собирается целиком (`serve_gateway.build`),
запускает подставного ребёнка и пишет ему ключ настоящим `save_key_for`.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

SCRIPT = r"""  # linux-ok: temp LOCALAPPDATA, same on Linux
import json, os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
import serve_gateway
web_root = Path(os.environ["LOCALAPPDATA"]) / "ACL-Web"
pinned = serve_gateway.pin_gateway_config_dir(web_root)
(web_root / "shared").mkdir(parents=True, exist_ok=True)
cfg, app, coordinator, slots_app, children = serve_gateway.build(web_root)
from config.paths import config_identity
from src.web_gateway.children import Children

class Proc:
    def poll(self): return None
    def terminate(self): pass
    def wait(self, timeout=None): return 0

calls = []
def spawn(cmd, env, cwd):
    calls.append(env["ACL_CONFIG_DIR"])
    return Proc()

kids = Children(cfg, slot_url="http://127.0.0.1:9450", slot_token="t", spawn=spawn, is_free=lambda p: True,
                health=lambda p: {"app": "ACL", "ok": True, "config": config_identity(calls[-1])},
                sleep=lambda s: None)
child = kids.ensure("user.a@example.com", "user.a@example.com.9999999999." + "a" * 64, True)
refused = False
try:
    serve_gateway.build(web_root, host="0.0.0.0")
except ValueError:
    refused = True
print("RESULT " + json.dumps({"pinned": str(pinned), "child_dir": str(child.config_dir),
                              "acl_config_dir": os.environ["ACL_CONFIG_DIR"], "refused_wildcard": refused,
                              "ceiling": cfg.slot_ceiling, "port": cfg.gateway_port}))
"""


def test_full_gateway_run_creates_nothing_in_the_desktop_acl_folder(tmp_path):
    lad = tmp_path / "LocalAppData"  # linux-ok: temp LOCALAPPDATA, same on Linux
    lad.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ACL_WEB_", "ACL_SLOT_"))
           and k not in ("ACL_CONFIG_DIR",)}
    env.update({"LOCALAPPDATA": str(lad), "PYTHONIOENCODING": "utf-8"})  # linux-ok: temp LOCALAPPDATA, same on Linux
    proc = subprocess.run([sys.executable, "-c", SCRIPT], cwd=str(ROOT), env=env, capture_output=True, text=True,
                          encoding="utf-8", timeout=240)
    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT ")), None)
    assert line, proc.stdout[-2000:] + proc.stderr[-4000:]
    out = json.loads(line[len("RESULT "):])
    assert Path(out["pinned"]) == lad / "ACL-Web" / "gateway"
    assert Path(out["acl_config_dir"]) == lad / "ACL-Web" / "gateway"
    assert Path(out["child_dir"]).parent == lad / "ACL-Web" / "users"
    assert (Path(out["child_dir"]) / "user_session.json").is_file()
    assert out["refused_wildcard"] is True
    assert out["port"] == 9400
    assert not (lad / "ACL").exists(), sorted(p.name for p in (lad / "ACL").rglob("*"))


@pytest.mark.parametrize("host", ["0.0.0.0", "192.0.2.5"])
def test_gateway_entry_point_refuses_non_loopback(host):
    from src.web_gateway.slots_server import check_loopback_host

    with pytest.raises(ValueError):
        check_loopback_host(host)


def test_gateway_refuses_to_start_when_the_slot_port_is_taken():
    """A coordinator that cannot listen must stop the gateway, not leave a green /health."""
    import socket

    import uvicorn
    from fastapi import FastAPI

    import serve_gateway

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as squatter:
        squatter.bind(("127.0.0.1", 0))     # an OS-chosen port: never an owner or test port
        squatter.listen(1)
        port = squatter.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(FastAPI(), host="127.0.0.1", port=port, log_level="critical"))
        assert serve_gateway.start_slots_server(server, timeout_s=10) is False


def test_slot_server_start_waits_until_listening():
    import socket

    import uvicorn
    from fastapi import FastAPI

    import serve_gateway

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(FastAPI(), host="127.0.0.1", port=port, log_level="critical"))
    try:
        assert serve_gateway.start_slots_server(server, timeout_s=10) is True
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            pass
    finally:
        server.should_exit = True


# ── F1 (R1210K): the scheduled task runs pythonw.exe — no stdout/stderr ──

PYTHONW_SCRIPT = r"""  # linux-ok: temp LOCALAPPDATA, same on Linux
import json, logging, os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
sys.stdout = None          # what pythonw.exe gives the process
sys.stderr = None
import uvicorn
import serve_gateway
ran = {}

def fake_run(app, **kw):   # build the real uvicorn Config (that is what crashed), serve nothing
    uvicorn.Config(app, **kw)
    logging.getLogger("src.web_gateway.probe").warning("probe-warning-from-gateway")
    ran["gateway"] = True

uvicorn.run = fake_run
serve_gateway.start_slots_server = lambda server, **kw: ran.setdefault("slots", True)
web_root = Path(os.environ["LOCALAPPDATA"]) / "ACL-Web"
code = serve_gateway.main(["--web-root", str(web_root)])
Path(os.environ["RESULT_FILE"]).write_text(json.dumps({"code": code, **ran}), encoding="utf-8")
"""


def test_gateway_starts_under_pythonw_and_logs_to_a_file(tmp_path):
    lad = tmp_path / "LocalAppData"  # linux-ok: temp LOCALAPPDATA, same on Linux
    lad.mkdir()
    result = tmp_path / "result.json"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ACL_WEB_", "ACL_SLOT_"))
           and k not in ("ACL_CONFIG_DIR",)}
    env.update({"LOCALAPPDATA": str(lad), "PYTHONIOENCODING": "utf-8", "RESULT_FILE": str(result)})  # linux-ok: temp LOCALAPPDATA, same on Linux
    proc = subprocess.run([sys.executable, "-c", PYTHONW_SCRIPT], cwd=ROOT, env=env, capture_output=True,
                          text=True, timeout=120)
    assert result.is_file(), proc.stderr[-2000:]
    assert json.loads(result.read_text(encoding="utf-8")) == {"code": 0, "gateway": True, "slots": True}
    log = (lad / "ACL-Web" / "gateway" / "logs" / "gateway.log").read_text(encoding="utf-8")
    assert "probe-warning-from-gateway" in log
    assert "[gateway]" in log            # the start line printed to stderr lands in the file too
    assert not (lad / "ACL").exists()

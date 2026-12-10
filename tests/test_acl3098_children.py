"""ACL-3098: один ребёнок на сотрудника — папка, порт, секрет, перезапуск, границы.

Процессы подставные (Popen не вызывается), порты не открываются, кроме одного занятого
сокета в тесте «занятый порт пропускается».
"""
from __future__ import annotations

import json
import re
import socket
import threading
from pathlib import Path

import pytest

from config.paths import config_identity
from src.web_gateway import children as ch
from src.web_gateway.config import DENY_PORTS, ConfigError, GatewayConfig, check_web_root, load_config
from src.web_gateway.trust import AccessError

ROOT = Path(__file__).resolve().parents[1]


class FakeProc:
    def __init__(self) -> None:
        self.code = None
        self.terminated = False

    def poll(self):
        return self.code

    def terminate(self):
        self.terminated = True
        self.code = -15

    def kill(self):
        self.code = -9

    def wait(self, timeout=None):
        return self.code


class Spawner:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.lock = threading.Lock()
        self.health_config: str | None = None   # None = отпечаток верной папки

    def spawn(self, cmd, env, cwd):
        with self.lock:
            proc = FakeProc()
            self.calls.append({"cmd": cmd, "env": env, "cwd": cwd, "proc": proc})
            return proc

    def health(self, port):
        for call in self.calls:
            if call["cmd"][call["cmd"].index("--port") + 1] == str(port):
                return {"app": "ACL", "ok": True, "version": "",
                        "config": self.health_config or config_identity(call["env"]["ACL_CONFIG_DIR"])}
        return None


def make(tmp_path, *, max_children=20, free=lambda p: True, keys=None, clock=None, **cfg_kw):
    cfg = GatewayConfig(web_root=tmp_path / "web", max_children=max_children, install_dir=tmp_path / "install",
                        **cfg_kw)
    sp = Spawner()
    saved = keys if keys is not None else []
    kids = ch.Children(cfg, slot_url="http://127.0.0.1:9450", slot_token="slot-tok", spawn=sp.spawn, is_free=free,
                       health=sp.health, save_key=lambda d, k: saved.append((Path(d), k)),
                       clock=clock or (lambda: 0.0), sleep=lambda s: None, ready_timeout_s=5)
    return cfg, sp, kids, saved


def test_two_users_get_two_dirs_ports_and_secrets(tmp_path):
    cfg, sp, kids, _ = make(tmp_path)
    a = kids.ensure("User.A@example.com", "key-a", True)
    b = kids.ensure("user.b@example.com", "key-b", True)
    assert a.config_dir != b.config_dir and a.port != b.port and a.secret != b.secret
    assert len(a.secret) >= 40
    for kid in (a, b):
        assert "@" not in str(kid.config_dir) and "example" not in kid.config_dir.name
        assert kid.config_dir.parent == cfg.users_dir
        assert len(kid.config_dir.name) == 16
    assert sp.calls[0]["env"]["ACL_WEB_USER"] == "user.a@example.com"


def test_concurrent_first_requests_spawn_one_child(tmp_path):
    _, sp, kids, _ = make(tmp_path)
    barrier = threading.Barrier(8)
    got = []

    def hit():
        barrier.wait()
        got.append(kids.ensure("user.a@example.com", "key", True))

    threads = [threading.Thread(target=hit) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(sp.calls) == 1
    assert len({id(c) for c in got}) == 1


def test_port_chooser_skips_bound_and_reserved_ports(tmp_path):
    cfg = GatewayConfig(web_root=tmp_path, child_ports=(9090, 9112))
    assert ch.pick_port(cfg, set(), is_free=lambda p: True) == 9110
    assert ch.pick_port(cfg, {9110}, is_free=lambda p: p != 9111) == 9112
    assert ch.pick_port(cfg, {9110, 9112}, is_free=lambda p: p != 9111) is None
    wide = GatewayConfig(web_root=tmp_path, child_ports=(8700, 9500))
    seen = set()
    taken: set[int] = set()
    while True:
        port = ch.pick_port(wide, taken, is_free=lambda p: True)
        if port is None:
            break
        seen.add(port)
        taken.add(port)
    assert not seen & DENY_PORTS
    assert 8765 not in seen and not seen & set(range(9090, 9110))
    assert wide.gateway_port not in seen and wide.slot_port not in seen


def test_really_bound_port_is_skipped(tmp_path):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        busy = sock.getsockname()[1]
        cfg = GatewayConfig(web_root=tmp_path, child_ports=(busy, busy))
        assert ch.port_is_free(busy) is False
        assert ch.pick_port(cfg, set()) is None


def test_every_fixed_test_or_script_port_in_child_range_is_denied():
    first, last = GatewayConfig(web_root=Path(".")).child_ports
    found = set()
    for folder in ("tests", "scripts"):
        for path in (ROOT / folder).rglob("*"):
            if path.suffix not in (".py", ".ps1", ".js", ".cjs") or not path.is_file():  # linux-ok: a file name as data
                continue
            if path.name.startswith("test_acl3098_"):
                continue    # эти тесты сами задают диапазон ребёнка
            for m in re.finditer(r"\b(\d{4})\b", path.read_text(encoding="utf-8", errors="ignore")):
                port = int(m.group(1))
                if first <= port <= last:
                    found.add(port)
    assert found <= DENY_PORTS, sorted(found - DENY_PORTS)


def test_max_children_is_503(tmp_path):
    _, _, kids, _ = make(tmp_path, max_children=1)
    kids.ensure("user.a@example.com", "k", True)
    with pytest.raises(AccessError) as err:
        kids.ensure("user.b@example.com", "k", True)
    assert err.value.status == 503


def test_crashed_child_restarts_on_next_request_after_backoff(tmp_path):
    now = {"t": 0.0}
    _, sp, kids, _ = make(tmp_path, clock=lambda: now["t"])
    first = kids.ensure("user.a@example.com", "k", True)
    sp.calls[0]["proc"].code = 1                       # упал
    with pytest.raises(AccessError) as err:            # сразу — пауза
        kids.ensure("user.a@example.com", "k", False)
    assert err.value.status == 503
    now["t"] += 3
    again = kids.ensure("user.a@example.com", "k", False)
    assert len(sp.calls) == 2 and again.alive()
    assert again.secret != "" and again is first        # тот же сотрудник, новый процесс
    assert sp.calls[1]["env"]["ACL_WEB_CHILD_SECRET"] != sp.calls[0]["env"]["ACL_WEB_CHILD_SECRET"]


def test_health_for_another_config_dir_kills_the_child_and_is_503(tmp_path):
    _, sp, kids, _ = make(tmp_path)
    sp.health_config = "0" * 16
    with pytest.raises(AccessError) as err:
        kids.ensure("user.a@example.com", "k", True)
    assert err.value.status == 503
    assert sp.calls[0]["proc"].terminated


def test_key_is_written_before_spawn_and_again_when_fresh(tmp_path):
    keys: list = []
    _, sp, kids, _ = make(tmp_path, keys=keys)
    kid = kids.ensure("user.a@example.com", "key-1", True)
    kids.ensure("user.a@example.com", "key-1", False)
    kids.ensure("user.a@example.com", "key-2", True)
    assert keys == [(kid.config_dir, "key-1"), (kid.config_dir, "key-2")]


def test_child_env_is_clean_and_pinned(tmp_path):
    cfg = GatewayConfig(web_root=tmp_path / "web", hub_url="https://hub.invalid")
    base = {"PATH": "x", "ACL_CONFIG_DIR": "C:/elsewhere", "ACL_WEB_CHILD_SECRET": "old", "ACL_WEB_USER": "other",
            "ACL_SLOT_TOKEN": "old", "META_AD_ACCOUNT_MAP_PATH": "C:/team.csv", "ACL_BIND_HOST": "0.0.0.0"}
    env = ch.child_env(cfg, email="user.a@example.com", config_dir=tmp_path / "u", secret="s", slot_url="u",
                       slot_token="t", base=base)
    assert env["ACL_CONFIG_DIR"] == str(tmp_path / "u")
    assert env["ACL_WEB_CHILD_SECRET"] == "s" and env["ACL_WEB_USER"] == "user.a@example.com"
    assert env["ACL_SLOT_TOKEN"] == "t" and env["ACL_SHARED_ENV"] == str(cfg.shared_env)
    assert env["ACL_HUB_URL"] == "https://hub.invalid" and env["PATH"] == "x"
    assert "META_AD_ACCOUNT_MAP_PATH" not in env and "ACL_BIND_HOST" not in env


def test_child_env_inherits_only_system_variables(tmp_path):
    """Server-account values must not beat the employee's own .env (load_dotenv never overrides)."""
    cfg = GatewayConfig(web_root=tmp_path / "web")
    base = {"Path": "p", "SystemRoot": "C:/Windows", "TEMP": "t", "META_ACCESS_TOKEN": "server-token",
            "ACL_FB_BACKEND": "rpa", "MLX_TOKEN": "server", "HTTPS_PROXY": "http://proxy.invalid"}
    env = ch.child_env(cfg, email="user.a@example.com", config_dir=tmp_path / "u", secret="s", slot_url="u",
                       slot_token="t", base=base)
    assert env["Path"] == "p" and env["SystemRoot"] == "C:/Windows" and env["TEMP"] == "t"
    for leaked in ("META_ACCESS_TOKEN", "ACL_FB_BACKEND", "MLX_TOKEN", "HTTPS_PROXY"):
        assert leaked not in env


def test_failure_after_spawn_stops_the_process_and_is_503(tmp_path, monkeypatch):
    cfg, sp, kids, _ = make(tmp_path)
    monkeypatch.setattr(kids, "_wait_ready", lambda child: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(AccessError) as err:
        kids.ensure("user.a@example.com", "key", True)
    assert err.value.status == 503
    assert sp.calls[0]["proc"].terminated
    child = kids.get("user.a@example.com")
    assert child.proc is None   # the unverified process is never handed out later


def test_save_key_error_is_503_not_500(tmp_path):
    cfg = GatewayConfig(web_root=tmp_path / "web", install_dir=tmp_path / "install")
    sp = Spawner()

    def broken(d, k):
        raise OSError("disk full")

    kids = ch.Children(cfg, slot_url="u", slot_token="t", spawn=sp.spawn, is_free=lambda p: True,
                       health=sp.health, save_key=broken, clock=lambda: 0.0, sleep=lambda s: None)
    with pytest.raises(AccessError) as err:
        kids.ensure("user.a@example.com", "key", True)
    assert err.value.status == 503 and sp.calls == []


def test_spawn_command_pins_the_port_in_both_modes(tmp_path):
    install = tmp_path / "install"
    install.mkdir()
    cfg = GatewayConfig(web_root=tmp_path, install_dir=install)
    cmd = ch.spawn_command(cfg, 9405)
    assert cmd[1:] == [str(install / "serve.py"), "--no-browser", "--host", "127.0.0.1", "--port", "9405",
                       "--port-scan", "1"]
    (install / "ACL.exe").write_bytes(b"")
    assert ch.spawn_command(cfg, 9405) == [str(install / "ACL.exe"), "--server", "--no-browser", "--host",
                                           "127.0.0.1", "--port", "9405"]


def test_serve_pick_port_with_scan_one_never_drifts():
    import serve

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        busy = sock.getsockname()[1]
        with pytest.raises(SystemExit):
            serve._pick_port("127.0.0.1", busy, scan=1)


# ── web root и настройки ─────────────────────────────────────────────────

def test_web_root_inside_or_equal_to_desktop_dir_is_refused(tmp_path):
    desktop = tmp_path / "ACL"
    desktop.mkdir()
    for bad in (desktop, desktop / "web", desktop / "x" / "y"):
        with pytest.raises(ConfigError):
            check_web_root(bad, desktop)
    assert check_web_root(tmp_path / "ACL-Web", desktop) == tmp_path / "ACL-Web"
    with pytest.raises(ConfigError):
        load_config(web_root=desktop / "web", desktop_dir=desktop, total_mb=64 * 1024)


def test_default_web_root_is_not_the_desktop_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))  # linux-ok: temp LOCALAPPDATA, same on Linux
    from src.web_gateway import config as gc

    monkeypatch.setattr("config.paths.get_real_local_appdata", lambda: str(tmp_path))
    assert gc.default_web_root() == tmp_path / "ACL-Web"
    assert gc.desktop_config_dir() == tmp_path / "ACL"


def test_config_file_values_and_server_ceiling_bounds(tmp_path):
    root = tmp_path / "web"
    (root / "gateway").mkdir(parents=True)
    (root / "gateway" / "gateway.json").write_text(json.dumps({
        "public_host": "<public-host>", "team_domain": "<team>.cloudflareaccess.com", "aud": "<aud>",
        "allowed_email_domains": "Example.com, corp.test", "slot_ceiling": 32, "max_children": 10,
        "multilogin_concurrency_limit": 12}), encoding="utf-8")
    cfg = load_config(web_root=root, desktop_dir=tmp_path / "ACL", total_mb=64 * 1024)
    assert cfg.slot_ceiling == 32 and cfg.max_children == 10 and cfg.multilogin_concurrency_limit == 12
    assert cfg.allowed_email_domains == ("corp.test", "example.com")
    assert cfg.gateway_port == 9400 and cfg.child_ports == (9401, 9449) and cfg.slot_port == 9450
    (root / "gateway" / "gateway.json").write_text(json.dumps({"slot_ceiling": 33}), encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(web_root=root, desktop_dir=tmp_path / "ACL", total_mb=64 * 1024)
    (root / "gateway" / "gateway.json").write_text(json.dumps({}), encoding="utf-8")
    assert load_config(web_root=root, desktop_dir=tmp_path / "ACL", total_mb=64 * 1024).slot_ceiling == 12
    (root / "gateway" / "gateway.json").write_text(json.dumps({"gateway_port": 8765}), encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(web_root=root, desktop_dir=tmp_path / "ACL", total_mb=64 * 1024)


def test_desktop_ceiling_bounds_unchanged():
    from src.web.run_limits import CEILING_BOUNDS, SERVER_CEILING_BOUNDS

    assert CEILING_BOUNDS == (1, 8) and SERVER_CEILING_BOUNDS == (1, 32)


def test_save_key_for_writes_into_the_child_dir_only(tmp_path, monkeypatch):
    gateway_dir = tmp_path / "web" / "gateway"
    child_dir = tmp_path / "web" / "users" / "0123456789abcdef"
    monkeypatch.setenv("ACL_CONFIG_DIR", str(gateway_dir))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "LocalAppData"))  # linux-ok: temp LOCALAPPDATA, same on Linux
    from src.web import user_accounts

    path = user_accounts.save_key_for(child_dir, "user.a@example.com.1.abc")
    assert path == child_dir / "user_session.json"
    assert path.is_file()
    assert not (tmp_path / "LocalAppData" / "ACL").exists()  # linux-ok: temp LOCALAPPDATA, same on Linux
    assert sorted(p.name for p in child_dir.iterdir()) == ["user_session.json"]
    monkeypatch.setenv("ACL_CONFIG_DIR", str(child_dir))
    assert user_accounts.load_key() == "user.a@example.com.1.abc"


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="Job Object is Windows-only")
def test_children_die_with_the_gateway_process():
    """A crashed gateway must not leave orphan workspaces (a restarted one would start a second ACL per folder)."""
    import subprocess
    import sys
    import time

    import psutil

    script = (
        "import sys, time\n"
        f"sys.path.insert(0, {str(ROOT)!r})\n"
        "from src.web_gateway.children import _default_spawn\n"
        "p = _default_spawn([sys.executable, '-c', 'import time; time.sleep(120)'], None, '.')\n"
        "print(p.pid, flush=True)\n"
        "time.sleep(120)\n"
    )
    gateway = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)
    try:
        child_pid = int(gateway.stdout.readline())
        assert psutil.pid_exists(child_pid)
    finally:
        gateway.kill()   # only our own PID
        gateway.wait(timeout=10)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            if psutil.Process(child_pid).status() == psutil.STATUS_ZOMBIE:
                break
        except psutil.NoSuchProcess:
            break
        time.sleep(0.2)
    else:
        psutil.Process(child_pid).kill()   # our own grandchild: do not leak it, then fail
        pytest.fail("workspace process outlived the gateway")


# ── F4 (R1210K): a child is never outside the Job Object ────────────────

def test_no_job_means_no_child_at_all(monkeypatch):
    """Job creation fails → nothing is started (the job comes before Popen)."""
    started = []

    def broken_job():
        raise OSError("CreateJobObjectW failed")

    monkeypatch.setattr(ch, "_kill_on_close_job", broken_job)
    monkeypatch.setattr(ch.subprocess, "Popen", lambda *a, **k: started.append(a) or pytest.fail("Popen ran"))
    with pytest.raises(OSError):
        ch._default_spawn(["x"], {}, ".")
    assert started == []


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="Job Object is Windows-only")
def test_assign_failure_kills_the_started_process(monkeypatch, tmp_path):
    import sys

    import psutil

    class K32:
        def AssignProcessToJobObject(self, job, handle):  # noqa: N802 - Win32 name
            return 0

    monkeypatch.setattr(ch, "_kill_on_close_job", lambda: (K32(), 1))
    seen = []
    real_popen = ch.subprocess.Popen

    def popen(*a, **k):
        proc = real_popen(*a, **k)
        seen.append(proc)
        return proc

    monkeypatch.setattr(ch.subprocess, "Popen", popen)
    env = {"SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", ""), "ACL_CONFIG_DIR": str(tmp_path)}  # linux-ok: test skipped off Windows
    with pytest.raises(OSError):
        ch._default_spawn([sys.executable, "-c", "import time; time.sleep(60)"], env, ".")
    assert len(seen) == 1
    seen[0].wait(timeout=10)
    assert not psutil.pid_exists(seen[0].pid) or psutil.Process(seen[0].pid).status() == psutil.STATUS_ZOMBIE


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="Job Object is Windows-only")
def test_child_starts_suspended_and_is_resumed_only_inside_the_job(monkeypatch, tmp_path):
    import sys

    flags = []
    real_popen = ch.subprocess.Popen

    def popen(*a, **k):
        flags.append(k.get("creationflags", 0))
        return real_popen(*a, **k)

    monkeypatch.setattr(ch.subprocess, "Popen", popen)
    env = {"SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", ""), "ACL_CONFIG_DIR": str(tmp_path)}  # linux-ok: test skipped off Windows
    proc = ch._default_spawn([sys.executable, "-c", "print('ran')"], env, ".")
    assert proc.wait(timeout=30) == 0                      # resumed after assignment: it ran to the end
    assert flags[0] & 0x00000004                           # CREATE_SUSPENDED
    assert "ran" in (tmp_path / "logs" / "workspace.log").read_text(encoding="utf-8")


def test_spawn_error_is_503_and_nothing_is_kept(tmp_path):
    cfg = GatewayConfig(web_root=tmp_path / "web", install_dir=tmp_path / "install")

    def spawn(cmd, env, cwd):
        raise OSError("Could not tie the workspace process to the gateway")

    kids = ch.Children(cfg, slot_url="u", slot_token="t", spawn=spawn, is_free=lambda p: True,
                       health=lambda p: None, save_key=lambda d, k: None, clock=lambda: 0.0, sleep=lambda s: None)
    with pytest.raises(AccessError) as err:
        kids.ensure("user.a@example.com", "key", True)
    assert err.value.status == 503
    assert kids.get("user.a@example.com").proc is None


def test_child_log_has_no_email_and_rolls_over(tmp_path, monkeypatch):
    folder = tmp_path / "users" / ch.holder_of("user.a@example.com")
    (folder / "logs").mkdir(parents=True)
    (folder / "logs" / "workspace.log").write_bytes(b"x" * 64)
    monkeypatch.setattr(ch, "CHILD_LOG_MAX_BYTES", 32)
    out = ch._child_log({"ACL_CONFIG_DIR": str(folder)})
    out.close()
    names = sorted(p.name for p in (folder / "logs").iterdir())
    assert names == ["workspace.log", "workspace.log.1"]
    assert "example" not in str(folder)
    assert ch._child_log({}) is ch.subprocess.DEVNULL

"""ACL-3098: один процесс ACL на сотрудника.

* Папка настроек ребёнка — `<web-root>\\users\\<sha256(email)[:16]>\\`: почты в путях нет.
* Порт — первый свободный из `child_port_range`, кроме зарезервированных (`config.DENY_PORTS`),
  занятых другими детьми и любого порта, который уже слушают. Ребёнок получает ровно этот порт
  (`--port-scan 1` / `--server` у ACL.exe): порт не «уезжает».
* Секрет ребёнка — 32 случайных байта на каждый запуск, только в env и в памяти шлюза.
* Окружение чистое: ни унаследованного `ACL_CONFIG_DIR`, ни чужих `ACL_WEB_*`/`ACL_SLOT_*`.
* Готовность — `/health` ребёнка с отпечатком именно его папки настроек; иначе процесс
  останавливается и запрос получает 503.
* Упал — перезапуск при следующем запросе, с паузой между попытками. Детей больше
  `max_children` — 503 «сервер занят». Простоя-остановки в первой фазе нет.

Останавливаются только процессы, запущенные этим шлюзом (по их объекту Popen).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from src.web_gateway.config import DENY_PORTS, GatewayConfig
from src.web_gateway.trust import AccessError

log = logging.getLogger(__name__)

READY_TIMEOUT_S = 120.0
READY_POLL_S = 0.5
BACKOFF_MAX_S = 60.0
#: Переменные, которые ребёнок не наследует от шлюза: их задаёт только сам шлюз.
CLEAN_ENV_PREFIXES = ("ACL_WEB_", "ACL_SLOT_")
CLEAN_ENV_KEYS = frozenset({"ACL_CONFIG_DIR", "ACL_SHARED_ENV", "ACL_BIND_HOST", "ACL_RUNTIME_DIR",
                            "ACL_DEFER_TOKEN_PROTECTION", "META_AD_ACCOUNT_MAP_PATH"})


def holder_of(email: str) -> str:
    return hashlib.sha256(str(email or "").strip().lower().encode("utf-8")).hexdigest()[:16]


def user_dir(cfg: GatewayConfig, email: str) -> Path:
    return cfg.users_dir / holder_of(email)


def port_is_free(port: int) -> bool:
    """Никто не отвечает на 127.0.0.1:port и его можно занять."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.2)
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def pick_port(cfg: GatewayConfig, taken: set[int], *, is_free: Callable[[int], bool] = port_is_free) -> int | None:
    first, last = cfg.child_ports
    for port in range(first, last + 1):
        if port in DENY_PORTS or port in taken or port in (cfg.gateway_port, cfg.slot_port):
            continue
        if is_free(port):
            return port
    return None


def install_dir_of(cfg: GatewayConfig) -> Path:
    """Отдельная установка веб-режима (`<web-install>`); без настройки — код, из которого запущен шлюз."""
    return Path(cfg.install_dir) if cfg.install_dir else Path(__file__).resolve().parents[2]


def spawn_command(cfg: GatewayConfig, port: int) -> list[str]:
    """Команда запуска ребёнка на точном порту: ACL.exe сборки или serve.py checkout в `install_dir`."""
    install = install_dir_of(cfg)
    exe = install / "ACL.exe"
    if exe.is_file():
        return [str(exe), "--server", "--no-browser", "--host", "127.0.0.1", "--port", str(port)]
    venv_python = install / ".venv" / "Scripts" / "python.exe"
    python = str(venv_python) if venv_python.is_file() else sys.executable
    return [python, str(install / "serve.py"), "--no-browser", "--host", "127.0.0.1", "--port", str(port),
            "--port-scan", "1"]


def child_env(cfg: GatewayConfig, *, email: str, config_dir: Path, secret: str, slot_url: str,
              slot_token: str, base: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in (os.environ if base is None else base).items()
           if k not in CLEAN_ENV_KEYS and not k.startswith(CLEAN_ENV_PREFIXES)}
    env.update({
        "ACL_CONFIG_DIR": str(config_dir),
        "ACL_WEB_CHILD_SECRET": secret,
        "ACL_WEB_USER": email,
        "ACL_SHARED_ENV": str(cfg.shared_env),
        "ACL_SLOT_COORDINATOR_URL": slot_url,
        "ACL_SLOT_TOKEN": slot_token,
        "ACL_AUTO_REFRESH": "0",
        "PYTHONIOENCODING": "utf-8",
    })
    if cfg.hub_url:
        env["ACL_HUB_URL"] = cfg.hub_url
    return env


def fetch_health(port: int) -> dict[str, Any] | None:
    import urllib.request

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as res:  # noqa: S310 - loopback
            data = json.loads(res.read().decode("utf-8"))
            return data if isinstance(data, dict) else None
    except Exception:
        return None


@dataclass
class Child:
    email: str
    config_dir: Path
    port: int = 0
    secret: str = ""
    proc: Any = None
    failures: int = 0
    next_try: float = 0.0
    lock: threading.Lock = field(default_factory=threading.Lock)

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None


def _default_spawn(cmd: list[str], env: dict[str, str], cwd: str) -> Any:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(cmd, env=env, cwd=cwd, stdin=subprocess.DEVNULL, creationflags=flags)  # noqa: S603


class Children:
    def __init__(self, cfg: GatewayConfig, *, slot_url: str, slot_token: str,
                 spawn: Callable[[list[str], dict[str, str], str], Any] = _default_spawn,
                 is_free: Callable[[int], bool] = port_is_free,
                 health: Callable[[int], dict[str, Any] | None] = fetch_health,
                 save_key: Callable[[Path, str], Any] | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep,
                 ready_timeout_s: float = READY_TIMEOUT_S) -> None:
        self.cfg = cfg
        self._slot_url = slot_url
        self._slot_token = slot_token
        self._spawn = spawn
        self._is_free = is_free
        self._health = health
        if save_key is None:
            from src.web.user_accounts import save_key_for as save_key
        self._save_key = save_key
        self._clock = clock
        self._sleep = sleep
        self._ready_timeout_s = ready_timeout_s
        self._lock = threading.Lock()
        self._children: dict[str, Child] = {}

    def get(self, email: str) -> Child | None:
        with self._lock:
            return self._children.get(email.strip().lower())

    def _live_ports(self, skip: str) -> set[int]:
        return {c.port for e, c in self._children.items() if e != skip and c.alive()}

    def ensure(self, email: str, key: str, key_fresh: bool) -> Child:
        """Живой ребёнок сотрудника; первый запрос его запускает. AccessError(503) — сейчас нельзя."""
        email = email.strip().lower()
        with self._lock:
            child = self._children.get(email)
            if child is None:
                if sum(1 for c in self._children.values() if c.alive()) >= self.cfg.max_children:
                    raise AccessError(503, "The server is busy, try again in a few minutes")
                child = self._children[email] = Child(email=email, config_dir=user_dir(self.cfg, email))
        with child.lock:   # один запуск на сотрудника, сколько бы запросов ни пришло разом
            if child.alive():
                if key_fresh:
                    self._save_key(child.config_dir, key)
                return child
            if child.proc is not None:
                log.warning("Workspace %s exited with %s", holder_of(email), child.proc.poll())
                child.proc = None
                child.failures += 1
                child.next_try = self._clock() + min(BACKOFF_MAX_S, 2.0 ** child.failures)
            if self._clock() < child.next_try:
                raise AccessError(503, "Your workspace is restarting, try again in a minute")
            with self._lock:
                if sum(1 for c in self._children.values() if c.alive()) >= self.cfg.max_children:
                    raise AccessError(503, "The server is busy, try again in a few minutes")
                port = pick_port(self.cfg, self._live_ports(email), is_free=self._is_free)
            if port is None:
                raise AccessError(503, "The server is busy, try again in a few minutes")
            child.config_dir.mkdir(parents=True, exist_ok=True)
            self._save_key(child.config_dir, key)
            child.port, child.secret = port, secrets.token_urlsafe(32)
            env = child_env(self.cfg, email=email, config_dir=child.config_dir, secret=child.secret,
                            slot_url=self._slot_url, slot_token=self._slot_token)
            cmd = spawn_command(self.cfg, port)
            cwd = str(install_dir_of(self.cfg))
            log.info("Starting workspace %s on port %s", holder_of(email), port)
            child.proc = self._spawn(cmd, env, cwd)
            if not self._wait_ready(child):
                self._stop(child)
                child.failures += 1
                child.next_try = self._clock() + min(BACKOFF_MAX_S, 2.0 ** child.failures)
                raise AccessError(503, "Your workspace did not start, try again in a minute")
            child.failures = 0
            return child

    def _wait_ready(self, child: Child) -> bool:
        from config.paths import config_identity

        want = config_identity(child.config_dir)
        deadline = self._clock() + self._ready_timeout_s
        while self._clock() < deadline:
            if not child.alive():
                return False
            answer = self._health(child.port)
            if isinstance(answer, dict) and answer.get("app") == "ACL" and answer.get("ok") is True:
                if answer.get("config") == want:
                    return True
                log.warning("Port %s answers for another settings folder", child.port)
                return False
            self._sleep(READY_POLL_S)
        return False

    def mark_unreachable(self, email: str) -> None:
        """Прокси не достучался: живой ли ребёнок, решит следующий запрос (ленивый перезапуск)."""
        child = self.get(email)
        if child is not None and child.proc is not None and child.proc.poll() is not None:
            log.warning("Workspace %s is down; it restarts on the next request", holder_of(email))

    @staticmethod
    def _stop(child: Child) -> None:
        proc = child.proc
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except Exception:
                    proc.kill()
        except Exception:
            log.warning("Could not stop workspace process", exc_info=True)

    def stop_all(self) -> None:
        with self._lock:
            kids = list(self._children.values())
        for child in kids:
            self._stop(child)

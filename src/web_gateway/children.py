"""ACL-3098: один процесс ACL на сотрудника.

* Папка настроек ребёнка — `<web-root>\\users\\<sha256(email)[:16]>\\`: почты в путях нет.
* Порт — первый свободный из `child_port_range`, кроме зарезервированных (`config.DENY_PORTS`),
  занятых другими детьми и любого порта, который уже слушают. Ребёнок получает ровно этот порт
  (`--port-scan 1` / `--server` у ACL.exe): порт не «уезжает».
* Секрет ребёнка — 32 случайных байта на каждый запуск, только в env и в памяти шлюза.
* Окружение — белый список системных переменных Windows плюс то, что задаёт шлюз. Всё остальное
  (Meta, MLX, токены учётки сервера) ребёнок берёт только из своего `.env` и `shared\\.env`:
  `load_dotenv` не перекрывает унаследованное, поэтому наследовать его нельзя.
* Дети живут в Job Object шлюза (Windows): умер шлюз — умерли и они, сирот и двойников нет.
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

from src.web_gateway.config import CHILD_DENY_PORTS, GatewayConfig
from src.web_gateway.trust import AccessError

log = logging.getLogger(__name__)

READY_TIMEOUT_S = 120.0
READY_POLL_S = 0.5
BACKOFF_MAX_S = 60.0
#: ACL-3199 N2: столько подряд неудачных соединений с живым процессом — он завис; остановить и поднять заново.
UNREACHABLE_RESTART_AFTER = 3
#: Единственные переменные, которые ребёнок наследует от шлюза: то, без чего не работают Windows и Python.
INHERITED_ENV_KEYS = frozenset({
    "ALLUSERSPROFILE", "APPDATA", "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)", "COMMONPROGRAMW6432",
    "COMPUTERNAME", "COMSPEC", "HOMEDRIVE", "HOMEPATH", "LOCALAPPDATA", "NUMBER_OF_PROCESSORS", "OS", "PATH",
    "PATHEXT", "PROCESSOR_ARCHITECTURE", "PROCESSOR_IDENTIFIER", "PROCESSOR_LEVEL", "PROCESSOR_REVISION",
    "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "PUBLIC", "SYSTEMDRIVE", "SYSTEMROOT",
    "TEMP", "TMP", "USERDOMAIN", "USERNAME", "USERPROFILE", "WINDIR", "HOME", "LANG", "LC_ALL", "TZ",
    # инфраструктура машины, не секреты: где браузеры Playwright и какой корпоративный CA
    "PLAYWRIGHT_BROWSERS_PATH", "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE",
})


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
        if port in CHILD_DENY_PORTS or port in taken or port in (cfg.gateway_port, cfg.slot_port):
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
    env = {k: v for k, v in (os.environ if base is None else base).items() if k.upper() in INHERITED_ENV_KEYS}
    env.update({
        "ACL_CONFIG_DIR": str(config_dir),
        "ACL_WEB_CHILD_SECRET": secret,
        "ACL_WEB_USER": email,
        "ACL_STAGING_BUDGETS": "1" if (
            cfg.public_host == "test-acm.mediaboard.cloud" and cfg.gateway_port == 29500
            and cfg.hub_url == "https://127.0.0.1:29560"
        ) else "0",
        "ACL_SHARED_ENV": str(cfg.shared_env),
        "ACL_WEB_PUBLIC_ORIGIN": cfg.public_origin,       # ACL-3521: where Google sends the person back
        "ACL_SLOT_COORDINATOR_URL": slot_url,
        "ACL_SLOT_TOKEN": slot_token,
        "ACL_AUTO_REFRESH": "0",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    # Explicit coordinator configuration for the trusted worker child.
    source_env = os.environ if base is None else base
    for name in ("ACL_PROFILE_COORDINATION", "ACL_PROFILE_SERVER_ID", "ACL_PROFILE_COORDINATOR_KEY"):
        if name in source_env:
            env[name] = source_env[name]
    if cfg.hub_url:
        env["ACL_HUB_URL"] = cfg.hub_url
    # ACL-3173 B4: with more than one server, «Открыть у себя» is refused (holds are per machine).
    if multi_node(cfg):
        env["ACL_MULTI_NODE"] = "1"
    if getattr(cfg, "node_id", ""):
        env["ACL_NODE_ID"] = str(cfg.node_id)
    return env


def multi_node(cfg: GatewayConfig) -> bool:
    """ACL-3173 B4: this machine is a node, or nodes.json lists more than one server (enabled or not).

    An unreadable nodes.json counts as several servers (fail closed); a missing one as a single server.
    """
    if getattr(cfg, "is_node", False):
        return True
    path = getattr(cfg, "nodes_path", None) or cfg.gateway_dir / "nodes.json"
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True
    nodes = data.get("nodes") if isinstance(data, dict) else None
    return not isinstance(nodes, list) or len(nodes) > 1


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
    connect_errors: int = 0
    counter_proc: Any = None
    counter_lock: threading.Lock = field(default_factory=threading.Lock)
    #: Прошёл проверку готовности (`_wait_ready`): до этого процесс жив, но ещё не отвечает.
    ready: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None


_JOB: Any = None
_JOB_LOCK = threading.Lock()


def _kill_on_close_job() -> Any:
    """Job Object с KILL_ON_JOB_CLOSE: его единственный дескриптор у шлюза, умер шлюз — умерли дети.

    Без него упавший шлюз оставляет детей-сирот: их места не видит новый координатор, а новый шлюз
    запускает второй ACL на ту же папку сотрудника.
    """
    global _JOB
    if sys.platform != "win32":
        return None
    with _JOB_LOCK:
        if _JOB is not None:
            return _JOB
        import ctypes
        from ctypes import wintypes

        class _Basic(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class _Io(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in ("Read", "Write", "Other", "ReadB", "WriteB", "OtherB")]

        class _Ext(ctypes.Structure):
            _fields_ = [("Basic", _Basic), ("Io", _Io), ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        job = k32.CreateJobObjectW(None, None)
        if not job:
            raise OSError(ctypes.get_last_error(), "CreateJobObjectW failed")
        info = _Ext()
        info.Basic.LimitFlags = 0x2000   # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            raise OSError(ctypes.get_last_error(), "SetInformationJobObject failed")
        _JOB = (k32, job)
        return _JOB


CREATE_SUSPENDED = 0x00000004
CHILD_LOG_MAX_BYTES = 10 * 1024 * 1024


def _resume(proc: Any) -> None:
    import ctypes
    from ctypes import wintypes

    ntdll = ctypes.WinDLL("ntdll")
    ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
    status = ntdll.NtResumeProcess(int(proc._handle))  # noqa: SLF001 - Popen handle
    if status != 0:
        raise OSError(f"NtResumeProcess failed with 0x{status & 0xFFFFFFFF:08x}")


def _child_log(env: dict[str, str] | None) -> Any:
    """stdout/stderr ребёнка — в `<его папка>\\logs\\workspace.log` (без почты в имени).

    Шлюз под pythonw.exe: своих потоков у него нет, и `serve.py` → uvicorn без них не стартует.
    """
    folder = (env or {}).get("ACL_CONFIG_DIR")
    if not folder:
        return subprocess.DEVNULL
    logs = Path(folder) / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    path = logs / "workspace.log"
    try:
        if path.stat().st_size > CHILD_LOG_MAX_BYTES:   # один старый файл на запуск, не бесконечный рост
            path.replace(logs / "workspace.log.1")
    except OSError:
        pass   # файла ещё нет или он занят: пишем дальше в тот же
    return open(path, "ab", buffering=0)  # noqa: SIM115 - handed to the child


def _default_spawn(cmd: list[str], env: dict[str, str] | None, cwd: str) -> Any:
    """Запуск ребёнка внутри Job Object шлюза — ни мгновения вне его.

    Job создаётся ДО процесса (не создался — ребёнка нет вовсе), процесс стартует приостановленным,
    попадает в job и только потом продолжает работу: ни он, ни его внуки не успевают выйти за пределы job.
    Любой сбой после старта убивает процесс.
    """
    job = _kill_on_close_job()
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | (CREATE_SUSPENDED if job is not None else 0)
    out = _child_log(env)
    try:
        proc = subprocess.Popen(cmd, env=env, cwd=cwd, stdin=subprocess.DEVNULL, stdout=out,  # noqa: S603
                                stderr=subprocess.STDOUT, creationflags=flags)
    finally:
        if out is not subprocess.DEVNULL:
            out.close()   # у ребёнка своя копия дескриптора
    if job is None:
        return proc
    try:
        k32, handle = job
        if not k32.AssignProcessToJobObject(handle, int(proc._handle)):  # noqa: SLF001 - Popen handle
            raise OSError("Could not tie the workspace process to the gateway")
        _resume(proc)
    except BaseException:
        proc.kill()   # ребёнок вне job пережил бы шлюз: не запускаем такого вовсе
        proc.wait(timeout=10)
        raise
    return proc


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
            try:
                child.config_dir.mkdir(parents=True, exist_ok=True)
                self._save_key(child.config_dir, key)
                child.ready = False
                child.port, child.secret = port, secrets.token_urlsafe(32)
                env = child_env(self.cfg, email=email, config_dir=child.config_dir, secret=child.secret,
                                slot_url=self._slot_url, slot_token=self._slot_token)
                cmd = spawn_command(self.cfg, port)
                cwd = str(install_dir_of(self.cfg))
                log.info("Starting workspace %s on port %s", holder_of(email), port)
                child.proc = self._spawn(cmd, env, cwd)
                ready = self._wait_ready(child)
            except Exception:
                log.exception("Workspace %s failed to start", holder_of(email))
                ready = False
            if not ready:
                # Непроверенный процесс не остаётся жить: иначе следующий запрос взял бы его без проверки папки.
                self._stop(child)
                child.proc = None
                child.failures += 1
                child.next_try = self._clock() + min(BACKOFF_MAX_S, 2.0 ** child.failures)
                raise AccessError(503, "Your workspace did not start, try again in a minute")
            child.failures = 0
            child.ready = True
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

    def mark_unreachable(self, email: str, *, connect_failed: bool = True, expected_proc: Any = None) -> None:
        """Прокси не достучался. Умерший процесс поднимет следующий запрос (ленивый перезапуск).

        ACL-3199 N2: живой процесс, который UNREACHABLE_RESTART_AFTER раз подряд не принял соединение,
        завис — он останавливается (только свой PID), и следующий запрос поднимает его заново.
        `connect_failed=False` (оборвался уже начатый ответ) счётчик не трогает."""
        child = self.get(email)
        if child is None:
            return
        with child.lock:
            if child.proc is None or (expected_proc is not None and child.proc is not expected_proc):
                return
            if child.proc.poll() is not None:
                log.warning("Workspace %s is down; it restarts on the next request", holder_of(email))
                return
            if not connect_failed:
                return
            with child.counter_lock:
                if child.counter_proc is not child.proc:
                    child.counter_proc, child.connect_errors = child.proc, 0
                child.connect_errors += 1
                if child.connect_errors < UNREACHABLE_RESTART_AFTER:
                    return
            log.error("Workspace %s is running but has not accepted %s connections in a row; restarting it",
                      holder_of(email), child.connect_errors)
            self._stop(child)
            child.proc = None
            child.ready = False
            with child.counter_lock:
                child.connect_errors = 0
                child.counter_proc = None

    def mark_reachable(self, email: str, *, expected_proc: Any = None) -> None:
        """Record every success independently of the long-held lifecycle lock."""
        child = self.get(email)
        if child is None:
            return
        with child.counter_lock:
            if expected_proc is not None and child.proc is not expected_proc:
                return
            child.counter_proc, child.connect_errors = child.proc, 0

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

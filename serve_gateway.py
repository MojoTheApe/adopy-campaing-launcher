#!/usr/bin/env python3
"""ACL-3098: веб-шлюз ACL — `http://127.0.0.1:9400/` за Cloudflare Tunnel и Access.

    python serve_gateway.py                     # настройки из %LOCALAPPDATA%\\ACL-Web\\gateway\\gateway.json
    python serve_gateway.py --web-root D:\\acl-web

Слушает только loopback (в режиме узла ACL-3184 — `bind_host` из gateway.json, адрес локальной сети). Сотрудник приходит через туннель с JWT Access, шлюз запускает ему
отдельный процесс ACL со своей папкой и портом и пересылает туда запросы. Координатор мест
профилей — на `127.0.0.1:<slot_port>` (9450), туннель туда не ведёт.
Обычный ACL владельца (`%LOCALAPPDATA%\\ACL`, порты 8765 и 9090–9109) не трогается.
"""
from __future__ import annotations

import argparse
import os
import secrets
import sys
import threading
import time
from pathlib import Path
from typing import Any

_root = Path(__file__).resolve().parent
if str(_root) not in sys.path:
    sys.path.insert(0, str(_root))


def _default_web_root() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "ACL-Web"


def pin_gateway_config_dir(web_root: Path) -> Path:
    """ACL-3098 M4: папка настроек самого шлюза — `<web-root>\\gateway`, до первого импорта `config`.

    Замок токенов (`token_vault`) и всё, что зовёт `get_local_config_dir()`, тогда остаются в
    папке шлюза, а не в `%LOCALAPPDATA%\\ACL` владельца.
    """
    gateway_dir = Path(web_root) / "gateway"
    gateway_dir.mkdir(parents=True, exist_ok=True)
    os.environ["ACL_CONFIG_DIR"] = str(gateway_dir)
    return gateway_dir


LOG_MAX_BYTES = 5 * 1024 * 1024
LOG_BACKUPS = 3


def setup_gateway_logging(web_root: Path) -> Path:
    """Журнал шлюза — `<web-root>\gateway\logs\gateway.log`.

    Задача Планировщика запускает `pythonw.exe`: у процесса нет stdout/stderr, и uvicorn без них
    не стартует (`Unable to configure formatter 'default'`). Пустые потоки идут в отдельный
    `gateway.stdout.log` (его держит открытым процесс, ротировать его нельзя), а логи — шлюза и
    uvicorn (`log_config=None`, они всплывают в корневой логгер) — в ротируемый `gateway.log`.
    JWT и ключей в логах нет: шлюз пишет только короткий хэш.
    """
    import logging
    from logging.handlers import RotatingFileHandler

    logs = Path(web_root) / "gateway" / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    path = logs / "gateway.log"
    if sys.stdout is None or sys.stderr is None:
        streams = open(logs / "gateway.stdout.log", "a", encoding="utf-8", buffering=1)  # noqa: SIM115
        sys.stdout = sys.stdout or streams
        sys.stderr = sys.stderr or streams
    root = logging.getLogger()
    if not any(getattr(h, "baseFilename", None) == str(path) for h in root.handlers):
        handler = RotatingFileHandler(path, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8",
                                      delay=True)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root.addHandler(handler)
    if root.level == logging.NOTSET or root.level > logging.INFO:
        root.setLevel(logging.INFO)
    return path


def _version() -> str:
    try:
        from src.web import acl_update

        return str((acl_update.installed() or {}).get("tag") or "")
    except Exception:
        return ""


SLOT_TOKEN_FILE = "slot_token"


def write_slot_token(web_root: Path, token: str) -> Path:
    """ACL-3183 G-C: токен мест этого запуска для десктопного ACL, вошедшего в пул (`ACL_SLOT_TOKEN_FILE`).

    Файл переписывается при каждом старте шлюза (старый токен больше не действует), целиком и атомарно:
    десктоп читает его на каждый запрос и никогда не видит половину значения.
    """
    path = Path(web_root) / "gateway" / SLOT_TOKEN_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{SLOT_TOKEN_FILE}.{os.getpid()}.tmp")
    tmp.write_text(token, encoding="utf-8")
    os.replace(tmp, path)
    return path


def build(web_root: Path, *, host: str = "127.0.0.1"):
    """Собрать шлюз: (настройки, приложение, координатор мест, его приложение, дети)."""
    from src.web_gateway.app import create_app
    from src.web_gateway.children import Children
    from src.web_gateway.config import load_config
    from src.web_gateway.hub_identity import HubSessions
    from src.web_gateway.nodes import NodeHealth, NodeMap
    from src.web_gateway.slots import SlotCoordinator
    from src.web_gateway.slots_server import check_loopback_host, create_slots_app
    from src.web_gateway.trust import JwksCache

    check_loopback_host(host)
    cfg = load_config(web_root=web_root)
    if not cfg.hub_url:
        from dataclasses import replace

        from src.web.user_accounts import hub_url

        cfg = replace(cfg, hub_url=hub_url())
    slot_token = secrets.token_urlsafe(32)
    write_slot_token(web_root, slot_token)
    coordinator = SlotCoordinator(ceiling=cfg.slot_ceiling, per_holder_max=cfg.slots_per_holder_max,
                                  multilogin_limit=cfg.multilogin_concurrency_limit,
                                  warm_idle_close_s=cfg.warm_idle_close_min * 60.0,
                                  kept_idle_close_s=cfg.kept_idle_close_min * 60.0)
    children = Children(cfg, slot_url=f"http://127.0.0.1:{cfg.slot_port}", slot_token=slot_token)
    node_map = health = None
    if not cfg.is_node:
        # ACL-3184: a node never reads nodes.json; without the file (or with only this computer) the
        # primary routes exactly as before.
        node_map = NodeMap.load(cfg.nodes_path, cfg.node_id, users_dir=cfg.users_dir)
        if node_map.multi:
            health = NodeHealth(node_map, local_free=coordinator.free_slots)
        else:
            node_map = None
    app = create_app(cfg, jwks=JwksCache(cfg.team_domain), hub=HubSessions(cfg.hub_url), children=children,
                     version=_version(), node_map=node_map, health=health, coordinator=coordinator)
    return cfg, app, coordinator, create_slots_app(coordinator, slot_token), children


def start_slots_server(server: Any, *, timeout_s: float = 15.0) -> bool:
    """Поднять координатор мест в потоке и дождаться, что он слушает свой порт.

    Не поднялся (порт занят чужим процессом, ошибка) — шлюз не стартует: иначе дети слали бы токен
    мест тому, кто сидит на порту, или вечно ждали бы «очередь сервера» при зелёном /health.
    """
    thread = threading.Thread(target=server.run, name="acl-slots", daemon=True)
    server.acl_thread = thread
    thread.start()
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if getattr(server, "started", False):
            return True
        if not thread.is_alive():
            return False
        time.sleep(0.05)
    server.should_exit = True
    return False


def slots_alive_check(server: Any) -> "Any":
    """ACL-3199 N3: жив ли координатор мест после старта (поток идёт и сервер не останавливается)."""
    def alive() -> bool:
        thread = getattr(server, "acl_thread", None)
        return bool(thread is not None and thread.is_alive() and not getattr(server, "should_exit", False))
    return alive


def bind_host(cfg: Any, cli_host: str) -> str:
    """ACL-3184 M6: a node binds `bind_host` from gateway.json (checked there); the primary binds the
    loopback `--host` (a non-loopback `--host` was already refused by `build`)."""
    return cfg.bind_host if cfg.is_node else cli_host


def uvicorn_extra(cfg: Any) -> dict[str, Any]:
    """A node: proxy_headers=False, so the client address is the real peer (checked against allowed_peers)
    and never an X-Forwarded-For value. The primary keeps uvicorn's defaults."""
    return {"proxy_headers": False} if cfg.is_node else {}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ACL web gateway (Cloudflare Access, one ACL per employee).")
    parser.add_argument("--web-root", default="", help="Web data folder (default: %%LOCALAPPDATA%%\\ACL-Web)")
    parser.add_argument("--host", default="127.0.0.1",
                        help="Loopback address only (node mode binds bind_host from gateway.json)")
    args = parser.parse_args(argv)
    web_root = Path(args.web_root) if args.web_root else _default_web_root()
    pin_gateway_config_dir(web_root)
    setup_gateway_logging(web_root)

    import logging

    import uvicorn

    from src.web_gateway.slots_server import start_hold_sweeper, start_ticker

    log = logging.getLogger("acl.gateway")

    cfg, app, coordinator, slots_app, children = build(web_root, host=args.host)
    stop = threading.Event()
    start_ticker(coordinator, stop)
    start_hold_sweeper(stop)                     # ACL-3173 D8: expired buyer holds, every 60 s
    # log_config=None: uvicorn не настраивает свои обработчики на stderr, его логи идут в gateway.log.
    slots_server = uvicorn.Server(uvicorn.Config(slots_app, host="127.0.0.1", port=cfg.slot_port,
                                                 log_level="warning", log_config=None))
    if not start_slots_server(slots_server):
        stop.set()
        log.error("[gateway] slot coordinator could not listen on 127.0.0.1:%s; not starting", cfg.slot_port)
        return 1
    app.state.slots_alive = slots_alive_check(slots_server)
    if app.state.node_health is not None:
        app.state.node_health.start(stop)
    host = bind_host(cfg, args.host)
    log.info("[gateway] %s mode, http://%s:%s/  slots 127.0.0.1:%s  ceiling %s", cfg.mode, host,
             cfg.gateway_port, cfg.slot_port, cfg.slot_ceiling)
    try:
        uvicorn.run(app, host=host, port=cfg.gateway_port, log_level="info", log_config=None,
                    **uvicorn_extra(cfg))
    finally:
        stop.set()
        slots_server.should_exit = True
        children.stop_all()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

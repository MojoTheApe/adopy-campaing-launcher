"""ACL-3098: настройки веб-шлюза — `<web-root>\\gateway\\gateway.json`.

`<web-root>` по умолчанию `%LOCALAPPDATA%\\ACL-Web` и никогда не совпадает с папкой обычного ACL
(`%LOCALAPPDATA%\\ACL`) и не лежит внутри неё: шлюз и его дети не трогают настройки владельца.
Настоящие значения (домен, команда и тег Access) живут только в файле на сервере; в репозитории —
заполнители.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_GATEWAY_PORT = 9400
DEFAULT_CHILD_PORTS = (9401, 9449)
DEFAULT_MAX_CHILDREN = 20
DEFAULT_SLOT_PORT = 9450
DEFAULT_WARM_IDLE_CLOSE_MIN = 15.0
DEFAULT_KEPT_IDLE_CLOSE_MIN = 60.0
GATEWAY_FILE = "gateway.json"

#: Порты, которые ребёнку не достаются никогда: обычный ACL владельца (8765), его дешборд
#: (9090–9109, `packaging/windows/local_dashboard.py`, PORT_SPAN=20), отладочные порты браузера
#: (9222/9333) и порты, зашитые в тесты и скрипты (9444 — CDP-заглушка в тестах). Занятый порт
#: пропускается всегда: порты CDP Multilogin динамические.
DENY_PORTS = frozenset({8765, 9222, 9333, 9444, *range(9090, 9110)})
#: ACL-3199 N10: порты, которые ребёнок не берёт никогда, даже если настройки шлюза их не называют:
#: порт шлюза и координатора по умолчанию (на них может стоять другой запуск или эхо-сервер владельца).
CHILD_DENY_PORTS = DENY_PORTS | {DEFAULT_GATEWAY_PORT, DEFAULT_SLOT_PORT}


class ConfigError(ValueError):
    """Шлюз не может стартовать с такими настройками."""


def _local_appdata() -> str:
    from config.paths import get_real_local_appdata

    return get_real_local_appdata() or str(Path.home())


def default_web_root() -> Path:
    return Path(_local_appdata()) / "ACL-Web"


def desktop_config_dir() -> Path:
    """Папка обычного ACL этого пользователя (`%LOCALAPPDATA%\\ACL`), без учёта ACL_CONFIG_DIR."""
    from config.paths import _default_config_dir

    return Path(_default_config_dir())


def _resolved(path: Path) -> str:
    return os.path.normcase(os.path.realpath(str(path)))


def check_web_root(web_root: Path, desktop_dir: Path | None = None) -> Path:
    """`web_root` не равен папке обычного ACL и не лежит внутри неё. Иначе ConfigError."""
    desktop = _resolved(desktop_dir if desktop_dir is not None else desktop_config_dir())
    root = _resolved(web_root)
    if root == desktop or root.startswith(desktop.rstrip("\\/") + os.sep):
        raise ConfigError("web_root must not be the desktop ACL settings folder or inside it")
    return Path(web_root)


@dataclass(frozen=True)
class GatewayConfig:
    web_root: Path
    public_host: str = "<public-host>"
    team_domain: str = ""
    aud: str = ""
    allowed_email_domains: tuple[str, ...] = ()
    gateway_port: int = DEFAULT_GATEWAY_PORT
    child_ports: tuple[int, int] = DEFAULT_CHILD_PORTS
    max_children: int = DEFAULT_MAX_CHILDREN
    hub_url: str = ""
    install_dir: Path | None = None
    slot_port: int = DEFAULT_SLOT_PORT
    slot_ceiling: int = 1
    slots_per_holder_max: int | None = None
    multilogin_concurrency_limit: int | None = None
    warm_idle_close_min: float = DEFAULT_WARM_IDLE_CLOSE_MIN
    kept_idle_close_min: float = DEFAULT_KEPT_IDLE_CLOSE_MIN
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def public_origin(self) -> str:
        return f"https://{self.public_host}"

    @property
    def gateway_dir(self) -> Path:
        return self.web_root / "gateway"

    @property
    def users_dir(self) -> Path:
        return self.web_root / "users"

    @property
    def shared_env(self) -> Path:
        return self.web_root / "shared" / ".env"


def _int(raw: Any, name: str, low: int, high: int) -> int:
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ConfigError(f"{name} must be a whole number") from None
    if not low <= value <= high:
        raise ConfigError(f"{name} must be between {low} and {high}")
    return value


def load_config(path: Path | None = None, *, web_root: Path | None = None,
                desktop_dir: Path | None = None, total_mb: int | None = None) -> GatewayConfig:
    """Прочитать и проверить `gateway.json`. Файла нет — умолчания (шлюз без Access не пропустит никого)."""
    from src.web.run_limits import SERVER_CEILING_BOUNDS
    from src.web_gateway.slots import default_server_ceiling

    root = Path(web_root) if web_root is not None else default_web_root()
    file = Path(path) if path is not None else root / "gateway" / GATEWAY_FILE
    data: dict[str, Any] = {}
    if file.is_file():
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise ConfigError(f"{file.name} is not valid JSON") from exc
        if not isinstance(data, dict):
            raise ConfigError(f"{file.name} must hold an object")
    if data.get("web_root"):
        root = Path(str(data["web_root"]))
    check_web_root(root, desktop_dir)
    max_children = _int(data.get("max_children", DEFAULT_MAX_CHILDREN), "max_children", 1, 49)
    ports = data.get("child_port_range") or list(DEFAULT_CHILD_PORTS)
    if not (isinstance(ports, (list, tuple)) and len(ports) == 2):
        raise ConfigError("child_port_range must be [first, last]")
    first, last = _int(ports[0], "child_port_range", 1024, 65535), _int(ports[1], "child_port_range", 1024, 65535)
    if first > last:
        raise ConfigError("child_port_range must be [first, last]")
    gateway_port = _int(data.get("gateway_port", DEFAULT_GATEWAY_PORT), "gateway_port", 1024, 65535)
    slot_port = _int(data.get("slot_port", DEFAULT_SLOT_PORT), "slot_port", 1024, 65535)
    if gateway_port in DENY_PORTS or slot_port in DENY_PORTS or gateway_port == slot_port:
        raise ConfigError("gateway_port/slot_port collide with a reserved port")
    if first <= gateway_port <= last or first <= slot_port <= last:
        raise ConfigError("child_port_range must not contain gateway_port or slot_port")
    low, high = SERVER_CEILING_BOUNDS
    if data.get("slot_ceiling") in (None, "", "auto"):
        if total_mb is None:
            from src.web.profile_slots import machine_total_mb

            total_mb = machine_total_mb()
        ceiling = default_server_ceiling(total_mb, max_children)
    else:
        ceiling = _int(data["slot_ceiling"], "slot_ceiling", low, high)
    per_holder = data.get("slots_per_holder_max")
    ml_limit = data.get("multilogin_concurrency_limit")
    domains = data.get("allowed_email_domains") or []
    if isinstance(domains, str):
        domains = [d for d in domains.split(",")]
    install = data.get("install_dir")
    return GatewayConfig(
        web_root=root,
        public_host=str(data.get("public_host") or "<public-host>").strip().lower(),
        team_domain=str(data.get("team_domain") or "").strip(),
        aud=str(data.get("aud") or "").strip(),
        allowed_email_domains=tuple(sorted({str(d).strip().lower() for d in domains if str(d).strip()})),
        gateway_port=gateway_port,
        child_ports=(first, last),
        max_children=max_children,
        hub_url=str(data.get("hub_url") or "").strip().rstrip("/"),
        install_dir=Path(str(install)) if install else None,
        slot_port=slot_port,
        slot_ceiling=ceiling,
        slots_per_holder_max=(_int(per_holder, "slots_per_holder_max", 1, high)
                              if per_holder not in (None, "") else None),
        multilogin_concurrency_limit=(_int(ml_limit, "multilogin_concurrency_limit", 1, 1000)
                                      if ml_limit not in (None, "") else None),
        warm_idle_close_min=float(data.get("warm_idle_close_min", DEFAULT_WARM_IDLE_CLOSE_MIN)),
        kept_idle_close_min=float(data.get("kept_idle_close_min", DEFAULT_KEPT_IDLE_CLOSE_MIN)),
    )

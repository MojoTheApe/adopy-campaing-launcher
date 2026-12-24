"""Профиль Multilogin для Graph-вызовов: поднять или прицепиться, без Playwright.

Запуск — тем же `MultiloginLauncher` (MLX launcher API), что у робота и
дешборда; он на `requests`, без Playwright. Аккаунт вне Multilogin не
открываем никогда: нет порта отладки от MLX — нет работы.

Остановки нет вовсе (решение координатора, ревью PR #759, S2): пилот только
цепляется к работающему профилю или поднимает его, и НИКОГДА не останавливает.
Список «запущенных» MLX может не показать профиль робота, дешборда или
человека (схема ответа, гонка) — тогда «наш» профиль оказался бы чужим.
Поднятый пилотом профиль остаётся открытым, пилот просит закрыть его в
Multilogin руками. kill — тем более никогда.

Профиль, открытый руками в MLX Desktop, не трогаем: у него нет порта CDP,
MLX ответит «уже запущен» без порта — это отказ с понятной причиной.

Сначала — процессы на этой машине (как `attach_existing_only` робота): живой
пилот 5414 показал, что MLX `/profile/running` может не перечислить профиль,
чей Mimic уже работает с портом отладки (а `start` тогда отвечает 400 «browser
process is running»). Ищем процесс Mimic ИМЕННО этого профиля (по его
`--user-data-dir`, как `browser._discover_owned_debug_port`, без Playwright) и
его порт, который этот процесс действительно слушает. Нашли — цепляемся, профиль
«уже работал, не наш». Процесс есть, порта нет — окно открыто руками: отказ.
Только если процесса нет — MLX `/profile/running`, затем `start`.
"""
from __future__ import annotations

import os
import socket
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from src.fb_ads_rpa.mimic_process import is_mimic_executable
from src.fb_api import launch as _launch


#: Сколько ждём, пока закрывающийся профиль отпустит порт, и шаг опроса.
#: ACL-2117: столько же, сколько ждёт остановка (ACL-2095 п. 8c), — не 6 с: процесс
#: остановленного профиля живёт дольше, и действие в это окно раньше падало.
CLOSING_WAIT_S = _launch.STOP_GONE_WAIT_S
CLOSING_POLL_S = 1.0   # ACL-2975: просмотр процесса локальный и дешёвый — смотрим раз в секунду, бюджет CLOSING_WAIT_S прежний
CLOSING_WAIT_MESSAGE = "Waiting for the profile to finish closing"


class ProfileError(RuntimeError):
    """Профиль не поднят и не найден работающим с портом отладки.

    `code` — устойчивое имя отказа для экрана (ACL-1760): "open_by_hand" —
    окно открыто руками, порта нет, ничего не остановлено; "profile_closing" —
    порт ещё указан в командной строке, но уже не слушается (профиль закрывается).
    """

    def __init__(self, message: str = "", code: str = ""):
        super().__init__(message)
        self.code = code


@dataclass
class OpenedProfile:
    profile_id: str
    folder_id: str
    instance: str
    port: str
    ws_endpoint: str | None
    started_by_us: bool
    launcher: Any = None
    #: Мы вызывали MLX `start` (ACL-1760): профиль поднят этим заходом, и пока
    #: он открыт, его место в очереди по памяти должно оставаться занятым.
    started_now: bool = False

    @property
    def cdp_url(self) -> str:
        ws = self.ws_endpoint or ""
        if ws and not ws.startswith("/"):
            ws = "/" + ws
        return f"http://127.0.0.1:{self.port}{ws}"


def _default_launcher(instance: str) -> Any:
    from src.meta_campaign_agent.multilogin_config import get_multilogin_instance
    from src.meta_campaign_agent.multilogin_launcher import MultiloginLauncher

    return MultiloginLauncher(get_multilogin_instance(instance))


#: ACL-2822: какой из адресов «запущенных профилей» ответил у этого лаунчера — его и спрашиваем первым.
_RUNNING_ENDPOINT: dict[str, str] = {}


def _running_endpoints(launcher: Any) -> list[str]:
    """Адреса списка запущенных профилей: запомненный рабочий первым, остальные как были."""
    base = launcher.config.launcher_base_v2
    found = [
        f"{base}/profile/running",
        f"{launcher.config.launcher_base_v1}/profile/running",
        f"{base}/profiles/running",
    ]
    known = _RUNNING_ENDPOINT.get(base)
    if known in found:
        found.remove(known)
        found.insert(0, known)
    return found


#: ACL-2974: приложение Multilogin не запущено — все адреса списка отказали в соединении.
MLX_NOT_RUNNING_CODE = "mlx_not_running"
MLX_NOT_RUNNING_MESSAGE = ("Multilogin is not running on this computer. Start the Multilogin app, "
                           "then press Open profile again. Nothing was started.")


def _connect_failure(exc: BaseException | None) -> str:
    """"refused" / "reset" / "" — как соединение с лаунчером не удалось (таймаут и обрыв 10053 — пусто)."""
    seen: set[int] = set()
    stack: list[Any] = [exc]
    while stack:
        item = stack.pop()
        if item is None or id(item) in seen:
            continue
        seen.add(id(item))
        if isinstance(item, BaseException):
            if isinstance(item, TimeoutError) or "timeout" in type(item).__name__.lower():
                return ""
            if isinstance(item, ConnectionRefusedError) or getattr(item, "winerror", None) == 10061:
                return "refused"
            if isinstance(item, ConnectionResetError) or getattr(item, "winerror", None) == 10054:
                return "reset"
            stack.extend([item.__cause__, item.__context__,
                          *[a for a in getattr(item, "args", ()) if isinstance(a, BaseException)]])
        low = str(item).lower()
        if "timed out" in low or "timeout" in low:
            return ""
        if "actively refused" in low or "connection refused" in low or "10061" in low:
            return "refused"
        if "10054" in low or "connection reset" in low:
            return "reset"
    return ""


def running_state(launcher: Any, profile_id: str) -> tuple[str, str | None]:
    """('running', порт) / ('not_running', None) / ('unknown', None) / ('unreachable', None).

    `unreachable` (ACL-2974): приложение Multilogin не запущено. Все адреса списка
    на одном хосте и порту, поэтому первого ОТКАЗА (10061) достаточно (на Windows
    каждый отказ ~2 с). Сброс (10054) может прийти от живого лаунчера, занятого
    другим стартом: после него идём к следующему адресу, и «unreachable» только
    если каждый адрес кончился отказом/сбросом. Таймаут, обрыв (10053) и
    HTTP-статус сюда не относятся.

    Те же адреса «запущенных профилей», что у `MultiloginLauncher`; разница —
    «не ответил» отличается от «профиля нет в списке».

    ACL-2822: останавливаемся на первом адресе, который ответил списком, и
    запоминаем его; остальные не спрашиваем (раньше шли по всем трём).
    """
    import requests

    base = launcher.config.launcher_base_v2
    endpoints = _running_endpoints(launcher)
    down = 0
    for endpoint in endpoints:
        try:
            r = requests.get(endpoint, headers=launcher._headers(), timeout=10)
            if r.status_code != 200:
                continue
            items = r.json()
            if isinstance(items, dict):
                items = items.get("data") or []
            if not isinstance(items, list):
                continue
        except Exception as exc:
            kind = _connect_failure(exc)
            if kind == "refused":
                return "unreachable", None
            if kind == "reset":
                down += 1
            continue
        _RUNNING_ENDPOINT[base] = endpoint
        for item in items:
            if not isinstance(item, dict):
                continue
            if (item.get("profile_id") or item.get("id") or "") == profile_id:
                port = item.get("port") or item.get("debug_port")
                return "running", (str(port) if port else None)
        return "not_running", None
    if endpoints and down == len(endpoints):
        return "unreachable", None
    return "unknown", None


def _raise_if_unreachable(state: str) -> None:
    if state == "unreachable":
        raise ProfileError(MLX_NOT_RUNNING_MESSAGE, code=MLX_NOT_RUNNING_CODE)


def _mlx_home() -> Path:
    return Path(os.environ.get("MLX_HOME", str(Path.home() / "mlx")))


def find_profile_dir(profile_id: str, *, walk: bool = True) -> Path | None:
    """Папка профиля в `~/mlx/profiles/…/<profile_id>` (как `browser._find_mlx_profile_dir`).

    ACL-2980: `walk=False` — только известная раскладка, без запасного `rglob` по всем папкам
    (у чужого открытого Mimic и без своей папки он шёл ~11 с).
    """
    root = _mlx_home() / "profiles"
    if not root.is_dir() or not profile_id:
        return None
    # ACL-2971: сначала обычные места (profiles/<ws>/<folder>/<id>, глубже не нужно) — полный
    # rglob по тысячам папок профилей занимал секунды; он остаётся запасным путём.
    for pattern in (f"*/*/{profile_id}", f"*/{profile_id}", profile_id):
        try:
            for path in root.glob(pattern):
                if path.is_dir():
                    return path
        except OSError:
            continue
    if not walk:
        return None
    for path in root.rglob(profile_id):
        if path.is_dir():
            return path
    return None


def find_profile_dir_fast(profile_id: str) -> Path | None:
    """ACL-2980: только известная раскладка, без `rglob` (для сверки с `--user-data-dir` чужих Mimic)."""
    return find_profile_dir(profile_id, walk=False)


def _long_path(value: str) -> str:
    """Запасное раскрытие 8.3 (`GetLongPathNameW`), если realpath оставил `~`.

    Только Windows; любая ошибка — путь как есть.
    """
    if os.name != "nt":
        return value
    try:
        import ctypes

        buf = ctypes.create_unicode_buffer(32768)
        n = ctypes.windll.kernel32.GetLongPathNameW(value, buf, len(buf))  # type: ignore[attr-defined]
        if 0 < n < len(buf):
            return buf.value
    except Exception:
        pass
    return value


def _norm(value: str) -> str:
    # Короткие имена 8.3 Windows раскрываем (realpath), сравниваем без регистра.
    value = (value or "").strip('"')
    try:
        value = os.path.realpath(value)
    except (OSError, ValueError):
        value = os.path.abspath(value)
    if "~" in value:
        value = _long_path(value)
    return os.path.normcase(value).replace("\\", "/").rstrip("/").lower()


def _accepting(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def _arg_value(args: list, flag: str) -> str:
    val = next((a.split("=", 1)[1] for a in args if isinstance(a, str) and a.startswith(flag + "=")), "")
    if not val and flag in args:
        i = args.index(flag)
        if i + 1 < len(args):
            val = str(args[i + 1])
    return val


def is_mimic_exe(exe: Any) -> bool:
    """Тот же отбор, что в `local_debug_port`: Mimic/MLX по пути к exe (Windows) или macOS-правило."""
    low = str(exe or "").lower().replace("\\", "/")
    if sys.platform != "darwin":
        return "mimic" in low or "/mlx/" in low
    return bool(is_mimic_executable(exe))


def with_mimic_details(proc: Any) -> dict | None:
    """ACL-2971: `cmdline` и `create_time` читаются только у Mimic-процесса (у остальных не нужны).

    Возвращает `info` процесса, дополненный этими полями; None — командная строка
    не читается (AccessDenied / процесс пропал): такой процесс пропускается, как раньше.
    Поля, уже лежащие в `info` (фикстуры, прежний обход), не перечитываются.
    """
    info = getattr(proc, "info", None)
    if info is None:
        info = {}
    if "cmdline" not in info:
        try:
            info["cmdline"] = proc.cmdline()
        except Exception:  # noqa: BLE001 — AccessDenied / NoSuchProcess / ZombieProcess
            return None
    if "create_time" not in info:
        try:
            info["create_time"] = proc.create_time()
        except Exception:  # noqa: BLE001 — время не прочиталось: как при None раньше
            info["create_time"] = None
    try:
        proc.info = info
    except Exception:  # noqa: BLE001
        pass
    return info


def local_debug_port(profile_id: str, *, process_iter: Callable[[], Iterable[Any]] | None = None,
                     profile_dir: Path | str | Callable[[], Path | str | None] | None = None,
                     accepting: Callable[[int], bool] = _accepting,
                     listens: Callable[[Any, int], bool] | None = None,
                     stopped_at: float | None = None) -> tuple[str, int | None]:
    """Mimic ЭТОГО профиля на машине: ("port", N) / ("closing", N) / ("no_port", None) / ("none", None).

    Совпадение только по своему профилю: `--user-data-dir` равен папке профиля
    (или её последний компонент — это `profile_id`). Порт — из
    `--remote-debugging-port` (или `DevToolsActivePort`), и его должен СЛУШАТЬ
    этот процесс. Дочерние процессы Chrome (`--type=…`) пропускаются: у них нет
    порта, и «открыт руками» из них не выводится. Браузерный процесс без порта
    вовсе — открыт руками ("no_port"); порт указан, но не слушается — профиль
    закрывается ("closing"): это не «руками».

    `stopped_at` (время остановки из `stop_log`, только пока идёт пауза после
    неё): браузерный процесс, созданный РАНЬШЕ остановки, — тот, что мы
    остановили, он ещё умирает. Порт у него может ещё слушаться, но браузер не
    отвечает (TEST9095y 12:11:08, B97: `CdpTimeout: connect`) — "closing",
    к нему не цепляемся.
    """
    pid = (profile_id or "").strip().lower()
    if not pid:
        return "none", None
    # ACL-2971: папку профиля ищем только когда она нужна — у Mimic-браузера, чей
    # --user-data-dir не оканчивается на profile_id (иначе сравнение по папке ничего не меняет).
    want_dir: str | None = None
    if process_iter is None:
        try:
            import psutil  # type: ignore
        except Exception:
            return "none", None  # нечем посмотреть — идём через MLX

        def process_iter():
            return psutil.process_iter(["name", "exe"])

        def listens(proc, port):
            try:
                return any(c.status == psutil.CONN_LISTEN and c.laddr.port == port
                           for c in proc.net_connections(kind="tcp"))
            except Exception:
                return False
    listens = listens or (lambda proc, port: True)

    found_process = False
    stale_port = 0
    for proc in process_iter():
        try:
            info = getattr(proc, "info", None) or {}
            # Windows: прежнее условие; на macOS — по месту файла внутри MLX home.
            if not is_mimic_exe(info.get("exe")):
                continue
            info = with_mimic_details(proc)
            if info is None:
                continue
            args = list(info.get("cmdline") or [])
            udd = _arg_value(args, "--user-data-dir")
            if not udd:
                continue
            if any(isinstance(a, str) and a.startswith("--type=") for a in args):
                continue  # renderer/gpu/utility/crashpad: не браузерный процесс
            nudd = _norm(udd)
            if nudd.rsplit("/", 1)[-1] != pid:
                if want_dir is None:
                    pd = profile_dir() if callable(profile_dir) else profile_dir
                    want_dir = _norm(str(pd)) if pd else ""
                if not (want_dir and nudd == want_dir):
                    continue
            found_process = True
            created = info.get("create_time")
            survivor = (stopped_at is not None and isinstance(created, (int, float))
                        and float(created) < float(stopped_at))
            raw = _arg_value(args, "--remote-debugging-port")
            port = int(raw) if raw.isdigit() else 0
            if port == 0:
                for f in (Path(udd) / "DevToolsActivePort", Path(udd) / "Default" / "DevToolsActivePort"):
                    try:
                        if f.is_file():
                            first = f.read_text(encoding="utf-8").splitlines()[0].strip()
                            port = int(first) if first.isdigit() else 0
                            break
                    except (OSError, IndexError, ValueError):
                        continue
            if survivor:
                stale_port = port or -1   # остановленный нами браузер ещё жив: ждём, не цепляемся
                continue
            if port > 0 and listens(proc, port) and accepting(port):
                return "port", port
            if port > 0:
                stale_port = port
        except Exception:
            continue
    if stale_port:
        return "closing", (stale_port if stale_port > 0 else None)
    return ("no_port", None) if found_process else ("none", None)


def probe_local(profile_id: str) -> tuple[str, int | None]:
    """`local_debug_port` с папкой профиля и временем недавней остановки (`stop_log`)."""
    from src.fb_api import stop_log as _stop_log

    try:
        stopped_at = _stop_log.default().recent_stop_at(profile_id)
    except Exception:  # noqa: BLE001 — журнал не прочитался: как до правила
        stopped_at = None
    return local_debug_port(profile_id, profile_dir=lambda: find_profile_dir_fast(profile_id),
                            stopped_at=stopped_at)


def _default_on_wait(text: str) -> None:
    """Строка ожидания на карте аккаунта (та же, что у «Waiting for a free profile slot»)."""
    try:
        from src.analysis_agent import account_spend as _as
        from src.fb_api import mlx_session as _mlx

        account = _mlx.current_account()
        if account:
            _as._set_wait_note(account, text)
    except Exception:  # noqa: BLE001 — подпись не должна ронять запуск
        pass


def _wait_for_sync(profile_id: str, on_wait: Callable[[str], None] | None, sleep: Callable[[float], None]) -> str:
    """ACL-2117: не поднимать профиль, пока MLX досохраняет его после остановки. Пусто — можно."""
    from src.fb_api import stop_log as _stop_log

    return _stop_log.wait_or_refusal(profile_id, on_wait=on_wait or _default_on_wait,
                                     sleep=None if sleep is time.sleep else sleep)


def _sync_error(why: str) -> ProfileError:
    from src.fb_api import stop_log as _stop_log

    return ProfileError(why, code="cancelled" if why == _stop_log.CANCELLED_TEXT else "restart_cooldown")


def _step(name: str):
    from src.fb_api import open_timing

    return open_timing.step(name)


def _note(key: str, value: Any, *, first: bool = False) -> None:
    """ACL-2972: короткая отметка в событии `profile.open` (без токенов и идентификаторов)."""
    from src.fb_api import open_timing

    open_timing.note(key, value, first=first)


def _time_folder_lookup(launcher: Any) -> None:
    """ACL-2972: поиск папки профиля внутри `start_profile` лаунчера — отдельный шаг `folder_lookup`.

    Только часы: тот же вызов, обёрнутый в шаг. У лаунчера без такого метода (подставной) — ничего."""
    original = getattr(launcher, "_resolve_folder_id", None)
    if not callable(original) or getattr(original, "_acl_timed", False):
        return

    def timed(*args: Any, **kwargs: Any) -> Any:
        with _step("folder_lookup"):
            return original(*args, **kwargs)

    timed._acl_timed = True   # type: ignore[attr-defined]
    try:
        launcher._resolve_folder_id = timed
    except Exception:  # noqa: BLE001 — не вышло подменить: шаг просто не выделяется
        pass


def open_profile(profile_id: str, folder_id: str = "", instance: str = "A", *,
                 on_wait: Callable[[str], None] | None = None,
                 launcher_factory: Callable[[str], Any] | None = None,
                 local_probe: Callable[[str], tuple[str, int | None]] | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 closing_wait_s: float = CLOSING_WAIT_S) -> OpenedProfile:
    """Профиль с портом отладки от MLX: уже работающий или поднятый нами.

    ACL-2822: путь чтения и публикации пишет одно событие `profile.open` сам; если его уже
    завёл `warm.open_one`, шаги идут в его замер, а второго события нет.
    """
    from src.fb_api import mlx_session as _mlx_s
    from src.fb_api import open_timing

    if open_timing.current() is not None:
        return _open_profile(profile_id, folder_id, instance, on_wait=on_wait, launcher_factory=launcher_factory,
                             local_probe=local_probe, sleep=sleep, closing_wait_s=closing_wait_s)
    slot = (instance or "A").strip().upper() or "A"
    timer = open_timing.OpenTimer(_mlx_s.current_account() or "", slot, "profile")
    outcome = "error"
    try:
        with open_timing.activate(timer):
            opened = _open_profile(profile_id, folder_id, instance, on_wait=on_wait,
                                   launcher_factory=launcher_factory, local_probe=local_probe,
                                   sleep=sleep, closing_wait_s=closing_wait_s)
        outcome = "started" if getattr(opened, "started_now", False) else "adopted"
        return opened
    except ProfileError as exc:
        outcome = exc.code or "profile_error"
        raise
    finally:
        timer.emit(outcome)


def _open_profile(profile_id: str, folder_id: str = "", instance: str = "A", *,
                  on_wait: Callable[[str], None] | None = None,
                  launcher_factory: Callable[[str], Any] | None = None,
                  local_probe: Callable[[str], tuple[str, int | None]] | None = None,
                  sleep: Callable[[float], None] = time.sleep,
                  closing_wait_s: float = CLOSING_WAIT_S) -> OpenedProfile:
    profile_id = (profile_id or "").strip()
    folder_id = (folder_id or "").strip()
    instance = (instance or "A").strip().upper() or "A"
    if not profile_id:
        raise ProfileError("no Multilogin profile id for this account")

    from src.web import operational_auth

    operational_auth.verify_actual_profile(profile_id, folder_id, instance)

    from src import adspower

    if adspower.is_adspower(profile_id) or instance == adspower.INSTANCE:
        from src.adspower.opening import open_adspower

        return open_adspower(profile_id, folder_id, instance, on_wait=on_wait, sleep=sleep)

    # ACL-1138: профиль без прокси в Multilogin не открываем и не цепляемся —
    # он вышел бы в Facebook с настоящего IP машины. До процесса и до MLX.
    from types import SimpleNamespace

    from src.fb_ads_rpa import profile_proxy_gate, profile_trouble

    try:
        with _step("proxy_gate"):
            profile_proxy_gate.ensure_profile_has_proxy(
                SimpleNamespace(profile_id=profile_id, multilogin_instance=instance), profile_id)
    except profile_trouble.ProfileStop as stop:
        raise ProfileError(profile_trouble.message(stop.code), code=stop.code) from stop

    # 1. Процесс Mimic этого профиля на машине (как attach_existing_only робота).
    if local_probe is None:
        local_probe = probe_local
    with _step("local_probe"):
        kind, local_port = local_probe(profile_id)
    _note("first_look", kind, first=True)   # ACL-2972
    # Профиль закрывается: несколько секунд ждём, что порт пропадёт вместе с
    # процессом (тогда идём в MLX) или оживёт; потом отказ, ничего не трогаем.
    waited = 0.0
    with _step("closing_wait"):   # ACL-2975: ожидание закрытия — отдельный шаг события profile.open
        while kind == "closing" and waited < closing_wait_s:
            (on_wait or _default_on_wait)(CLOSING_WAIT_MESSAGE)
            sleep(CLOSING_POLL_S)
            waited += CLOSING_POLL_S
            kind, local_port = local_probe(profile_id)
    if waited:
        (on_wait or _default_on_wait)("")
    if kind == "closing":
        raise ProfileError(
            "the profile is closing or starting; retry in a minute. Nothing was stopped.",
            code="profile_closing",
        )
    if kind == "port" and local_port:
        return OpenedProfile(profile_id, folder_id, instance, str(local_port), None, False, None)
    if kind == "no_port":
        raise ProfileError(
            "the profile is open but has no automation port (opened by hand in MLX Desktop?). "
            "Close it in MLX Desktop or open it from the dashboard, then retry. Nothing was stopped.",
            code="open_by_hand",
        )

    # 2. Процесса нет — спрашиваем MLX и поднимаем.
    operational_auth.verify_actual_profile(profile_id, folder_id, instance)
    launcher = (launcher_factory or _default_launcher)(instance)
    with _step("running_list"):
        state, port = running_state(launcher, profile_id)
    _note("running_state", state)   # ACL-2972
    _raise_if_unreachable(state)   # ACL-2974: ничего не стартуем, не повторяем
    if state == "running":
        from src.fb_api import stop_log as _stop_log

        had_pause = _stop_log.default().restart_wait_s(profile_id) > 0
        with _step("sync_wait"):
            why = _wait_for_sync(profile_id, on_wait, sleep)
        if why:
            # Остановили сами и недавно, а процесса на машине нет: MLX помнит
            # старый порт. К нему не цепляемся (TEST9095y, B97: CdpTimeout connect).
            raise _sync_error(why)
        if had_pause:
            # Ждали: старый ответ MLX про порт устарел — спрашиваем заново.
            operational_auth.verify_actual_profile(profile_id, folder_id, instance)
            with _step("running_list"):
                state, port = running_state(launcher, profile_id)
            _raise_if_unreachable(state)
    if state == "running":
        if not port:
            raise ProfileError(
                "the profile is open but has no automation port (opened by hand in MLX Desktop?). "
                "Close it in MLX Desktop or open it from the dashboard, then retry. Nothing was stopped.",
                code="open_by_hand",
            )
        return OpenedProfile(profile_id, folder_id, instance, port, None, False, launcher)

    # ACL-1812 (ревью #813, B1): запуск ВСЕГДА проходит через общий журнал остановок.
    # Закрыли и сразу подняли заново — вероятная причина двух разлогинов (ACL-1811).
    from src.fb_api import stop_log as _stop_log

    with _step("sync_wait"):
        why = _wait_for_sync(profile_id, on_wait, sleep)
    if why:
        raise _sync_error(why)

    # ACL-1826: пачка уже знает, что общая сессия слота потеряна, — не стучимся в MLX зря.
    from src.fb_api import mlx_session as _mlx

    skip = _mlx.refusal(_mlx.current_batch(), instance, _mlx.current_account())
    if skip:
        raise ProfileError(skip["message"], code=skip["code"])
    _time_folder_lookup(launcher)
    with _step("mlx_start"):
        started, adopted_port, retried = _start_with_one_retry(
            launcher, profile_id, folder_id, instance, local_probe=local_probe, sleep=sleep)
    if adopted_port:
        # Первый старт оборвался, а профиль поднялся (B91, 12:08:40 → закрыт в 12:11:46):
        # он наш — держит место и закрывается нами, как обычный старт.
        _launch.mark_started(adopted_port, profile_id)
        _launch.mark_reopened(profile_id)
        return OpenedProfile(profile_id, folder_id, instance, str(adopted_port), None,
                             True, launcher, started_now=True)
    operational_auth.verify_actual_profile(getattr(started, "profile_id", ""),
                                           getattr(started, "folder_id", "") or folder_id, instance)
    if not started.port:
        raise ProfileError("Multilogin did not return a debug port; nothing was stopped.")
    started_now = getattr(started, "newly_started", False) is True or retried
    if started_now:
        _launch.mark_started(started.port, profile_id)
        _launch.mark_reopened(profile_id)
    return OpenedProfile(
        profile_id=profile_id,
        folder_id=started.folder_id or folder_id,
        instance=instance,
        port=str(started.port),
        ws_endpoint=started.ws_endpoint,
        # Только для сообщения человеку: остановки всё равно нет.
        started_by_us=(state == "not_running"),
        launcher=launcher,
        # Владелец — только при настоящем старте: ответ «уже запущен» (409) или
        # неизвестный исход остаётся чужим и нами не закрывается (ревью ACL-1760, P1).
        # Исключение — повтор после обрыва: до первого старта процесса не было,
        # значит «уже запущен» на повторе — это наш первый старт.
        started_now=started_now,
    )


def wait_gone(profile_id: str, *, timeout_s: float | None = None,
              probe: Callable[[str], tuple[str, int | None]] | None = None,
              sleep: Callable[[float], None] = time.sleep,
              clock: Callable[[], float] = time.monotonic) -> bool:
    """После stop: дождаться, пока процесс профиля уйдёт (п. 8c, живой B97: ~15 с).

    Статусу MLX Desktop/облака не верим — только процессы на машине. True — ушёл.
    """
    budget = _launch.STOP_GONE_WAIT_S if timeout_s is None else float(timeout_s)
    # Без поиска папки профиля (rglob по ~/mlx долгий): совпадение по id в --user-data-dir.
    look = probe or (lambda pid: local_debug_port(pid))
    began = clock()
    while True:
        try:
            kind, _port = look(profile_id)
        except Exception:  # noqa: BLE001 — нечем посмотреть: не держим остановку
            return True
        if kind == "none":
            _launch._record({"event": "fb_api_stop_gone", "ok": True, "took_s": round(clock() - began, 1)})
            return True
        if clock() - began >= budget:
            _launch._record({"event": "fb_api_stop_gone", "ok": False, "took_s": round(clock() - began, 1),
                             "left": kind})
            return False
        sleep(1.0)


def _start_with_one_retry(launcher: Any, profile_id: str, folder_id: str, instance: str, *,
                          local_probe: Callable[[str], tuple[str, int | None]],
                          sleep: Callable[[float], None]) -> tuple[Any, int | None, bool]:
    """MLX `start` через `launch.StartPacer` (потолка по умолчанию нет); обрыв 10053/10054 — один повтор.

    Ответ — `(started, None, повторяли)` или `(None, порт, True)`, если после
    обрыва профиль поднялся сам (его и берём, второй старт не шлём). Вход в
    прокси, потеря сессии MLX, таймаут и ответы MLX с кодом не повторяются.
    """
    from src.fb_api import mlx_session as _mlx
    from src.web import operational_auth

    for attempt in (1, 2):
        began = time.monotonic()
        pace: dict = {}
        try:
            with _launch.pacer().slot() as pace:
                operational_auth.verify_actual_profile(profile_id, folder_id, instance)
                started = launcher.start_profile(folder_id or None, profile_id, headless=False)
        except operational_auth.Denied:
            raise
        except Exception as exc:  # noqa: BLE001 — MLX/сеть: узнаём 403 потери сессии и вход в прокси
            _note("mlx_attempt", attempt)   # ACL-2972
            fields = _launch.mlx_failure_fields(exc)   # ACL-2973: только коды MLX, без текста
            _note("mlx_status", fields.get("mlx_status"))
            _note("mlx_error", fields.get("mlx_error", ""))
            text, code = _mlx.humanize(exc, instance, _mlx.current_account())
            _launch.record_start(ok=False, took_s=time.monotonic() - began, attempt=attempt,
                                 pace=pace, error=exc, code=code, slot=instance)
            if code:
                raise ProfileError(text, code=code) from exc
            if attempt == 2 or not _launch.is_launcher_connection_error(exc):
                raise
            sleep(_launch.START_RETRY_DELAY_S)
            port = _adopt_after_abort(profile_id, local_probe, sleep)
            if port:
                _launch.record_start(ok=True, took_s=time.monotonic() - began, attempt=attempt,
                                     pace=pace, adopted=True, slot=instance)
                _mlx.note_started(instance)   # ACL-2668: сессия MLX слота жива
                return None, port, True
            continue
        _note("mlx_attempt", attempt)   # ACL-2972
        _launch.record_start(ok=True, took_s=time.monotonic() - began, attempt=attempt, pace=pace, slot=instance)
        _mlx.note_started(instance)   # ACL-2668: сессия MLX слота жива — защёлку пачек снять
        return started, None, attempt == 2
    raise AssertionError("unreachable")


def _adopt_after_abort(profile_id: str, local_probe: Callable[[str], tuple[str, int | None]],
                       sleep: Callable[[float], None]) -> int | None:
    """После обрыва старта: поднялся ли профиль сам. Порт — или None (тогда повтор).

    Процесс есть, а порт ещё не слушается, — профиль стартует: ждём, как у
    закрывающегося (`CLOSING_WAIT_S`); не дождались — отказ, второго старта нет.
    """
    kind, port = local_probe(profile_id)
    waited = 0.0
    with _step("closing_wait"):   # ACL-2975
        while kind in ("closing", "no_port") and waited < CLOSING_WAIT_S:
            sleep(CLOSING_POLL_S)
            waited += CLOSING_POLL_S
            kind, port = local_probe(profile_id)
    if kind == "port" and port:
        return int(port)
    if kind in ("closing", "no_port"):
        raise ProfileError(
            "Multilogin dropped the start request and the profile is still starting; "
            "retry in a minute. Nothing was stopped.", code="profile_closing")
    return None


def release_profile(opened: OpenedProfile | None) -> str:
    """Профиль не останавливается никогда; ответ — что сказать человеку."""
    if opened is None:
        return "nothing"
    if opened.started_by_us:
        return "left_open_started_by_pilot"
    return "left_running"

"""Тёплые сессии (ACL-1812): профили открыты весь день, у каждого одна вкладка робота.

Зачем. Каждое действие по API (чтение, опись, команды, создание) раньше
поднимало или цепляло профиль, открывало свежую вкладку Ads Manager, ждало
загрузки 30–60 с, работало и закрывало вкладку. Менеджеру, который работает с
аккаунтами весь день, нужны секунды. Здесь — реестр «тёплых» профилей:

* профиль попадает в реестр, когда человек нажал «Open profiles for today»
  (дешборд сам его поднял — `dashboard_started`) или нажал это на уже открытом
  с портом профиле (взят в реестр, но НЕ нами поднят — закрыть его мы не можем);
* у профиля в реестре ОДНА вкладка Ads Manager, принадлежащая роботу. Её не
  закрывают после действия; следующее действие берёт ту же вкладку без
  перезагрузки;
* перед каждым действием человека — дешёвая проверка: URL вкладки от БРАУЗЕРА
  (`Target.getTargetInfo`, рендерер может молчать) и `.state()` помощника. Вкладка
  мёртвая или зависшая заменяется РОВНО один раз; вход, checkpoint и «не
  отвечает» останавливают действие теми же причинами, что и раньше (охлаждения
  `account_spend_api` действуют как прежде);
* замок профиля: два действия никогда не работают в одной вкладке;
* ворота памяти считают только ИДУЩИЕ тяжёлые действия, не открытые профили.
  Отдельного лимита «сколько разом» нет (ACL-2668, решение владельца 16.11): разом
  идут столько действий, сколько пускают ворота памяти и потолок профилей.

Чего здесь нет и не будет: опроса по таймеру, автоповтора входа, остановки
профиля, который поднял не дешборд, открытия аккаунта вне Multilogin. Состояние
для экрана (`states`) берётся ТОЛЬКО из реестра и процессов на машине — ни одного
вызова к Meta, MLX или CDP.

Пауза перед повторным запуском профиля после остановки (`ACL_PROFILE_RESTART_COOLDOWN_S`,
журнал `stop_log`) с ACL-2668 по умолчанию 0 — профиль можно открыть сразу. Число > 0
в переменной — только аварийный рычаг: тогда запуск раньше срока ждёт или отказывает.

Антитроттлинг фоновой вкладки (focus emulation + lifecycle active) остаётся в
`PageTab.open` — долгоживущая вкладка получает его при создании. Чтобы он не
ослабел за часы, перед действием проверка живая (см. выше): вкладка, которая
перестала отвечать, заменяется.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from contextvars import ContextVar
import contextlib
import logging
import os
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from src.fb_api import profile as _fb_profile
from src.fb_api import stop_log as _stop_log
from src.fb_api.graph import (Checkpoint, GraphStop, LoggedOut, PageFailed, PageUnresponsive,
                              PolicyBlocked, classify_stop_url)
from src.fb_api.telemetry import scrub

# Upper limit of the connection preparation. It was 45 s: on a loaded machine (a profile takes 2-3 minutes to start)
# the preparation did not fit and the job failed with "Connection preparation time budget exhausted".
PREPARE_BUDGET_CAP_S = 150.0
_PREPARE_DEADLINE = ContextVar("acl_warm_prepare_deadline",default=None)
#: ACL-2278: a publish job running in this thread. While it waits for memory or for the account-action
#: gate it stays queued (visible, cancellable) instead of failing after a fixed time.
_JOB_WAIT = ContextVar("acl_warm_job_wait",default=None)
#: ACL-2278: a plain HTTP request (connection prepare) must not wait for memory: it returns at once and
#: the job opens the profile later, under the queue.
_DEFER_MEMORY = ContextVar("acl_warm_defer_memory",default=False)

log = logging.getLogger(__name__)


@dataclass
class JobWait:
    """How a waiting job is shown and stopped (ACL-2278).

    `cancelled()` - the user pressed Stop. `show(view)` - publish the live reason of the wait (free and
    needed memory, hold kind); `show(None)` - the wait is over.
    """
    cancelled: Callable[[], bool]
    show: Callable[[dict | None], None]


@contextmanager
def job_wait(cancelled: Callable[[], bool], show: Callable[[dict | None], None]):
    """Run the code of one job in this thread with patient (queued, not failing) memory/gate waits."""
    token = _JOB_WAIT.set(JobWait(cancelled, show))
    try:
        yield
    finally:
        _JOB_WAIT.reset(token)


#: ACL-2268: background warm-up from the Builder. Inside, `open_one` never waits (memory, closing, slot), never
#: evicts another window and never restarts a window that a person opened.
_QUIET = ContextVar("acl_warm_quiet_start",default=False)


@contextmanager
def quiet_start():
    token = _QUIET.set(True)
    try:
        yield
    finally:
        _QUIET.reset(token)


def quiet_active() -> bool:
    return _QUIET.get()


@contextmanager
def defer_memory_wait():
    """Inside: a memory shortage returns at once (code `memory_low`) instead of waiting."""
    token = _DEFER_MEMORY.set(True)
    try:
        yield
    finally:
        _DEFER_MEMORY.reset(token)


#: ACL-2400: one short line when memory holds an action that nobody queued (Check plan, a read, Add account).
#: It is said at once instead of after a 5 minute wait.
MEMORY_HOLD_MESSAGE = "Not enough free memory - close a profile and retry"


def memory_hold_text(free: str = "") -> str:
    """ACL-2369: the ACL-2400 line plus how much to free ("... (free about 600 MB more)"); `free` empty - bare line."""
    return f"{MEMORY_HOLD_MESSAGE} (free about {free} more)" if free else MEMORY_HOLD_MESSAGE


def memory_deferred(code: str) -> bool:
    return code == "memory_low"


def _show(hook: "JobWait | None", view: dict | None) -> None:
    if hook is None:
        return
    try:
        hook.show(view)
    except Exception:  # noqa: BLE001 - showing the wait must never fail the job
        log.exception("Could not show the wait of the job")

RESTART_COOLDOWN_ENV = _stop_log.RESTART_COOLDOWN_ENV
DEFAULT_RESTART_COOLDOWN_S = _stop_log.DEFAULT_RESTART_COOLDOWN_S
GATE_WAIT_ENV = "ACL_WARM_GATE_WAIT_S"
DEFAULT_GATE_WAIT_S = 300.0
#: Сколько ждём места по памяти под запуск одного профиля.
START_SLOT_WAIT_S = 120.0
#: Сколько ждём памяти под запуск следующего профиля и сколько профиль «приживается».
START_MEMORY_WAIT_S = 120.0
#: ACL-2470: короткий грейс для действия, которое никто не ставил в очередь: память может просесть на секунду-две,
#: пока стартует профиль, поэтому перед отказом перепроверяем до 10 с (каждые 1,5 с).
MEMORY_GRACE_S = 10.0
MEMORY_GRACE_POLL_S = 1.5
#: ACL-2262: сколько ждём, пока профиль, который только что закрывали, отпустят (и как часто смотрим).
CLOSE_WAIT_S = 120.0
CLOSE_POLL_S = 3.0
#: ACL-2975: локальный просмотр процесса закрывающегося профиля — раз в секунду (дёшево: без MLX и Meta); бюджет CLOSE_WAIT_S прежний.
CLOSING_LOOK_S = 1.0
SETTLE_ENV = "ACL_WARM_SETTLE_S"
DEFAULT_SETTLE_S = 90.0
#: ACL-2283. "Busy" machine = CPU at or above this share, or other profiles still warming up. Used for patient
#: readiness (a tab that has not answered yet is not called unresponsive for minutes) and for the
#: closed-while-starting fallback. ACL-2668 (решение №13): старт профиля по CPU больше не ждёт — его охраняют
#: только порог памяти (ACL-2255, 92 %) и потолок профилей.
LOAD_CPU_ENV = "ACL_LOAD_CPU_PCT"
#: ACL-2316: 70, not 85. Live freezes of 2026-10-29 happened at 59 %, 74 % and 76 % CPU; at 85 none of them counted as busy.
DEFAULT_LOAD_CPU_PCT = 70.0
#: A: a started profile counts as "not ready yet" until its tab answered, but not longer than this.
START_READY_CAP_S = 300.0
#: B: how long a tab may stay silent on a busy machine before it is called unresponsive (idle: today's limit).
PATIENT_READY_ENV = "ACL_PATIENT_READY_S"
DEFAULT_PATIENT_READY_S = 480.0
#: C: growing pause between two starts of a profile that closed while starting (never hammers Multilogin).
LOAD_BACKOFF_FIRST_S = 15.0
LOAD_BACKOFF_CAP_S = 300.0
_PATIENT = ContextVar("acl_warm_patient", default=None)
#: ACL-2299 (B): how often a tab that froze in the middle of a job is looked at again while the machine is busy.
MIDJOB_POLL_S = 5.0
#: ACL-2299 (C): Check plan writes nothing, so its silent tab can always be waited for (busy machine or not).
_READ_PATIENT = ContextVar("acl_warm_read_patient", default=False)
#: ACL-2299 (C): a Check plan read on an IDLE machine waits only this long (a freeze there is real); then one
#: ACL-2262 replacement tab. The full patient limit is for a busy machine.
READ_IDLE_WAIT_ENV = "ACL_READ_IDLE_WAIT_S"
DEFAULT_READ_IDLE_WAIT_S = 75.0
#: ACL-2341: a CPU/memory reading flickers around the busy line, so a machine that was busy this recently still counts as
#: busy when a freeze decides how long to wait (the 11:27 live stop read 80 % CPU but waited 0 s).
BUSY_STICKY_S = 60.0
#: ACL-2341: a wait on a busy machine ends only after the load has read quiet for this long.
QUIET_ENDS_WAIT_S = 10.0
#: ACL-2341: two profiles that freeze within this many seconds of each other are one machine/network stall.
SHARED_STALL_WINDOW_S = 15.0
SHARED_STALL_TEXT = ("The computer or network was overloaded - all accounts paused together and none of them "
                     "answered in time. Nothing more was sent; start the job again when the machine is quieter.")


def read_patience_active() -> bool:
    """ACL-2316: True inside `read_patience()` (a Check plan: nothing is written)."""
    return bool(_READ_PATIENT.get())


@contextmanager
def read_patience():
    """Inside: a READ-ONLY graph waits for a silent tab up to the patient limit even on an idle machine."""
    token = _READ_PATIENT.set(True)
    try:
        yield
    finally:
        _READ_PATIENT.reset(token)

#: Состояния для экрана.
WARM = "warm"
OPEN = "open"
CLOSED = "closed"
LOGGED_OUT = "logged_out"
CHECKPOINT = "checkpoint"
BY_HAND = "by_hand"
CLOSING = "closing"
UNKNOWN = "unknown"

HAND_MESSAGE = ("Opened in Multilogin by hand — close its window there, then press Check with Meta or "
                "Publish and the dashboard opens it for automation")

#: Хост и путь Ads Manager в адресе вкладки.
_FB_HOST_SUFFIX = "facebook.com"


class WarmError(RuntimeError):
    """Отказ тёплой сессии с текстом человеку и устойчивым кодом для экрана."""

    def __init__(self, message: str, code: str = ""):
        super().__init__(scrub(message))
        self.code = code


def _env_number(name: str, default: float, lo: float, hi: float) -> float:
    try:
        value = float(str(os.environ.get(name, "") or default).replace(",", "."))
    except ValueError:
        value = default
    return max(lo, min(hi, value))


def restart_cooldown_s() -> float:
    return _stop_log.restart_cooldown_s()


def restart_refusal(profile_id: str) -> str:
    """Общая проверка «не запускать сразу после остановки» (пусто — можно). См. `stop_log`."""
    return _stop_log.refusal(profile_id)


def _hhmm(epoch: float) -> str:
    try:
        return datetime.fromtimestamp(float(epoch)).strftime("%H:%M")
    except (OverflowError, OSError, ValueError):
        return ""


def _is_ads_manager(url: str) -> bool:
    try:
        parts = urllib.parse.urlsplit(url or "")
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    return host.endswith(_FB_HOST_SUFFIX) and (parts.path or "").lower().startswith("/adsmanager")


def _url_stop(url: str) -> GraphStop | None:
    """Вход / checkpoint по адресу вкладки (от браузера). Адрес в текст не попадает."""
    try:
        path = urllib.parse.urlsplit(url or "").path.lower()
    except ValueError:
        return None
    where = classify_stop_url(path)
    if where == "login":
        return LoggedOut("the profile is logged out of Facebook; log in inside Multilogin, then retry",
                         page_seen=True)
    if where == "checkpoint":
        return Checkpoint("the profile is on a Facebook checkpoint")
    return None


def local_page_targets(port: int, *, timeout: float = 2.0) -> list[tuple[str, str]]:
    """ACL-2653/2841: `(address, title)` of the open tabs of a profile from its LOCAL debugging port (`/json/list`).

    One request to 127.0.0.1, no Graph call, no Meta, no script in a page. Unreachable: an empty list."""
    import urllib.request

    if not port:
        return []
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(urllib.request.Request(f"http://127.0.0.1:{int(port)}/json/list"), timeout=timeout) as resp:
            targets = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:  # noqa: BLE001 - a silent browser is "no answer", not a lock
        return []
    if not isinstance(targets, list):
        return []
    return [(str(t.get("url") or ""), str(t.get("title") or ""))
            for t in targets if isinstance(t, dict) and t.get("type") == "page"]


def local_page_urls(port: int, *, timeout: float = 2.0) -> list[str]:
    """ACL-2653: addresses of the open tabs of a profile (see `local_page_targets`)."""
    return [url for url, _title in local_page_targets(port, timeout=timeout)]


def _url_act(url: str) -> str:
    try:
        got = urllib.parse.parse_qs(urllib.parse.urlsplit(url or "").query).get("act") or []
    except ValueError:
        return ""
    return str(got[0]) if got else ""


# ───────────────────────── хранилище: запись о профилях и журнал остановок ─────────────────────────

class WarmStore:
    """JSON-файл в каталоге настроек машины: профили реестра.

    Локальный, не в гите. Содержимое — id профилей, порты, время, pid владельца
    записи: токенов и паролей здесь нет. Запись — чтение-изменение-запись под
    файловым замком (два процесса дешборда не затирают друг друга).
    """

    def __init__(self, path: Callable[[], Path] | Path | str | None = None):
        self._path = path
        self._lock = threading.Lock()

    def _file(self) -> Path:
        path = self._path() if callable(self._path) else self._path
        if path:
            return Path(path)
        from config.paths import get_local_config_dir

        return Path(get_local_config_dir()) / "warm_sessions.json"

    def _read(self) -> dict:
        try:
            data = json.loads(self._file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        if not isinstance(data.get("profiles"), dict):
            data["profiles"] = {}
        return data

    def load(self) -> dict:
        with self._lock:
            return self._read()

    def update(self, mutate: Callable[[dict], None]) -> None:
        """Слияние: читаем файл как он есть сейчас, меняем свои записи, пишем обратно."""
        with self._lock:
            try:
                target = self._file()
                target.parent.mkdir(parents=True, exist_ok=True)
                with _stop_log.file_lock(target):
                    data = self._read()
                    mutate(data)
                    _stop_log.atomic_write(target, data)
            except OSError:
                log.exception("Could not save the warm session registry")


def _pid_alive(pid: int, created: float) -> bool:
    """Жив ли процесс-владелец записи (pid + время создания: pid мог перейти другому)."""
    if pid <= 0:
        return False
    try:
        import psutil  # type: ignore

        proc = psutil.Process(pid)
        return abs(proc.create_time() - created) < 2.0 if created else proc.is_running()
    except Exception:
        return False


def _my_start() -> float:
    try:
        import psutil  # type: ignore

        return float(psutil.Process(os.getpid()).create_time())
    except Exception:
        return 0.0


# ───────────────────────── ворота: сколько тяжёлых действий идут разом ─────────────────────────

class HeavyGate:
    """Считает ИДУЩИЕ тяжёлые действия (вкладка Ads Manager в работе), не открытые профили.

    Первое действие идёт всегда (пол: одно при любой памяти). Следующие — если
    свободной памяти хватает (доля занятой памяти, ACL-2255). Числового лимита
    «сколько разом» нет (ACL-2668): действие на уже открытом профиле память не
    добавляет и не держится вовсе, а сколько профилей открыто, решает потолок
    профилей (`profile_slots`). Память не прочиталась — не больше двух разом.
    Повторный вход того же профиля (вложенное чтение тем же потоком) места не
    занимает; два действия на одном профиле разводит замок профиля (`sess.lock`).
    """

    def __init__(self, *, memory: Callable[[], Any] | None = None,
                 settings: Callable[[], Any] | None = None,
                 usage: Any = None, clock: Callable[[], float] = time.monotonic,
                 tick_s: float = 1.0, grace_s: float = MEMORY_GRACE_S,
                 grace_poll_s: float = MEMORY_GRACE_POLL_S,
                 pause: Callable[[float], None] | None = None):
        from src.web import profile_slots as _ps

        self._ps = _ps
        self._memory = memory or _ps.read_memory
        self._settings = settings or _ps.load_settings
        self._usage = usage if usage is not None else _ps.ProfileUsage()
        self._clock = clock
        self._tick_s = tick_s
        self._grace_s = grace_s            # ACL-2470
        self._grace_poll_s = grace_poll_s
        self._pause = pause                # подмена ожидания для тестов (часы без реального сна)
        self._cond = threading.Condition()
        self._active: dict[str, int] = {}

    def active(self) -> list[str]:
        with self._cond:
            return sorted(self._active)

    def _allowed(self, *, memory_gated: bool = True) -> tuple[bool, str]:
        n = len(self._active)
        if n == 0:
            # ACL-2369: шлюз работает только на уже открытом (тёплом) профиле — его память уже занята,
            # новой не прибавится; у открытия профиля свой тест памяти. Первое действие не блокируем.
            return True, "first"
        if not memory_gated:
            # ACL-2369 (#1369): an action on an already open profile adds no memory; never held by it.
            return True, "open_profile"
        memory = self._memory()
        if memory is None:
            return (n < self._ps.FALLBACK_LIMIT), "memory_unknown"
        # ACL-2255: by the SHARE of memory in use (the running actions are already in it), not by "N GB per profile".
        ok = memory.available_mb >= self._ps.keep_free_mb(memory.total_mb, self._settings())
        return ok, "memory_ok" if ok else "memory_low"

    def wait_view(self, why: str) -> dict:
        """Live numbers for a waiting action (ACL-2278): free memory, what a new profile needs, who runs."""
        memory = self._memory()
        settings = self._settings()
        probe = self._usage.read(sorted(self._active)) if self._usage is not None and self._active else {}
        measured = [int(v) for v in (probe.get("per_profile") or {}).values()]
        per_mb = settings.profile_mb
        if probe.get("status") == "ok" and measured:
            per_mb = max(max(measured), settings.profile_floor_mb)
        low = why in ("memory_low", "below_reserve")
        # `hold` - что показывает дешборд; `why` - настоящая причина шлюза.
        view = {"hold": "memory_low" if low else "account_busy", "why": why,
                "available_mb": None if memory is None else int(memory.available_mb),
                "profile_mb": int(per_mb), "reserve_mb": int(settings.reserve_mb),
                "need_mb": int(per_mb + settings.reserve_mb), "running": len(self._active)}
        if memory is not None:
            keep = self._ps.keep_free_mb(memory.total_mb, settings)
            view.update(need_mb=int(keep), max_used_pct=settings.max_used_pct,
                        used_pct=self._ps.used_pct(memory), total_mb=int(memory.total_mb),
                        short_mb=self._ps.free_more_mb(memory, settings))
        return view

    def acquire(self, profile_id: str, *, wait_s: float = DEFAULT_GATE_WAIT_S,
                on_wait: Callable[[str], None] | None = None,
                cancelled: Callable[[], bool] | None = None,
                on_tick: Callable[[str], None] | None = None,
                fail_on_memory: bool = False, memory_gated: bool = True) -> None:
        """Ждать места. Не дождались за `wait_s` — `WarmError(code="gate_wait")`.

        ACL-2400: `fail_on_memory` - a memory hold (`below_reserve`/`memory_low`) is refused with
        `MEMORY_HOLD_MESSAGE`; the wait for a busy account gate stays.
        ACL-2470: before that refusal the gate re-checks memory for up to `grace_s` (10 s, every ~1.5 s):
        a short dip that recovers lets the action go.

        ACL-2278: `cancelled` - the caller stops waiting (`code="cancelled"`); `on_tick(why)` is called on
        every look so the wait can show live numbers. A job passes `wait_s=inf`: it waits until it can go.
        """
        with self._cond:
            if profile_id in self._active:
                self._active[profile_id] += 1
                return
            deadline = self._clock() + wait_s
            told = ""
            grace_end: float | None = None
            while True:
                if cancelled is not None and cancelled():
                    raise WarmError("Stopped while waiting for the account gate. Nothing was called.",
                                    code="cancelled")
                ok, why = self._allowed(memory_gated=memory_gated)
                if ok:
                    self._active[profile_id] = 1
                    return
                if fail_on_memory and why in ("below_reserve", "memory_low"):
                    now = self._clock()
                    if grace_end is None:
                        grace_end = now + self._grace_s
                    if now < grace_end:   # ACL-2470: перепроверяем, пока не вышел грейс
                        step = min(self._grace_poll_s, grace_end - now)
                        if self._pause is not None:
                            self._pause(step)
                        else:
                            self._cond.wait(timeout=step)
                        continue
                    text = MEMORY_HOLD_MESSAGE
                    try:   # ACL-2400: the numbers of the refusal (the message itself is one short line)
                        v = self.wait_view(why)
                        text = memory_hold_text(self._ps.format_mb(v.get("short_mb") or 0))
                        log.info("memory holds the action (%s): %.1f GB free, %.1f GB needed, %s%% used, "
                                 "limit %s%%, %.1f GB total", why, (v.get("available_mb") or 0) / 1024,
                                 (v.get("need_mb") or 0) / 1024, v.get("used_pct"), v.get("max_used_pct"),
                                 (v.get("total_mb") or 0) / 1024)
                    except Exception:  # noqa: BLE001 - logging must never change the refusal
                        log.info("memory holds the action (%s)", why)
                    raise WarmError(text, code=why)
                if self._clock() >= deadline:
                    if why == "memory_low":
                        view = self.wait_view(why)
                        free = self._ps.format_mb(view.get("short_mb") or 0)
                        raise WarmError(
                            "Not enough free memory to run a second account action alongside the first one: "
                            f"{(view.get('available_mb') or 0) / 1024:.1f} GB free, "
                            f"{(view.get('need_mb') or 0) / 1024:.1f} GB must stay free. "
                            + (f"Free about {free} more, or wait for the running action to finish. " if free
                               else "Wait for the running action to finish. ")
                            + "Nothing was called.", code="memory_low")
                    raise WarmError(
                        "Another account action is still running and there is no room for a second "
                        "one yet. Nothing was called; try again when it finishes.", code="gate_wait")
                if on_wait is not None and why != told:
                    told = why
                    try:
                        on_wait(why)
                    except Exception:
                        pass
                if on_tick is not None:
                    try:
                        on_tick(why)
                    except Exception:
                        pass
                self._cond.wait(timeout=self._tick_s)

    def release(self, profile_id: str) -> None:
        with self._cond:
            left = self._active.get(profile_id, 0) - 1
            if left > 0:
                self._active[profile_id] = left
            else:
                self._active.pop(profile_id, None)
            self._cond.notify_all()


# ───────────────────────── сессия профиля и аренда ─────────────────────────

@dataclass
class WarmSession:
    profile_id: str
    account: str = ""
    port: int = 0
    started_at: float = 0.0
    #: Профиль поднял дешборд (MLX `start` вызвали мы): только такой закрывает «Close profiles».
    dashboard_started: bool = False
    logged_out: bool = False
    #: ACL-2549: kind of the stop that left the tab open (checkpoint / logged_out / policy_block); "" = none.
    problem_kind: str = ""
    target_id: str = ""
    #: Вкладка прошлого запуска, чей владелец мёртв: её закроем при открытии новой.
    stale_target: str = ""
    owner_pid: int = 0
    owner_started: float = 0.0
    tab: Any = None
    graphs: dict = field(default_factory=dict)
    #: Обычный замок, не реентерантный: аренду отпускает `Lease.release`, а он может
    #: прийти из другого потока (отмена задания). Вложенный заход того же потока
    #: ловит `owner` и отказывает, а не виснет.
    lock: Any = field(default_factory=threading.Lock)
    owner: int = 0
    #: Процесс профиля сверен с реестром (после рестарта дешборда запись не доверена).
    verified: bool = False
    tab_since: float = 0.0
    #: ACL-2344: 'light' - `tab` is the light work tab (Graph calls only, no Ads Manager app); else the
    #: Ads Manager tab of today. Fixed per tab; a lease reads the switch once (`light_tab.enabled`).
    mode_kind: str = "ads_manager"
    light_since: float = 0.0
    light_act: str = ""
    #: The light page could not be prepared for the LAST lease: that lease ran on the Ads Manager tab. Only a
    #: record - the next lease reads the switch again and tries the light mode (spec 5.2: fallback "for that lease").
    light_fallback: bool = False
    #: Consecutive light fallbacks of this profile (in memory only: a dashboard restart clears it). At
    #: `LIGHT_FALLBACK_LIMIT` the profile stays on its Ads Manager tab - no more drop-and-restart per lease.
    light_fallbacks: int = 0

    def record(self) -> dict:
        return {"account": self.account, "port": self.port, "started_at": self.started_at,
                "dashboard_started": self.dashboard_started, "logged_out": self.logged_out,
                "problem_kind": self.problem_kind,
                "target_id": self.target_id, "owner_pid": self.owner_pid,
                "owner_started": self.owner_started}


class Lease:
    """Аренда вкладки на одно действие: `graph` готов, токен во вкладке есть."""

    def __init__(self, registry: "WarmRegistry", session: WarmSession, graph: Any, state: dict):
        self._registry = registry
        self._session = session
        self.graph = graph
        self.state = state
        self.tab = session.tab
        self._released = False
        try:
            graph.patience = registry.patience_for(session)       # ACL-2299 (B): a mid-job freeze is waited for
        except Exception:  # noqa: BLE001 - fakes without attributes
            pass

    def release(self, stop: BaseException | None = None) -> None:
        """Вкладка остаётся открытой. `stop` — чем кончилось действие (LoggedOut и т. п.)."""
        if self._released:
            return
        self._released = True
        self._registry._finish(self._session, stop)


class WarmRegistry:
    def __init__(self, *, store: WarmStore | None = None, wall: Callable[[], float] = time.time,
                 scan: Callable[[list[str]], dict] | None = None,
                 tab_factory: Callable[[str], Any] | None = None,
                 start_profile: Callable[..., Any] | None = None,
                 lock_state: Callable[[str, str], str | None] | None = None,
                 release_lock: Callable[[str, str, str], Any] | None = None,
                 close_window: Callable[[Any, str], Any] | None = None,
                 slot_queue: Callable[[], Any] | None = None,
                 gate: HeavyGate | None = None,
                 stops: "_stop_log.StopLog | None" = None,
                 pid_alive: Callable[[int, float], bool] = _pid_alive,
                 pending_close: Callable[[str], Any] | None = None,
                 pending_restore: Callable[[str, Any], None] | None = None,
                 memory: Callable[[], Any] | None = None,
                 settings: Callable[[], Any] | None = None,
                 usage: Any = None,
                 cpu: Callable[[], float | None] | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 mono: Callable[[], float] = time.monotonic):
        self._store = store or WarmStore()
        self._wall = wall
        self._scan = scan or scan_local
        self._tab_factory = tab_factory or _default_tab
        self._start_profile = start_profile or _default_start
        #: ACL-2819: локальный статус MLX профиля ("stopped"/"running"/None) и снятие замка (stop-вызов).
        self._lock_state = lock_state or _default_lock_state
        self._release_lock = release_lock or _default_release_lock
        #: Закрытие окна профиля подаёт дешборд (`set_closer`): пилот в `src/fb_api` профили не останавливает.
        self._close_window = close_window
        self._slot_queue = slot_queue or _default_slot_queue
        self.gate = gate or HeavyGate()
        self._stops = stops or _stop_log.default()
        self._pid_alive = pid_alive
        #: Забрать отложенное закрытие профиля после чтения (S1): `pid -> прежняя запись | None`.
        self._pending_close = pending_close or _default_pending_close
        self._pending_restore = pending_restore or _default_pending_restore
        self._memory = memory
        self._settings = settings
        self._usage = usage
        self._cpu = cpu or _default_cpu
        self._sleep = sleep
        self._mono = mono
        self._lock = threading.RLock()
        #: ACL-2979: событие для ожиданий очереди старта и памяти. Отдельный замок (не `_lock`): `_wake_up`
        #: зовут и под `_lock`, а ожидающий держит только этот замок, так что взаимной блокировки нет.
        #: `_wake_gen` растёт при каждом событии: ожидающий снимает его ДО проверки условия, и событие
        #: между проверкой и сном не теряется.
        self._wake = threading.Condition(threading.Lock())
        self._wake_gen = 0
        self._sessions: dict[str, WarmSession] = {}
        #: Записи, которые держит ДРУГОЙ живой процесс дешборда: не трогаем ни их, ни их вкладки.
        self._foreign: dict[str, dict] = {}
        #: ACL-3108: robot tab of a dead neighbour's record, closed by our next good checkout (like `_load`).
        self._dead_targets: dict[str, str] = {}
        self._removed: set[str] = set()
        #: Когда профиль, поднятый открытием, начал прогреваться (monotonic) — резерв под рост.
        self._settling: dict[str, float] = {}
        #: ACL-2283: profiles started by a job whose tab has not answered yet (the next start waits), and
        #: profiles whose tab answered.
        self._starting: dict[str, float] = {}
        self._ready: set[str] = set()
        #: ACL-2341: when the machine last read busy, when each profile last froze mid-job, when a frozen tab last answered.
        self._busy_seen: float | None = None
        self._freezes: dict[str, float] = {}
        self._me = (os.getpid(), _my_start())
        self._load()

    # -- хранилище
    def _load(self) -> None:
        data = self._store.load()
        for pid, rec in (data.get("profiles") or {}).items():
            if not isinstance(rec, dict):
                continue
            owner = int(rec.get("owner_pid") or 0)
            started = float(rec.get("owner_started") or 0.0)
            if owner and owner != self._me[0] and self._pid_alive(owner, started):
                self._foreign[pid] = rec          # живёт у соседнего процесса
                continue
            sess = WarmSession(
                profile_id=pid, account=str(rec.get("account") or ""), port=int(rec.get("port") or 0),
                started_at=float(rec.get("started_at") or 0.0),
                dashboard_started=bool(rec.get("dashboard_started")),
                logged_out=bool(rec.get("logged_out")),
                problem_kind=str(rec.get("problem_kind") or ""),
                # Вкладка принадлежала умершему процессу — закроем её, когда откроем свою.
                stale_target=str(rec.get("target_id") or ""),
                owner_pid=self._me[0], owner_started=self._me[1])
            self._sessions[pid] = sess

    def _save(self) -> None:
        with self._lock:
            mine = {pid: s.record() for pid, s in self._sessions.items()}
            removed, self._removed = set(self._removed), set()

        def mutate(data: dict) -> None:
            profiles = data["profiles"]
            for pid, rec in mine.items():
                profiles[pid] = rec
            for pid in removed:
                rec = profiles.get(pid) or {}
                owner = int(rec.get("owner_pid") or 0)
                if pid not in mine and (not owner or owner == self._me[0]
                                        or not self._pid_alive(owner, float(rec.get("owner_started") or 0.0))):
                    profiles.pop(pid, None)
                (data.get("read_started") or {}).pop(pid, None)

        self._store.update(mutate)

    def known_targets(self) -> set:
        """ACL-2299: target ids of the robot tabs of this process and of this instance's warm store. The store is per
        instance: protection from the other server on the machine is the `attached` filter of the tab clean-up."""
        ids = {str(sess.target_id) for sess in list(self._sessions.values()) if sess.target_id}
        try:
            for rec in (self._store.load().get("profiles") or {}).values():
                if isinstance(rec, dict) and rec.get("target_id"):
                    ids.add(str(rec["target_id"]))
        except Exception:  # noqa: BLE001
            pass
        return ids

    def has_closer(self) -> bool:
        return self._close_window is not None

    def set_closer(self, close_window: Callable[[Any, str], Any]) -> None:
        self._close_window = close_window

    # -- реестр
    def is_warm(self, profile_id: str) -> bool:
        with self._lock:
            return profile_id in self._sessions

    def open_profile_ids(self) -> set[str]:
        """ACL-2268: profiles registered as open (warm sessions), for the auto-warm ceiling count."""
        with self._lock:
            return set(self._sessions)

    def session(self, profile_id: str) -> WarmSession | None:
        with self._lock:
            return self._sessions.get(profile_id)

    # -- ACL-3739: окно, которое подняло чтение. Только отметка «профиль → порт» на диске, не сессия:
    # `is_warm`/`session` её не видят, и следующие действия идут тем же путём, что без неё.
    def mark_started(self, profile_id: str, port: int) -> None:
        sess = self.session(profile_id)
        if sess is not None and sess.port != int(port):
            self._forget(profile_id, stopped=False)       # запись о прошлом окне стёрла бы и отметку
        elif sess is not None:
            sess.dashboard_started = True
            self._save()

        def mutate(data: dict) -> None:
            data.setdefault("read_started", {})[profile_id] = int(port)

        self._store.update(mutate)

    def _read_started_port(self, profile_id: str) -> int:
        return int((self._store.load().get("read_started") or {}).get(profile_id) or 0)

    def _unmark(self, profile_id: str) -> None:
        if self._read_started_port(profile_id):
            self._store.update(lambda data: (data.get("read_started") or {}).pop(profile_id, None))

    def register(self, profile_id: str, *, account: str, port: int, dashboard_started: bool) -> WarmSession:
        dashboard_started = dashboard_started or self._read_started_port(profile_id) == int(port)
        with self._lock:
            sess = self._sessions.get(profile_id)
            if sess is None or sess.port != int(port):
                sess = WarmSession(profile_id=profile_id, started_at=self._wall(),
                                   stale_target=self._dead_targets.pop(profile_id, ""))
                self._sessions[profile_id] = sess
            sess.account = account
            sess.port = int(port)
            sess.logged_out = False
            sess.problem_kind = ""
            sess.verified = True
            sess.owner_pid, sess.owner_started = self._me
            self._foreign.pop(profile_id, None)
            self._dead_targets.pop(profile_id, None)
            # «Дешборд поднял» не пропадает от повторного открытия уже работающего профиля.
            sess.dashboard_started = bool(sess.dashboard_started or dashboard_started)
        self._save()
        return sess

    def _wake_up(self) -> None:
        """ACL-2979: something that the start-turn / memory waits look at has changed: wake them now."""
        with self._wake:
            self._wake_gen += 1
            self._wake.notify_all()

    def _wake_mark(self) -> int:
        with self._wake:
            return self._wake_gen

    def _idle(self, mark: int, timeout: float = 2.0) -> None:
        """Ждём событие, но не дольше `timeout` (прежние 2 с остаются страховкой, нового таймера нет).

        `mark` снят до проверки условия: если событие уже было, не спим. С подменой `sleep` (тесты с
        фальшивыми часами) работает прежний сон.
        """
        if self._sleep is not time.sleep:
            self._sleep(timeout)
            return
        with self._wake:
            if self._wake_gen == mark:
                self._wake.wait(timeout=timeout)

    def _forget(self, profile_id: str, *, stopped: bool) -> None:
        with self._lock:
            sess = self._sessions.pop(profile_id, None)
            self._removed.add(profile_id)
            self._settling.pop(profile_id, None)
            self._starting.pop(profile_id, None)
            self._ready.discard(profile_id)
        self._wake_up()
        if stopped:
            self._stops.record(profile_id)
        # Вкладку не закрываем: профиль уже ушёл (или это уже не наш экземпляр), и
        # закрытие по мёртвому сокету только ждало бы таймаута. Ссылку отпускаем.
        if sess is not None:
            sess.tab, sess.graphs = None, {}
        self._save()

    def record_stop(self, profile_id: str) -> None:
        self._stops.record(profile_id)

    def forget_stopped(self, profile_id: str) -> None:
        """Профиль остановлен где угодно (журнал остановок): его порт и вкладку забываем.

        Следующее действие поднимает профиль заново через MLX, а не цепляется к
        порту остановленного браузера (TEST9095y, B97: `CdpTimeout: connect`).
        """
        if self.is_warm(profile_id) or self._read_started_port(profile_id):
            self._forget(profile_id, stopped=False)

    def load_snapshot(self, profile_id: str = "") -> dict:
        """ACL-2283: is this machine busy right now? Local readings only (CPU, memory, own processes).

        `busy` - CPU at or above `ACL_LOAD_CPU_PCT` (default 85) or other profiles still warming up (started
        less than `ACL_WARM_SETTLE_S` ago and whose tab has not answered). `memory_high` - memory in use
        above the ACL-2255 share rule. `clear` - neither: it is safe to start. An unreadable CPU
        counts as quiet: no guess. `warming_ids` are the other profiles; `cpu_pct` is the whole machine.
        """
        cpu = None
        try:
            cpu = self._cpu()
        except Exception:  # noqa: BLE001
            cpu = None
        used = cap = avail = None
        memory_high = False
        try:
            memory, settings, _ps = self._memory_state()
            # The memory rule (share in use, ACL-2255) lives in `_memory_need`: short = less free than it asks.
            need = self._memory_need(settings, _ps)[0]
            if memory is not None:
                avail = int(memory.available_mb)
                used = round(100.0 * (memory.total_mb - memory.available_mb) / memory.total_mb, 1) if memory.total_mb else None
                memory_high = memory.available_mb < need
        except Exception:  # noqa: BLE001
            pass
        warming = self.warming_others(profile_id)
        others = [p for p in self.gate.active() if p != profile_id]
        level = _env_number(LOAD_CPU_ENV, DEFAULT_LOAD_CPU_PCT, 1.0, 100.0)
        cpu_high = cpu is not None and cpu >= level
        reasons = [r for r, on in (("cpu_high", cpu_high), ("profiles_warming_up", bool(warming)),
                                   ("memory_high", memory_high)) if on]
        return {"busy": cpu_high or bool(warming), "loaded": bool(reasons), "reasons": reasons,
                "memory_high": memory_high, "clear": not reasons,
                "cpu_pct": None if cpu is None else round(float(cpu), 1), "cpu_level": level,
                "available_mb": avail, "used_pct": used,
                "running": len(others), "warming": len(warming)}

    def warming_others(self, profile_id: str = "") -> list[str]:
        """Other profiles of ours that were started a moment ago and whose tab has not answered yet."""
        now = self._mono()
        settle = _env_number(SETTLE_ENV, DEFAULT_SETTLE_S, 0.0, 3600.0)
        with self._lock:
            started = {p for p, t in self._starting.items() if now - t < START_READY_CAP_S}
            settling = {p for p, t in self._settling.items()
                        if now - t < settle and p in self._sessions and p not in self._ready}
            return sorted((started | settling) - {profile_id})

    def mark_ready(self, profile_id: str) -> None:
        """The tab of this profile answered: the next profile may start (staggered start, ACL-2283)."""
        with self._lock:
            self._starting.pop(profile_id, None)
            self._ready.add(profile_id)
        self._wake_up()

    def _wait_start_turn(self, pid: str, cancelled: Callable[[], bool], job: "JobWait") -> bool:
        """A (ACL-2283): profiles of jobs start one at a time.

        Waits (queued, cancellable, live numbers) until no other started profile is still warming up. The turn
        is taken atomically, so two jobs cannot pass together. False - cancelled.

        ACL-2668 (решение №13): CPU здесь больше не читается и не держит старт (было: CPU ниже 70 % 5 с, до
        180 с). Память (ACL-2255) проверяется вне этого ожидания.
        """
        try:
            while True:
                mark = self._wake_mark()
                if cancelled():
                    return False
                with self._lock:
                    now = self._mono()
                    self._starting = {p: t for p, t in self._starting.items() if now - t < START_READY_CAP_S}
                    others = self.warming_others(pid)
                    if not others:
                        self._starting[pid] = now
                        return True
                _show(job, {"hold": "machine_busy", "running": len(others), "warming": len(others)})
                self._idle(mark)
        finally:
            _show(job, None)

    def restart_wait_s(self, profile_id: str) -> float:
        """Сколько секунд ещё нельзя запускать профиль после его остановки (общий журнал)."""
        return self._stops.restart_wait_s(profile_id)

    # -- состояние для экрана (только локальные проверки)
    def states(self, accounts: list[tuple[str, str]]) -> dict[str, dict]:
        """`[(label, profile_id)]` → `{label: {state, text, title, since, closable, busy}}`.

        Реестр и процессы на машине. Ни Meta, ни MLX, ни CDP: безопасно вызывать
        при открытии страницы и выпадающего списка.
        """
        ids = [pid for _l, pid in accounts if pid]
        seen = self._scan(sorted(set(ids))) if ids else {}
        active = set(self.gate.active())
        out: dict[str, dict] = {}
        for label, pid in accounts:
            if not pid:
                out[label] = _chip(UNKNOWN, "No profile", "This account has no Multilogin profile in the map")
                continue
            kind, port = seen.get(pid, ("unknown", None))
            out[label] = self._state_one(pid, kind, port, busy=pid in active)
        return out

    def _state_one(self, pid: str, kind: str, port: int | None, *, busy: bool) -> dict:
        with self._lock:
            sess = self._sessions.get(pid)
        if kind == "port":
            if sess is not None and sess.port == int(port or 0):
                since = _hhmm(sess.started_at)
                if sess.logged_out and sess.problem_kind == "checkpoint":
                    return _chip(CHECKPOINT, "Security check", "Facebook shows a security check in this profile. "
                                 "Solve it in the open profile window, then run the action again.",
                                 closable=sess.dashboard_started)
                if sess.logged_out:
                    return _chip(LOGGED_OUT, "Logged out", "Facebook asked for a login in this profile. "
                                 "Log in inside Multilogin, then run the action again.",
                                 closable=sess.dashboard_started)
                text = f"Warm · since {since}" if since else "Warm"
                return _chip(WARM, text + (" · working" if busy else ""),
                             "Open with automation; the robot keeps one Ads Manager tab for it",
                             since=since, closable=sess.dashboard_started, busy=busy)
            if sess is not None:
                # Порт другой: профиль перезапустил не дешборд. Запись больше не про него.
                self._forget(pid, stopped=False)
            return _chip(OPEN, "Open", "Open with automation, but not kept warm by the dashboard. "
                         "The dashboard attaches to it when an action starts.",
                         closable=self._read_started_port(pid) == int(port or 0))
        if kind == "closing":
            return _chip(CLOSING, "Closing…", "The profile window is closing; wait a minute")
        if kind == "no_port":
            return _chip(BY_HAND, "Opened by hand", HAND_MESSAGE)
        if kind == "none":
            if sess is not None:
                # Профиль ушёл (закрыт человеком или упал): остановку запоминаем для паузы.
                self._forget(pid, stopped=True)
            else:
                self._unmark(pid)
            wait = self.restart_wait_s(pid)
            title = "Not running"
            if wait > 0:
                title += f"; it can be started again in about {int(wait // 60) + 1} min"
            return _chip(CLOSED, "Closed", title)
        return _chip(UNKNOWN, "Unknown", "The running profiles could not be listed on this machine")

    # -- открыть профили на сегодня
    def open_one(self, label: str, entry: Any, *, job_id: str = "", cancelled: Callable[[], bool] = lambda: False,
                 timer_out: list | None = None) -> dict:
        """Поднять один профиль с автоматизацией. Ответ — `{ok, state, message, code, started}`.

        ACL-2822: на каждое открытие одно событие `profile.open` (исход и секунды по шагам).
        ACL-2972: с `timer_out` событие не пишется здесь: замер и исход кладутся в список, а событие пишет
        вызывающий (`open_many`) после действий экрана (взгляд на вкладку, очередь статуса).
        """
        from src.fb_api import open_timing

        slot = (getattr(entry, "multilogin_instance", "") or "A").strip().upper() or "A"
        timer = open_timing.OpenTimer(label, slot, "warm")
        outcome = "error"
        deferred = False
        try:
            with open_timing.activate(timer):
                result = self._open_one(label, entry, job_id=job_id, cancelled=cancelled)
            outcome = str(result.get("code") or "") if isinstance(result, dict) else "error"
            if isinstance(result, dict) and result.get("ok") and result.get("code") == "started":
                result["elapsed_s"] = timer.elapsed_s()   # ACL-2977: то же время, что в событии profile.open
            if timer_out is not None:
                timer_out.append((timer, outcome))
                deferred = True
            return result
        finally:
            if not deferred:
                timer.emit(outcome)

    def _open_one(self, label: str, entry: Any, *, job_id: str = "", cancelled: Callable[[], bool] = lambda: False) -> dict:
        pid = (getattr(entry, "profile_id", "") or "").strip()
        folder = (getattr(entry, "folder_id", "") or "").strip()
        instance = (getattr(entry, "multilogin_instance", "") or "A").strip() or "A"
        if not pid:
            return _result(False, "No Multilogin profile is linked to this account.", "no_profile")
        # ACL-1138: профиль без прокси в Multilogin не берём и не поднимаем — ни
        # чужой уже открытый (`_adopt`), ни свой запуск.
        with _open_step("proxy_gate"):
            refusal = _proxy_refusal(pid, instance, label)
        if refusal:
            return _result(False, refusal, "profile_no_proxy")
        with _open_step("local_scan"):
            kind, port = self._scan([pid]).get(pid, ("unknown", None))
        _open_note("first_look", kind, first=True)   # ACL-2972: первый локальный взгляд на профиль
        if kind == "port" and port:
            return self._adopt(label, pid, int(port))
        if kind == "no_port":
            from src.fb_api.connection import may_reopen_manual
            if may_reopen_manual():
                return self._reopen_manual(label, entry, job_id=job_id, cancelled=cancelled)
            return _result(False, HAND_MESSAGE, "open_by_hand")
        if kind == "closing" and quiet_active():
            return _result(False, f"The {label} profile is still closing; nothing was started.", "profile_closing")
        waited_close = False
        if kind == "closing":
            # ACL-2262: the previous job has just closed this profile; starting before Multilogin has
            # released it ends in "can't lock profile". Wait (bounded, one local look every few seconds,
            # no network) until it is gone, then start.
            with _open_step("closing_wait"):   # ACL-2975
                kind = self._wait_until_closed(pid, cancelled)
            waited_close = kind == "none"
            if kind != "none":
                return _result(False, f"The {label} profile is still closing in Multilogin; nothing was "
                               "started. Try again in a minute.", "profile_closing")
        if kind == "none" and self.session(pid) is not None:
            # B2: профиль в реестре, а процесса нет — его закрыли (человек, таймер чтения).
            # Останавливаем отсчёт от момента, когда увидели, и только потом решаем про запуск.
            # ACL-1862 (G5): под замком — иначе пауза перезапускается для профиля, который другой
            # процесс как раз берёт.
            with try_lease(pid, busy_message=_OPEN_BUSY.format(label=label),
                           busy_code="profile_lease") as refusal:
                if refusal:
                    return refusal
                # ACL-2273: after our own wait for the closing profile the stop clock must not restart
                # from "now" (that refused the open with restart_cooldown on a 180 s default machine).
                self._forget(pid, stopped=not waited_close)
        # ACL-2273: the bounded wait above already outlasted the closing of a profile our job just closed.
        why = "" if waited_close else _stop_log.refusal(pid, self._stops)
        if why:
            return _result(False, why, "restart_cooldown", wait_s=round(self.restart_wait_s(pid)))
        # S3: память под ещё один профиль с учётом роста уже запущенных и прогревающихся.
        job = _JOB_WAIT.get()
        if job is not None:
            # ACL-2278: Stop of the job also stops the waits below (the caller passes no `cancelled`).
            base_cancelled = cancelled
            cancelled = lambda: base_cancelled() or job.cancelled()   # noqa: E731
        # ACL-2283 (A): profiles of jobs start one at a time: wait for the previous start to be ready (CPU is
        # not waited for since ACL-2668). The turn is released when this start fails, or when the tab answers (`mark_ready`).
        # The turn wait can take minutes while the warming profiles grow, so memory is checked AGAIN once the
        # turn is ours and right before the start; over the line -> give the turn back and wait for memory
        # (queued, cancellable, live numbers), then take a turn again.
        for attempt in (1, 2):
            lock_pending = False
            took_turn = False
            while True:
                with _open_step("memory_wait"):   # ACL-2972
                    short = self._wait_for_memory(cancelled)
                if short:
                    return _result(False, short, "memory_low")
                if job is None:
                    break
                with _open_step("start_turn"):   # ACL-2972
                    got_turn = self._wait_start_turn(pid, cancelled, job)
                if not got_turn:
                    return _result(False, "Stopped while waiting for its turn to start the profile.", "cancelled")
                took_turn = True
                if self._memory_fits_now():
                    break
                with self._lock:
                    self._starting.pop(pid, None)
                took_turn = False
            turn_kept = False
            slot_id = f"warm-open:{label}:{job_id or int(self._wall())}"
            queue = self._slot_queue()
            began = time.monotonic()
            grant = None
            opened = None
            # ACL-1862 (G3): замок профиля — на сам запуск и запись в реестр; ожидания памяти, очереди
            # старта и места выше его не держат (читатели не должны стоять из-за них).
            lease_stack = contextlib.ExitStack()
            # ACL-2262: a publish job already holds its own queue slot for this profile; asking for a second
            # one would make the job wait for itself. Only an action without a slot (Check, Add account) asks.
            own_slot = False
            try:
                from src.fb_ads_rpa.run_telemetry import current_job_id

                holds = getattr(queue, "holds", None)
                # ACL-2273: the slot is recorded under the lower-case canonical UUID; an upper-case id in the
                # account map must still find it (else the job waited for its own slot).
                own_slot = bool(queue is not None and callable(holds) and current_job_id()
                                and holds(current_job_id(), pid.lower()))
            except Exception:  # noqa: BLE001
                own_slot = False
            try:
                if queue is not None and not own_slot:
                    # ACL-2278: a job waits for the place as long as it takes; others keep the time limit.
                    with _open_step("slot_wait"):   # ACL-2972
                        if quiet_active():
                            grant = queue.acquire(slot_id, pid, cancelled=cancelled, once=True)
                        else:
                            grant = queue.acquire(slot_id, pid, cancelled=lambda: cancelled()
                                                  or (job is None and time.monotonic() - began > START_SLOT_WAIT_S))
                    if grant is None:
                        return _result(False, self._slot_refusal_text(), "memory_low")
                with _open_step("lease"):   # ACL-2972
                    refusal = lease_stack.enter_context(try_lease(
                        pid, busy_message=_OPEN_BUSY.format(label=label), busy_code="profile_lease"))
                if refusal:
                    return refusal
                try:
                    _open_note("start_attempt", attempt)   # ACL-2972
                    with _open_step("start_profile"):   # ACL-2822: the retry adds to the same step, one event per open
                        opened = self._start_profile(pid, folder, instance)
                    turn_kept = bool(getattr(opened, "started_now", False))
                except _fb_profile.ProfileError as exc:
                    code = getattr(exc, "code", "") or "profile_error"
                    msg = HAND_MESSAGE if code == "open_by_hand" else str(exc)
                    return _result(False, msg, code)
                except Exception as exc:  # noqa: BLE001 — MLX/сеть
                    low = str(exc).lower()
                    if "lock profile" in low and _held_elsewhere(low):
                        # ACL-2819: другая машина/сессия держит профиль — не наш замок, стоп не шлём.
                        return _result(False, f"The {label} profile is held by another machine or user in "
                                       "Multilogin. Nothing was stopped or started; close it there first.",
                                       "profile_locked")
                    if "lock profile" in low and attempt == 1:
                        # ACL-2819: ждём «stopped» и снимаем замок ниже, ПОСЛЕ отдачи места и очереди старта.
                        lock_pending = True
                    elif "lock profile" in low:
                        return _result(False, f"Multilogin still holds the {label} profile after it closed; "
                                       "nothing was started. Try again in a minute.", "profile_locked")
                    else:
                        return _result(False, f"The profile could not be started with automation: "
                                       f"{scrub(str(exc))}", "start_failed")
            finally:
                if took_turn and not turn_kept:
                    with self._lock:
                        self._starting.pop(pid, None)
                    self._wake_up()          # ACL-2979: очередь старта свободна
                if queue is not None and grant is not None and not own_slot:
                    queue.release(slot_id)   # место очереди заданий не держим; рост резервирует `_settling`
                    self._wake_up()
                if opened is None:
                    lease_stack.close()      # запуска не было: замок отпускаем здесь
            if not lock_pending:
                break
            # ACL-2819: место, очередь старта и замок профиля уже отданы; ожидание «stopped» никому не мешает.
            with _open_step("release_after_lock"):
                released = self._release_after_lock(pid, folder, instance, cancelled)
            if released == "cancelled":
                return _result(False, _stop_log.CANCELLED_TEXT, "cancelled")
            if released != "ok":
                return _result(False, f"Multilogin still holds the {label} profile after it closed; "
                               "nothing was started. Try again in a minute.", "profile_locked")
        try:
            started = bool(getattr(opened, "started_now", False))
            with _open_step("register"):   # ACL-2972
                self.register(pid, account=label, port=int(opened.port), dashboard_started=started)
            if started:
                with self._lock:
                    self._settling[pid] = self._mono()
                    self._ready.discard(pid)
        finally:
            lease_stack.close()
        log.info("warm: profile of %s %s (dashboard_started=%s)", label,
                 "started" if started else "was already open", started)
        return _result(True, "Opened; ready for the next action." if started
                       else "Already open with automation; kept warm.",
                       "started" if started else "already_open", started=started)

    def _release_after_lock(self, pid: str, folder: str, instance: str, cancelled: Callable[[], bool]) -> str:
        """ACL-2819: «can't lock profile» после остановки. Только локальный MLX (statuses/stop), Meta не трогаем.

        Вызывается БЕЗ места очереди и без очереди старта. Ждём «stopped» (локальный статус MLX; «running»
        и нечитаемый статус — ждать), затем тот же stop, что у RPA. Возврат: "ok" / "cancelled" / "locked".
        """
        def look() -> str | None:
            try:
                return self._lock_state(pid, instance)
            except Exception:  # noqa: BLE001 — нет токена/MLX не отвечает: статус неизвестен
                return None

        deadline = self._mono() + CLOSE_WAIT_S
        state = look()
        while state != "stopped" and not cancelled() and self._mono() < deadline:
            self._sleep(CLOSE_POLL_S)
            state = look()
        if state != "stopped":
            return "cancelled" if cancelled() else "locked"
        try:
            self._release_lock(pid, folder, instance)
        except Exception:  # noqa: BLE001 — MLX отказал: замок остаётся, скажем об этом на аккаунте
            log.warning("warm: stale lock of %s could not be released", pid)
            return "locked"
        return "ok"

    def _wait_until_closed(self, pid: str, cancelled: Callable[[], bool]) -> str:
        """Local process look every `CLOSING_LOOK_S` until the profile is gone (`none`) or the wait ends."""
        deadline = self._mono() + CLOSE_WAIT_S
        kind = "closing"
        while kind == "closing" and not cancelled() and self._mono() < deadline:
            self._sleep(CLOSING_LOOK_S)
            kind = self._scan([pid]).get(pid, ("unknown", None))[0]
        return kind

    def _reopen_manual(self, label: str, entry: Any, *, job_id: str, cancelled) -> dict:
        """Explicitly authorized, graceful restart under the physical profile lease."""
        from src.fb_ads_rpa.operations import profile_lock
        from src.fb_ads_rpa.profile_lease import ProfileLeaseError
        pid = entry.profile_id.strip()
        try:
            with profile_lock(pid):
                if self._foreign_owner_live(pid):
                    return _result(False, "Another dashboard owns this profile; nothing was changed.", "other_dashboard")
                sess = self.session(pid)
                queue = self._slot_queue()
                from src.fb_ads_rpa.run_telemetry import current_job_id
                if (sess is not None and sess.owner) or pid in self.gate.active() or (queue is not None and queue.others_on(pid,current_job_id())):
                    return _result(False, "An action is using this profile; nothing was changed.", "busy")
                kind, port = self._scan([pid]).get(pid,("unknown",None))
                if kind == "port" and port:
                    return self._adopt(label,pid,int(port))
                if kind != "no_port" or cancelled():
                    return _result(False, "The profile state changed; nothing was stopped.", "profile_changed")
                if self._close_window is None:
                    return _result(False, "Graceful profile closing is unavailable.", "no_closer")
                try:
                    closed = self._close_window(entry,label)
                except Exception as exc:
                    self._stops.record(pid)
                    return _result(False, f"Multilogin could not close the profile: {scrub(str(exc))}", "stop_failed")
                if closed == "still_running" or self._scan([pid]).get(pid,("unknown",None))[0] != "none":
                    self._stops.record(pid)
                    return _result(False, "Multilogin has not finished closing the profile; no start was sent.", "stop_failed")
                self._forget(pid,stopped=True)
                why = _stop_log.wait_or_refusal(pid,self._stops,cancelled=cancelled,sleep=self._sleep)
                if why:
                    return _result(False,why,"restart_cooldown")
                if cancelled():
                    return _result(False,"Stopped before reopening the profile.","cancelled")
                return self.open_one(label,entry,job_id=job_id,cancelled=cancelled)
        except ProfileLeaseError as exc:
            return _result(False,f"{exc} Nothing was changed.",_lease_code(exc))

    def _foreign_owner_live(self, profile_id: str) -> bool:
        """ACL-3108: is the neighbour dashboard that keeps `profile_id` still alive?

        Checked at every refusal, with the same `_pid_alive(owner_pid, owner_started)` rule as `_load`
        (a reused pid with another start time is dead). When the owner we loaded is gone, the store record
        is read again before the profile is freed: a restarted neighbour may have taken the profile since
        and written itself there, and it is refused like any live neighbour. A dead owner's entry is
        dropped and its robot tab id is kept for our next session, so the profile is handled as unowned
        without a restart.
        """
        with self._lock:
            rec = self._foreign.get(profile_id)
        if rec is None:
            return False
        if self._other_owner_live(rec):
            return True
        cur = (self._store.load().get("profiles") or {}).get(profile_id)
        with self._lock:
            if profile_id not in self._foreign:
                return False                      # register() took the profile meanwhile
            if isinstance(cur, dict) and self._other_owner_live(cur):
                self._foreign[profile_id] = cur   # a new neighbour keeps it now
                return True
            self._foreign.pop(profile_id, None)
            dead = cur if isinstance(cur, dict) and int(cur.get("owner_pid") or 0) not in (0, self._me[0]) else rec
            target = str(dead.get("target_id") or rec.get("target_id") or "")
            if target:
                self._dead_targets[profile_id] = target
        if int(dead.get("owner_pid") or 0) not in (0, self._me[0]):
            log.warning("warm: the dashboard that kept %s is gone (pid %s, started %s); the profile is free, "
                        "its robot tab %s is closed by the next action", profile_id, dead.get("owner_pid"),
                        dead.get("owner_started"), target or "-")
        return False

    def _other_owner_live(self, rec: dict) -> bool:
        """ACL-3108: the store record is kept by another dashboard process that is still alive."""
        owner = int(rec.get("owner_pid") or 0)
        return bool(owner and owner != self._me[0]
                    and self._pid_alive(owner, float(rec.get("owner_started") or 0.0)))

    def _adopt(self, label: str, pid: str, port: int) -> dict:
        """Профиль уже открыт с портом: берём в реестр, но не из-под чужого задания (S1, S2)."""
        if self._foreign_owner_live(pid):
            return _result(False, "This profile is kept warm by another dashboard window on this computer. "
                           "Use that window, or close it first. Nothing was changed.", "other_dashboard")
        # ACL-1853: замок профиля теперь по физическому UUID и отказывает словами (в карте не UUID,
        # профиль занят другой операцией ACM). Отказ — обычный ответ, а не исключение: иначе он
        # оборвал бы всю пачку `open_many`.
        from src.fb_ads_rpa.profile_lease import ProfileLeaseError

        try:
            return self._adopt_locked(label, pid, port)
        except ProfileLeaseError as exc:
            return _result(False, f"{exc} Nothing was changed.", _lease_code(exc))

    def _adopt_locked(self, label: str, pid: str, port: int) -> dict:
        from src.fb_ads_rpa.operations import profile_lock

        queue = self._slot_queue()
        # Под замком профиля: таймер льготы чтения берёт тот же замок и не успеет закрыть профиль
        # между «забрали отложенное закрытие» и «вернули его назад».
        with profile_lock(pid):
            prev = None
            try:
                prev = self._pending_close(pid)   # отложенное закрытие после чтения отменяется
            except Exception:
                log.exception("Could not cancel the pending close of %s", label)
            slot = getattr(prev, "slot_id", "") if prev is not None else ""
            from src.fb_ads_rpa.run_telemetry import current_job_id
            own_job = current_job_id()
            excluded = tuple(x for x in (slot,own_job) if x)
            excluded = excluded if len(excluded)>1 else (excluded[0] if excluded else "")
            try:
                # Свой слот чтения исключаем: он держится до закрытия, и без этого окно льготы не усыновить.
                if queue is not None and queue.others_on(pid, excluded):
                    if prev is not None:
                        self._pending_restore(pid, prev)
                    return _result(False, "A job is using this profile right now. Try again after it finishes. "
                                   "Nothing was changed.", "job_running")
            except Exception:
                log.exception("Could not ask the profile queue about %s", label)
            if slot and queue is not None:
                try:
                    queue.release(slot)
                    self._wake_up()
                except Exception:
                    log.exception("Could not release the slot held for %s", label)
        # ACL-2977: профиль уже в реестре (держим тёплым) — `already_open`; найденный запущенным с портом
        # и взятый впервые — `adopted`. Различие только в тексте строки, на реестр и замки не влияет.
        was_warm = self.is_warm(pid)
        # Профиль, поднятый чтением дешборда, — «поднят дешбордом»: человек сам попросил его оставить.
        self.register(pid, account=label, port=port, dashboard_started=prev is not None)
        if was_warm:
            return _result(True, "Already open with automation; kept warm.", "already_open", started=False)
        return _result(True, "Already open; the dashboard attached to it.", "adopted", started=False)

    def _memory_state(self) -> tuple[Any, Any, Any]:
        from src.web import profile_slots as _ps

        memory = (self._memory or _ps.read_memory)()
        settings = (self._settings or _ps.load_settings)()
        return memory, settings, _ps

    @staticmethod
    def _free_more_sentence(memory, settings, _ps, extra_mb: int = 0) -> str:
        """ACL-2369: «Free about X more…» — сколько освободить, чтобы профиль стартовал."""
        free = _ps.format_mb(_ps.free_more_mb(memory, settings, extra_mb))
        if not free:
            return "Close something and try again."
        return (f"Free about {free} more, for example by closing a Multilogin profile "
                "you don't need, then try again.")

    def _slot_refusal_text(self) -> str:
        """Отказ очереди слотов: с цифрой, если память читается, иначе прежний текст."""
        old = "Not started: not enough free memory for another profile. Close something and try again."
        try:
            memory, settings, _ps = self._memory_state()
            if memory is None:
                return old
            return ("Not started: not enough free memory for another profile. "
                    + self._free_more_sentence(memory, settings, _ps, self._memory_need(settings, _ps)[1]))
        except Exception:  # noqa: BLE001
            return old

    def _wait_for_memory(self, cancelled: Callable[[], bool]) -> str:
        """Пусто — памяти хватает. Иначе текст отказа.

        Нужно: профиль (+ запас) + недостающий рост уже запущенных профилей, которые ещё
        прогреваются (моложе `ACL_WARM_SETTLE_S`), с их ЗАМЕРЕННОЙ памятью, если замер есть.

        ACL-2278: задание (publish job) не получает отказ по времени: оно стоит в очереди (жёлтое, с
        цифрами «свободно / нужно»), пока память не появится или его не остановят. Остальные ждут
        `START_MEMORY_WAIT_S`; запрос подготовки соединения (`defer_memory_wait`) не ждёт вовсе.
        """
        job = _JOB_WAIT.get()
        defer = (_DEFER_MEMORY.get() or _QUIET.get()) and job is None
        deadline = self._mono() + START_MEMORY_WAIT_S
        # ACL-2470: nobody queued this start - re-check memory for a short grace (not the 2 minutes), then refuse.
        grace_end = self._mono() + MEMORY_GRACE_S
        try:
            while True:
                mark = self._wake_mark()
                memory, settings, _ps = self._memory_state()
                if memory is None:
                    return ""
                need, growth = self._memory_need(settings, _ps)
                if memory.available_mb >= need:
                    return ""
                used = _ps.used_pct(memory)
                text = (f"Not started: {memory.available_mb / 1024:.1f} GB free, "
                        f"{need / 1024:.1f} GB needed for another profile (memory is {used:.0f}% used; "
                        f"a profile starts while at most {settings.max_used_pct:.0f}% is used"
                        f"{', counting profiles still warming up' if growth else ''}). "
                        f"{self._free_more_sentence(memory, settings, _ps, growth)}")
                if cancelled():
                    return "Stopped while waiting for memory. " + text if job is not None else text
                if job is None:
                    if defer or self._mono() >= min(deadline, grace_end):
                        log.info("%s", text)
                        return memory_hold_text(_ps.format_mb(_ps.free_more_mb(memory, settings, growth)))
                    self._sleep(max(0.1, min(MEMORY_GRACE_POLL_S, grace_end - self._mono())))
                    continue
                else:
                    _show(job, {"hold": "memory_low", "available_mb": int(memory.available_mb),
                                "need_mb": int(need), "reserve_mb": int(settings.reserve_mb),
                                "profile_mb": int(settings.profile_mb), "growth_mb": int(growth),
                                "max_used_pct": settings.max_used_pct, "used_pct": used,
                                "total_mb": int(memory.total_mb)})
                self._idle(mark)
        finally:
            _show(job, None)

    def _memory_fits_now(self) -> bool:
        """One look, no waiting: is there room for one more profile by the ACL-2255 rule?"""
        memory, settings, _ps = self._memory_state()
        if memory is None:
            return True
        need, _growth = self._memory_need(settings, _ps)
        return memory.available_mb >= need

    def _memory_need(self, settings: Any, _ps: Any) -> tuple[int, int]:
        now = self._mono()
        settle = _env_number(SETTLE_ENV, DEFAULT_SETTLE_S, 0.0, 3600.0)
        with self._lock:
            warm_ids = sorted(self._sessions)
            settling = {p for p, t in self._settling.items() if now - t < settle and p in self._sessions}
            self._settling = {p: t for p, t in self._settling.items() if p in settling}
        measured: dict[str, int] = {}
        usage = self._usage
        if usage is None and warm_ids:
            usage = self._usage = _ps.ProfileUsage()
        if usage is not None and warm_ids:
            probe = usage.read(warm_ids)
            if probe.get("status") == "ok":
                measured = {k: int(v) for k, v in (probe.get("per_profile") or {}).items()}
        # ACL-2255: the share of memory in use decides (a profile may start while at most `max_used_pct` is
        # used). A profile already measured is in that share; only one started so recently that no
        # measurement sees it yet is charged by the estimate.
        growth = sum(settings.profile_mb for p in settling if p not in measured)
        memory = (self._memory or _ps.read_memory)()
        keep = _ps.keep_free_mb(memory.total_mb, settings) if memory is not None else settings.reserve_mb
        return keep + growth, growth

    def open_many(self, items: list[tuple[str, Any]], *, job_id: str = "",
                  on_result: Callable[[str, dict], None] | None = None,
                  cancelled: Callable[[], bool] = lambda: False) -> dict[str, dict]:
        """Запуск по очереди, без паузы между запусками (ACL-2668 #14): следующий профиль стартует сразу,
        как только позволяет потолок мест. Не больше одного профиля за раз."""
        results: dict[str, dict] = {}
        from src.fb_api import mlx_session as _mlx
        from src.fb_api import open_timing

        # ACL-1826: пачка = это задание. После потери общей сессии слота B остальные B-старты
        # пропускаются с той же причиной (слот A идёт дальше).
        batch = job_id or f"open-{int(self._wall())}"
        _mlx.begin_batch(batch)
        for label, entry in items:
            if cancelled():
                break
            slot = (getattr(entry, "multilogin_instance", "") or "A").strip().upper() or "A"
            skip = _mlx.refusal(batch, slot, label)
            held: list = []   # ACL-2972: замер этого открытия (пусто у пропущенного)
            if skip:
                res = _result(False, skip["message"], skip["code"], skipped=True)
            else:
                with _mlx.scope(account=label, batch=batch):
                    res = self.open_one(label, entry, job_id=job_id, cancelled=cancelled, timer_out=held)
            results[label] = res
            try:
                if on_result is not None:
                    try:
                        if held:
                            # ACL-2972: только взгляд на вкладку и очередь статуса идут в замер этого открытия.
                            with open_timing.activate(held[0][0]):
                                on_result(label, res)
                        else:
                            on_result(label, res)
                    except Exception:
                        pass
            finally:
                for timer, outcome in held:
                    timer.emit(outcome)
        return results

    # -- закрыть профили (только поднятые дешбордом)
    def close_one(self, label: str, entry: Any) -> dict:
        pid = (getattr(entry, "profile_id", "") or "").strip()
        if not pid:
            return _result(False, "No Multilogin profile is linked to this account.", "no_profile")
        # ACL-1862 (G2): замок профиля на весь обход «осмотр → остановка → проверка → запись паузы».
        # Занят (чтение или публикация в другом процессе) — отказ без ожидания, MLX не зовём.
        with try_lease(pid, busy_message=_CLOSE_BUSY, busy_code="busy") as refusal:
            if refusal:
                return refusal
            return self._close_one_locked(label, entry, pid)

    def _same_window(self, pid: str, port: int | None) -> bool:
        """ACL-3746: после неудачной остановки — то же ли это окно. Ушло, сменило порт или стало открытым руками —
        нет; уходящее и неразличимое считаются тем же: следующий взгляд всё равно сверит порт."""
        kind, now = self._scan([pid]).get(pid, ("unknown", None))
        return kind in ("closing", "unknown") or (kind == "port" and int(now or 0) == int(port or 0))

    def _close_one_locked(self, label: str, entry: Any, pid: str) -> dict:
        kind, port = self._scan([pid]).get(pid, ("unknown", None))
        if kind == "no_port":
            return _result(False, "Not closed: this window was opened in Multilogin by hand. "
                           "Close it there.", "open_by_hand")
        sess = self.session(pid)
        if kind == "none":
            if sess is not None:
                self._forget(pid, stopped=True)
            else:
                self._unmark(pid)
            return _result(True, "Already closed.", "already_closed")
        if sess is None:
            ours = (kind == "port" and self._read_started_port(pid) == int(port or 0)
                    and not self._foreign_owner_live(pid))
        else:
            ours = kind == "port" and sess.dashboard_started and sess.port == int(port or 0)
        if not ours:
            return _result(False, "Not closed: the dashboard did not start this profile, so it leaves it "
                           "open. Close it in Multilogin.", "not_ours")
        # Действие идёт — не закрываем из-под него.
        if sess is not None and not sess.lock.acquire(blocking=False):
            return _result(False, "Not closed: an action is running on this profile. Try again when it ends.",
                           "busy")
        try:
            try:
                if self._close_window is None:
                    return _result(False, "Closing profiles is not available here.", "no_closer")
                closed = self._close_window(entry, label)   # мягкая остановка MLX, без kill
            except Exception as exc:  # noqa: BLE001
                # Профиль мог закрыться, хотя вызов упал: пауза перед запуском всё равно нужна.
                # ACL-3746: окно на месте на том же порту — запись о нём остаётся, Close можно нажать ещё раз.
                self._stops.record(pid, notify=not self._same_window(pid, port))
                return _result(False, f"Multilogin did not close the profile: {scrub(str(exc))}. "
                                      "The window stays open.", "stop_failed")
            if closed == "still_running" and self._same_window(pid, port):
                self._stops.record(pid, notify=False)
                return _result(False, "Multilogin has not finished closing the profile. The window stays open.",
                               "stop_failed")
            self._forget(pid, stopped=True)
            if closed != "still_running":
                # ACL-3739: закрытое окно не держит место, которое за ним оставило чтение.
                try:
                    self._slot_queue().release_profile_kept(pid)
                    self._wake_up()
                except Exception:
                    log.exception("Could not release the slot kept for %s", label)
        finally:
            if sess is not None:
                sess.lock.release()
        log.info("warm: profile of %s closed on request", label)
        return _result(True, "Closed.", "closed")

    # -- аренда вкладки
    def checkout(self, profile_id: str, *, account: str, act: str, mode: str,
                 make_graph: Callable[[Any], Any], ready_timeout: float = 90.0,
                 on_wait: Callable[[str], None] | None = None) -> Lease:
        """Замок профиля → ворота → живая вкладка. Освобождает `Lease.release`."""
        # ACL-1862 (G1): вкладка не даёт права действовать. Замок профиля должен держать вызывающий
        # поток; брать его здесь нельзя — `Lease.release` может прийти из другого потока (отмена),
        # а файловый замок привязан к потоку. Ничего не тронуто, пока замка нет.
        _require_checkout_lease(profile_id)
        sess = self.session(profile_id)
        if sess is None:
            raise WarmError("This profile is not kept warm.", "not_warm")
        # ACL-1138: и сессия, взятая в пул до гейта (старая сборка), — через гейт.
        # Пространство у сессии не записано: гейт спросит оба; «есть» кэшируется.
        # ACL-2822: only the profile's own slot is asked (the map knows it); no slot known -> both, as before.
        refusal = _proxy_refusal(profile_id, _slot_of(account), account)
        if refusal:
            raise WarmError(refusal, "profile_no_proxy")
        if sess.owner == threading.get_ident():
            raise WarmError("This profile's tab is already in use by this action.", "nested")
        sess.lock.acquire()
        sess.owner = threading.get_ident()
        if self.session(profile_id) is not sess:
            # Пока ждали замок, сессию закрыли/забыли (Close profiles): работать не на чем.
            sess.owner = 0
            sess.lock.release()
            raise WarmError("This profile was closed or restarted while waiting; the next attempt "
                            "opens it again.", "profile_closed")
        job = _JOB_WAIT.get()
        try:
            if job is None:
                self.gate.acquire(profile_id, wait_s=_env_number(GATE_WAIT_ENV, DEFAULT_GATE_WAIT_S, 1.0, 3600.0),
                                  on_wait=on_wait, fail_on_memory=True,
                                  memory_gated=False)
            else:
                # ACL-2278: a job never fails for a busy gate or short memory: it stays queued until it can
                # go, or until the user stops it. Only local memory reads; no account is touched.
                try:
                    self.gate.acquire(profile_id, wait_s=float("inf"), on_wait=on_wait,
                                      cancelled=job.cancelled, memory_gated=False,
                                      on_tick=lambda why: _show(job, self.gate.wait_view(why)))
                finally:
                    _show(job, None)
            try:
                graph, state = self._prepare(sess, act, mode, make_graph, ready_timeout)
                self.mark_ready(profile_id)       # ACL-2283: the tab answered; the next profile may start
            except BaseException:
                self.gate.release(profile_id)
                with self._lock:
                    self._starting.pop(profile_id, None)    # ACL-2283: a failed prepare gives the turn back
                raise
        except BaseException:
            sess.owner = 0
            sess.lock.release()
            raise
        return Lease(self, sess, graph, state)

    def _finish(self, sess: WarmSession, stop: BaseException | None) -> None:
        try:
            if isinstance(stop, (LoggedOut, Checkpoint)):
                self._note_login_stop(sess, stop)
            elif isinstance(stop, PolicyBlocked):
                self._leave_for_problem(sess, stop.kind)      # ACL-2549: the buyer may need this tab
            elif isinstance(stop, PageUnresponsive):
                self._drop_tab(sess)   # зависшую не копим: следующая — после охлаждения, свежая
        finally:
            self.gate.release(sess.profile_id)
            sess.owner = 0
            sess.lock.release()

    def _note_login_stop(self, sess: WarmSession, stop: BaseException | None = None) -> None:
        """A checkpoint or login page stop. ACL-2549: the tab that shows the page is LEFT open (the buyer solves it
        there); a token-only logout (page still Ads Manager, `page_seen` False) heals by itself, so its tab is
        dropped as before."""
        sess.logged_out = True
        kind = str(getattr(stop, "kind", "") or "logged_out")
        if stop is None or isinstance(stop, Checkpoint) or getattr(stop, "page_seen", False):
            self._leave_for_problem(sess, kind)
        else:
            self._drop_tab(sess)
            self._save()

    def _leave_for_problem(self, sess: WarmSession, kind: str) -> None:
        sess.problem_kind = kind
        self._leave_tab(sess)
        self._save()

    def _leave_tab(self, sess: WarmSession) -> None:
        """ACL-2549: detach from the robot tab WITHOUT closing it (no click, typing, reload or navigation).

        `sess.target_id` stays, so `known_targets()` protects it from another tab's clean-up; it is also the
        `stale_target` that the next good checkout closes (never the last tab)."""
        tab = sess.tab
        leave = getattr(tab, "leave_open", None)
        if tab is None or not callable(leave):
            self._drop_tab(sess)
            return
        target = str(getattr(tab, "target_id", "") or "")
        sess.tab, sess.graphs = None, {}
        sess.mode_kind, sess.light_since, sess.light_fallback = "ads_manager", 0.0, False
        try:
            leave()
        except Exception:
            log.exception("Could not detach from the robot tab of %s", sess.account)
        if target:
            sess.target_id = sess.stale_target = target

    def _drop_tab(self, sess: WarmSession) -> None:
        tab, sess.tab, sess.graphs = sess.tab, None, {}
        sess.mode_kind, sess.light_since, sess.light_fallback = "ads_manager", 0.0, False
        if tab is not None:
            try:
                tab.close()
            except Exception:
                log.exception("Could not close the robot tab of %s", sess.account)

    def _verify_process(self, sess: WarmSession) -> None:
        """Профиль всё ещё наш и работает с портом; иначе — понятный отказ, запись снимается."""
        kind, port = self._scan([sess.profile_id]).get(sess.profile_id, ("unknown", None))
        if kind == "port" and int(port or 0) == sess.port:
            sess.verified = True
            return
        if kind == "port":
            # Порт другой: перезапуск не нами. Запись про него больше не годится.
            self._forget(sess.profile_id, stopped=False)
            raise WarmError(f"The {sess.account} profile was restarted since it was opened; "
                            "the next attempt connects to it again.", "profile_restarted")
        if kind == "no_port":
            self._forget(sess.profile_id, stopped=False)
            raise WarmError(HAND_MESSAGE, "open_by_hand")
        if kind == "closing":
            raise WarmError(f"The {sess.account} profile is closing; try again in a minute.", "profile_closing")
        if kind == "none":
            self._forget(sess.profile_id, stopped=True)
            # ACL-2262: no button and no waiting text. `prepare_existing` opens a closed profile before
            # the action; this is only the narrow race of a profile closing right after that check.
            raise WarmError(f"The {sess.account} profile closed while the action was starting; "
                            "the next attempt opens it again.", "profile_closed")
        raise WarmError(f"The {sess.account} profile could not be checked on this machine.", "profile_unknown")

    def _remaining(self, cap: float | None = None) -> float:
        deadline = _PREPARE_DEADLINE.get()
        left = 45.0 if deadline is None else deadline-self._mono()
        if left <= 0:
            raise PageFailed("Connection preparation timed out before the action was sent")
        if cap is not None:
            from src.fb_api.cdp import patient_active
            if patient_active():
                cap *= 4.0          # ACL-2283 (B): busy machine - navigation gets a longer cap too
        return min(left,cap) if cap is not None else left

    def _new_tab(self, sess: WarmSession) -> Any:
        if not sess.verified:
            self._verify_process(sess)
        try:
            tab = self._tab_factory(f"http://127.0.0.1:{sess.port}")
        except Exception:
            # Не подключились: профиль закрыли или порт устарел — скажет проверка процесса.
            sess.verified = False
            self._verify_process(sess)
            raise
        # Вкладка от прошлого запуска дешборда осталась в профиле — убираем, чтобы вкладка была одна.
        # Только вкладку умершего процесса (владелец записи мёртв): чужую живую не трогаем (S2).
        stale, sess.stale_target = sess.stale_target, ""
        if stale and stale != getattr(tab, "target_id", ""):
            closer = getattr(tab, "close_target", None)
            if callable(closer):
                closer(stale)
        sess.tab, sess.graphs = tab, {}
        sess.target_id = str(getattr(tab, "target_id", "") or "")
        sess.tab_since = self._wall()
        self._save()
        return tab

    def _fresh(self, sess: WarmSession, act: str, mode: str, make_graph: Callable[[Any], Any],
               timeout: float) -> tuple[Any, dict]:
        self._remaining()
        tab = self._new_tab(sess)
        self._remaining()
        graph = make_graph(tab)
        try:
            graph.install()
            graph.navigate(act, timeout=self._remaining(30.0))
            state = graph.wait_ready(timeout=self._remaining())
        except GraphStop as exc:
            if isinstance(exc, (LoggedOut, Checkpoint)):
                self._note_login_stop(sess, exc)
            raise
        except BaseException:
            self._drop_tab(sess)
            raise
        self._raise_for_state(sess, state)
        self._remaining()
        sess.graphs = {mode: graph}
        sess.logged_out = False
        sess.problem_kind = ""
        return graph, state

    def _raise_for_state(self, sess: WarmSession, state: dict) -> None:
        kind = state.get("kind")
        try:
            from src.fb_api import launch as _launch

            _launch.note_graph_session(sess.profile_id, bool(state.get("has_token")), account=sess.account)
        except Exception:  # noqa: BLE001 — телеметрия не роняет действие
            pass
        if kind == "checkpoint":
            stop = Checkpoint("the profile is on a Facebook checkpoint")
            self._note_login_stop(sess, stop)
            raise stop
        if kind == "login":
            stop = LoggedOut("the profile is logged out of Facebook", page_seen=True)
            self._note_login_stop(sess, stop)
            raise stop
        if not state.get("has_token"):
            self._drop_tab(sess)
            raise PageFailed("Ads Manager did not finish loading (no Graph session in the page); "
                             "the profile may be logged out")

    def _reuse(self, sess: WarmSession, act: str, mode: str,
               make_graph: Callable[[Any], Any], timeout: float) -> tuple[Any, dict] | None:
        """Живая ли вкладка. `None` — мёртвая или зависшая (заменить один раз)."""
        tab = sess.tab
        url = tab.browser_url()
        if not url:
            return None                       # цель исчезла или браузер молчит
        stop = _url_stop(url)
        if stop is not None:
            self._note_login_stop(sess, stop)
            raise stop
        if not _is_ads_manager(url):
            return None                       # about:blank / чужой сайт — не наша рабочая страница
        keep = getattr(tab, "keep_active", None)
        if callable(keep):
            try:
                keep()          # фокус-эмуляция живёт на сессии CDP: подтверждаем (только локальный CDP)
            except Exception:
                return None
        # ACL-2533: a form-photo session pins ONE Page into its helper, so it never reuses a graph of the
        # previous upload (which may be pinned to another Page): a fresh one every time.
        graph = None if mode.startswith("photo") else sess.graphs.get(mode)
        if graph is None:
            graph = make_graph(tab)
        wanted = act[4:] if act.startswith("act_") else act
        if _url_act(url) and _url_act(url) != wanted:
            # Другой кабинет в том же профиле: одна загрузка Ads Manager нужного.
            try:
                graph.install()
                graph.navigate(act, timeout=self._remaining(30.0))
                state = graph.wait_ready(timeout=self._remaining())
            except (LoggedOut, Checkpoint) as exc:
                self._note_login_stop(sess, exc)
                raise exc
            except Exception:
                return None
            self._raise_for_state(sess, state)
            self._remaining()
            sess.graphs = {mode: graph}
            return graph, state
        try:
            state = graph.live_state(timeout=self._remaining(5.0))
        except (LoggedOut, Checkpoint) as exc:
            self._note_login_stop(sess, exc)
            raise
        except Exception:                      # PageUnresponsive, CdpError, TimeoutError: заменяем
            return None
        if state.get("kind") in ("login", "checkpoint"):
            self._raise_for_state(sess, state)
        if state.get("kind") != "ads_manager" or not state.get("has_token"):
            return None
        self._remaining()
        sess.graphs[mode] = graph
        sess.logged_out = False
        sess.problem_kind = ""
        return graph, state

    def _prepare(self, sess: WarmSession, act: str, mode: str,
                 make_graph: Callable[[Any], Any], timeout: float) -> tuple[Any, dict]:
        """An absolute shared deadline covers CDP creation, reuse and one replacement."""
        from src.fb_api.cdp import command_budget, patient_wait
        budget = min(float(timeout),PREPARE_BUDGET_CAP_S)
        # ACL-2283 (B): busy machine (CPU at the level or other profiles warming) - a tab that has not
        # answered yet is not called unresponsive for several minutes. Idle machine: today's limit.
        patient_s = _env_number(PATIENT_READY_ENV, DEFAULT_PATIENT_READY_S, 0.0, 3600.0)
        check = None
        limit, quiet = self._patience_limit(sess.profile_id, patient_s, reads=self._reads_may_wait(mode))
        if limit > budget:
            # ACL-2299 (C): a read-only action (Check plan) waits on any machine - the full limit when busy,
            # a short one when idle; a write only on a busy one.
            check = self.patience_check(sess.profile_id, limit, always=quiet)
            if check is not None:
                budget = limit
        token = _PREPARE_DEADLINE.set(self._mono()+budget)
        try:
            with command_budget(budget), patient_wait(check) if check else contextlib.nullcontext():
                return self._prepare_owned(sess,act,mode,make_graph)
        except GraphStop as stop:
            self.annotate_stop(stop, sess)       # ACL-2299: CPU / memory / page_count go into the stop row
            self._drop_tab(sess)
            raise
        finally:
            _PREPARE_DEADLINE.reset(token)

    def _patience_limit(self, profile_id: str, full_s: float, *, reads: bool,
                        idle_left_s: float | None = None) -> tuple[float, bool]:
        """`(seconds to wait for a silent tab, load-independent)`: busy machine - the full limit; an idle machine
        - nothing, except a read-only Check plan (and, ACL-2316, a step of a publish job where nothing was
        sent yet), which gets the short `ACL_READ_IDLE_WAIT_S` (0 - none). `idle_left_s` is what is left
        of that short wait for the lease, so repeated freezes never add up to more than one."""
        if self._busy_now(profile_id, sticky=True):
            return full_s, False
        if reads:
            idle = _env_number(READ_IDLE_WAIT_ENV, DEFAULT_READ_IDLE_WAIT_S, 0.0, 600.0)
            if idle_left_s is not None:
                idle = min(idle, max(0.0, idle_left_s))
            return min(full_s, idle), True
        return 0.0, False

    @staticmethod
    def _reads_may_wait(mode: str) -> bool:
        return bool(_READ_PATIENT.get()) and mode == "read"

    def patience_check(self, profile_id: str, limit_s: float, *, always: bool = False,
                       min_s: float = 0.0) -> Callable[[], bool] | None:
        """ACL-2283 (B) / ACL-2299: `check()` says "keep waiting for the silent tab"; None - the machine is idle.

        One helper for readiness at the start and for a freeze in the middle of a job: busy machine (the
        same CPU reading and level as the staggered start) waits up to `limit_s`; the load is re-read at
        most every 5 s and a quiet machine ends the wait. `always` (read-only action) ignores the load.
        ACL-2341: `min_s` - a quiet machine never ends the wait before this (the idle wait of the same call).
        """
        if not always and not self._busy_now(profile_id, sticky=True):
            return None
        until = self._mono()+limit_s
        seen = [self._mono(), True]
        busy_at = [self._mono()]
        floor = self._mono()+min(limit_s, max(0.0, min_s))

        def check() -> bool:
            now = self._mono()
            if now >= until:
                return False
            if always or now < floor:
                return True
            if now - seen[0] >= 5.0:      # re-read the machine at most every 5 s; load gone = idle limit
                seen[0] = now
                if self._busy_now(profile_id):
                    busy_at[0] = now
                # ACL-2341: one quiet reading is a flicker; the load is gone after a quiet spell
                seen[1] = now - busy_at[0] < QUIET_ENDS_WAIT_S
            return bool(seen[1])
        return check

    def annotate_stop(self, stop: BaseException, sess: "WarmSession | None" = None, **extra: Any) -> dict:
        """ACL-2299: local readings (CPU %, memory %, page_count) on a stop, for its telemetry row. Never raises."""
        try:
            snap = self.load_snapshot(getattr(sess, "profile_id", ""))
            tab = getattr(sess, "tab", None)
            load = {"cpu_pct": snap.get("cpu_pct"), "memory_pct": snap.get("used_pct"),
                    "busy": bool(snap.get("busy")),
                    "page_count_before": getattr(tab, "page_count_before", None),
                    "page_count_after": getattr(tab, "page_count_after", None),
                    "closed_restored_tabs": getattr(tab, "closed_restored", 0), **extra}
            prior = getattr(stop, "tab_load", None)
            stop.tab_load = {**(prior if isinstance(prior, dict) else {}), **load}
        except Exception:  # noqa: BLE001 - a missing reading must not hide the stop
            pass
        return getattr(stop, "tab_load", {})

    def patience_for(self, sess: "WarmSession") -> "TabPatience":
        return TabPatience(self, sess)

    def _busy_now(self, profile_id: str, *, sticky: bool = False) -> bool:
        """`sticky` (the start of a wait): busy memory counts too, and a machine busy within `BUSY_STICKY_S` still does."""
        try:
            snap = self.load_snapshot(profile_id)
            now = self._mono()
            with self._lock:
                if snap["busy"] or (sticky and snap.get("memory_high")):
                    self._busy_seen = now
                    return True
                return bool(sticky and self._busy_seen is not None and now - self._busy_seen < BUSY_STICKY_S)
        except Exception:  # noqa: BLE001 - unknown = idle limit
            return False

    # -- ACL-2341: one stall of the machine/network shows as several tabs freezing together
    def note_freeze(self, profile_id: str) -> None:
        with self._lock:
            self._freezes[profile_id] = self._mono()

    def note_answer(self, profile_id: str) -> None:
        """This profile's tab answered: it is no longer part of a stall."""
        with self._lock:
            self._freezes.pop(profile_id, None)

    def shared_stall(self, profile_id: str) -> bool:
        """True when another profile that is still frozen froze within `SHARED_STALL_WINDOW_S` of this one."""
        with self._lock:
            mine = self._freezes.get(profile_id)
            if mine is None:
                return False
            return any(p != profile_id and abs(mine - t) <= SHARED_STALL_WINDOW_S
                       for p, t in self._freezes.items())

    def _prepare_owned(self,sess,act,mode,make_graph):
        self._remaining()
        from src.fb_api import light_tab as _light
        light = _light.enabled()                  # ACL-2344: read once per lease (spec 5.1)
        if not light:
            # ACL-2591: reported only when the switch was explicitly turned off
            self._record_light(sess, mode="ads_manager", handover_ok=False, fallback_reason="flag_off")
        # ACL-2533: a form-photo upload needs the Ads Manager page (fb_dtsg/lsd, a fresh per-Page helper
        # pin); the light page has neither. ACL-2593: so does a publish job that will upload a background:
        # the caller says so before the lease starts. Only this lease runs on the Ads Manager tab; switching
        # the kept tab's kind drops it below, which is fine for a button press.
        forced = "form_photo_upload" if mode.startswith("photo") else _light.forced_reason()
        if light and forced:
            light = False
            self._record_light(sess, mode="ads_manager", fallback_reason=forced, forced=True)
        if light and sess.light_fallbacks >= self.LIGHT_FALLBACK_LIMIT:
            light = False                         # this profile's light page keeps failing: keep its Ads Manager tab
        had_tab = sess.tab is not None and not getattr(sess.tab,"closed",False)
        if had_tab and (sess.mode_kind == "light") != light:
            # the switch changed since this tab was made, or the last lease fell back to the Ads Manager tab:
            # this lease starts in the mode asked for
            self._drop_tab(sess)
            sess.verified = False
            had_tab = False
        if light:
            return self._prepare_light(sess, act, mode, make_graph, had_tab)
        if had_tab:
            got = self._reuse(sess,act,mode,make_graph,self._remaining())
            if got is not None:
                self._remaining()
                return got
            self._drop_tab(sess)
            sess.verified = False
        try:
            return self._fresh(sess,act,mode,make_graph,self._remaining())
        except PageUnresponsive:
            self._drop_tab(sess)
            if had_tab:
                raise
            self._remaining()
            sess.verified = False
            return self._fresh(sess,act,mode,make_graph,self._remaining())

    # -- ACL-2344: the light work tab (on by default; ACL_LIGHT_WORK_TAB=0 is the emergency off-switch)
    #: Decision 5: a light session takes the token again after this long even when nothing failed.
    LIGHT_MAX_AGE_S = 6 * 3600.0
    #: After this many consecutive light fallbacks on one profile the light mode is skipped for it (and its
    #: Ads Manager tab is kept) until the dashboard restarts; the lease that reaches the limit is recorded.
    LIGHT_FALLBACK_LIMIT = 2

    def _prepare_light(self, sess, act, mode, make_graph, had_tab):
        if had_tab:
            got = self._reuse_light(sess, act, mode, make_graph)
            if got is not None:
                self._remaining()
                return got
            self._drop_tab(sess)
            sess.verified = False
        return self._fresh_light(sess, act, mode, make_graph)

    def _light_recapture_fn(self, sess: WarmSession) -> Callable[[Any, float], dict]:
        """A lost token on the light tab: one capture tab of THIS profile, one Ads Manager load, hand-over."""
        from src.fb_api import light_tab as _light

        def recapture(graph: Any, timeout: float) -> dict:
            url = f"http://127.0.0.1:{sess.port}"
            return _light.capture_into(graph, lambda: self._tab_factory(url), sess.light_act, timeout=timeout)
        return recapture

    def _record_light(self, sess: WarmSession, **row: Any) -> None:
        try:
            from src.fb_api import launch as _launch
            _launch._record({"event": "fb_api_tab_context", "ok": True, "phase": "light_lease", **row})
        except Exception:  # noqa: BLE001 - telemetry never fails the action
            pass

    def _fresh_light(self, sess: WarmSession, act: str, mode: str, make_graph: Callable[[Any], Any]):
        """Spec 5.2: capture tab as today -> light work tab -> hand-over -> capture tab closed.

        Any failure after the capture tab is ready falls back to it (today's mode) for this tab; the work tab
        is closed. A login/checkpoint/no-token capture stops exactly as today, and no work tab is opened.
        """
        from src.fb_api import light_tab as _light

        self._remaining()
        capture = self._new_tab(sess)
        began = self._mono()
        cap_graph = make_graph(capture)
        try:
            cap_graph.install()
            cap_graph.navigate(act, timeout=self._remaining(30.0))
            state = cap_graph.wait_ready(timeout=self._remaining())
        except GraphStop as exc:
            if isinstance(exc, (LoggedOut, Checkpoint)):
                self._note_login_stop(sess, exc)
            raise
        except BaseException:
            self._drop_tab(sess)
            raise
        self._raise_for_state(sess, state)
        self._remaining()
        work = graph = None
        reason = ""
        try:
            work = self._tab_factory(f"http://127.0.0.1:{sess.port}")
            doc, reason = _light.open_light_document(work)
            if doc is None:
                raise _LightNotReady(reason)
            graph = make_graph(work)
            graph.install()
            graph.bind_act(act)
            reason = graph.receive_from(cap_graph)
            if reason:
                raise _LightNotReady(reason)
        except (_LightNotReady, Exception) as exc:  # noqa: BLE001 - every failure here falls back
            reason = reason or ("light_doc_failed" if not isinstance(exc, _LightNotReady) else str(exc))
            _light.settle_and_close(work)
            sess.graphs = {mode: cap_graph}
            sess.logged_out = False
            sess.problem_kind = ""
            sess.light_fallback = True
            sess.light_fallbacks += 1
            self._record_light(sess, mode="ads_manager", handover_ok=False, fallback_reason=reason,
                               capture_tab_closed=False, capture_open_s=round(self._mono() - began, 1),
                               light_fallbacks=sess.light_fallbacks,
                               light_disabled_for_profile=sess.light_fallbacks >= self.LIGHT_FALLBACK_LIMIT)
            return cap_graph, state
        # the hand-over is acknowledged: the work tab becomes the session tab, the heavy page goes
        graph.light_recapture = self._light_recapture_fn(sess)
        sess.tab, sess.graphs = work, {mode: graph}
        sess.target_id = str(getattr(work, "target_id", "") or "")
        sess.mode_kind, sess.light_since, sess.light_act = "light", self._wall(), act
        sess.light_fallbacks = 0
        sess.tab_since = self._wall()
        sess.logged_out = False
        sess.problem_kind = ""
        closed = True
        try:
            cap_graph._eval_helper(".retire()", timeout=10.0)
        except Exception:  # noqa: BLE001
            pass
        try:
            capture.close()
        except Exception:  # noqa: BLE001
            closed = False
        self._save()
        mb = _light.heap_used_mb(work)
        self._record_light(sess, mode="light", handover_ok=True, fallback_reason=None,
                           capture_tab_closed=closed, capture_open_s=round(self._mono() - began, 1),
                           **({"work_tab_mb": mb} if mb is not None else {}))
        return graph, {**state, "light": True}

    def _reuse_light(self, sess: WarmSession, act: str, mode: str, make_graph: Callable[[Any], Any]):
        """A kept light tab: still our document, still a token. `None` - replace it (one fresh light start).

        No navigation on an account switch (the light tab serves every account, spec 5.7 `_reuse`); a new
        helper mode gets the token world-to-world from a helper of the same tab.
        """
        from src.fb_api import light_tab as _light

        tab = sess.tab
        url = tab.browser_url()
        if not url:
            return None
        stop = _url_stop(url)
        if stop is not None:
            self._note_login_stop(sess, stop)
            raise stop
        if url != _light.LIGHT_URL or getattr(tab, "light", None) is None:
            return None
        if self._wall() - sess.light_since >= self.LIGHT_MAX_AGE_S:
            return None                                   # decision 5: re-capture after 6 h
        keep = getattr(tab, "keep_active", None)
        if callable(keep):
            try:
                keep()
            except Exception:  # noqa: BLE001
                return None
        if tab.light.document_intact(timeout=self._remaining(5.0)):
            return None                                   # reloaded or replaced: the token is gone
        graph = sess.graphs.get(mode)
        if graph is None:
            donor = next((g for g in sess.graphs.values() if g is not None), None)
            if donor is None:
                return None
            graph = make_graph(tab)
            graph.install()
            graph.bind_act(act)
            graph.light_recapture = self._light_recapture_fn(sess)
            if graph.receive_from(donor):
                return None
        else:
            graph.bind_act(act)
        sess.light_act = act
        try:
            state = graph.live_state(timeout=self._remaining(5.0))
        except (LoggedOut, Checkpoint) as exc:
            self._note_login_stop(sess, exc)
            raise
        except Exception:  # noqa: BLE001
            return None
        if state.get("kind") in ("login", "checkpoint"):
            self._raise_for_state(sess, state)
        if not state.get("has_token"):
            return None
        graph.light_recaptures = 0                         # the re-capture bound is per lease
        sess.graphs[mode] = graph
        sess.logged_out = False
        sess.problem_kind = ""
        return graph, state


    def lease_to_ads_manager(self, lease: "Lease", act: str, mode: str, make_graph: Callable[[Any], Any],
                             reason: str, *, timeout: float = 90.0) -> Any:
        """ACL-2593: a light lease needs the Ads Manager page after all (a form-background upload reached it).

        The light tab is closed and the SAME lease continues on a fresh Ads Manager tab (the profile lock and
        the gate are still held). Returns the new graph; the old one is dead. Nothing is sent by this call.
        """
        from src.fb_api import light_tab as _light

        sess = lease._session
        if sess.mode_kind != "light":
            return lease.graph
        with _light.force_ads_manager(reason):
            graph, state = self._prepare(sess, act, mode, make_graph, timeout)
        lease.graph, lease.state, lease.tab = graph, state, sess.tab
        try:
            graph.patience = self.patience_for(sess)
        except Exception:  # noqa: BLE001 - fakes without attributes
            pass
        return graph


class _LightNotReady(Exception):
    """The light page could not be prepared; the message is a `light_tab.REASONS` code."""


class PatientEpisode:
    """ACL-2299 (B): one wait for a tab that stopped answering in the middle of a job."""

    def __init__(self, owner: "TabPatience", check: Callable[[], bool], stop: BaseException, *, shared: bool = False):
        self._owner = owner
        self._check = check
        self.stop = stop
        self.shared = shared            # ACL-2341: several tabs froze together - a machine/network stall
        self.began = owner.registry._mono()
        self._job = _JOB_WAIT.get()
        self._charged = False

    @property
    def waited_s(self) -> float:
        return round(self._owner.registry._mono()-self.began, 1)

    def wait(self, sleep: Callable[[float], None]) -> bool:
        """True - look again after a pause; False - the user stopped the job, the load is gone or the limit passed."""
        try:
            if self._job is not None and self._job.cancelled():
                return False
            reg = self._owner.registry
            if not self.shared and reg.shared_stall(self._owner.sess.profile_id):
                # a second tab froze while this one waited: from now on it is one stall, wait out the full budget
                self.shared = True
                left = _env_number(PATIENT_READY_ENV, DEFAULT_PATIENT_READY_S, 0.0, 3600.0) - self._owner.spent_s
                self._check = reg.patience_check(self._owner.sess.profile_id, max(0.0, left - self.waited_s),
                                                 always=True) or self._check
            if not self._check():
                return False
        except Exception:  # noqa: BLE001
            return False
        # ACL-2278: a wait is activity, not silence - beat the watcher so `step_stuck` stays quiet.
        try:
            from src.fb_ads_rpa import run_telemetry as _rt
            _rt.beat()
        except Exception:  # noqa: BLE001
            pass
        snap = self._owner.snapshot()
        _show(self._job, {"hold": "machine_stalled" if self.shared else "machine_busy",
                          "cpu_pct": snap.get("cpu_pct"), "cpu_level": snap.get("cpu_level"),
                          "running": snap.get("running"), "warming": snap.get("warming")})
        sleep(MIDJOB_POLL_S)
        return True

    def settle(self) -> None:
        """Leave the wait without a verdict (another exception): charge the time, clear the display."""
        _show(self._job, None)
        if not self._charged:
            self._charged = True
            self._owner.charge(self.waited_s)

    def finish(self, stop: BaseException | None) -> None:
        """The wait is over: the tab answered (`stop` None) or the limit passed (`stop` is raised by the caller)."""
        _show(self._job, None)
        waited = self.waited_s
        if not self._charged:
            self._charged = True
            # ACL-2341: a freeze that cleared still draws from the lease budget (one budget, ACL-2299), but not
            # from the short idle wait: that wait is per unresolved freeze, so an earlier long wait that
            # recovered (a `resource_wait` row for the owner) cannot leave the next freeze 21 s.
            self._owner.charge(waited, resolved=stop is None)
        if stop is None:
            self._owner.registry.note_answer(self._owner.sess.profile_id)
        else:
            self._owner.registry.annotate_stop(stop, self._owner.sess, waited_s=waited, waited_patiently=True)
            if self._owner.registry.shared_stall(self._owner.sess.profile_id):
                # ACL-2341: owner-facing text - the whole machine stalled, not one account's Ads Manager
                stop.args = (SHARED_STALL_TEXT,)
                stop.tab_load = {**getattr(stop, "tab_load", {}), "shared_stall": True}
        try:
            from src.fb_ads_rpa import run_telemetry as _rt
            _rt.record("job_phase", stop is None, note="tab_patience", duration_s=waited,
                       diag={"account": self._owner.sess.account, "recovered": stop is None})
        except Exception:  # noqa: BLE001
            pass


class TabPatience:
    """ACL-2299 (B): given to the graph of a lease; decides how a tab frozen MID-JOB is treated.

    Busy machine (same CPU reading as ACL-2283 B): wait up to the patient limit, then the caller retries
    (read) or goes on to its own reconcile (write: nothing was resent by the wait). Idle machine: no wait,
    the ACL-2262 pause applies as before. A Check plan read waits on any machine.
    """

    def __init__(self, registry: "WarmRegistry", sess: "WarmSession"):
        self.registry = registry
        self.sess = sess
        self.idle_spent_s = 0.0     # ACL-2341: the part of it that the short idle wait counts (unresolved waits only)
        self.spent_s = 0.0          # seconds waited so far by this lease (one budget for all its episodes)

    def snapshot(self) -> dict:
        try:
            return self.registry.load_snapshot(self.sess.profile_id)
        except Exception:  # noqa: BLE001
            return {}

    def begin(self, stop: BaseException, *, writes: bool) -> "PatientEpisode | None":
        """Start a wait, or None (idle machine / budget spent): the caller raises the stop. All episodes of
        one lease draw from ONE budget (`ACL_PATIENT_READY_S`), so retries never multiply the wait."""
        full = _env_number(PATIENT_READY_ENV, DEFAULT_PATIENT_READY_S, 0.0, 3600.0)
        left = full - self.spent_s
        # ACL-2316: a tab frozen mid-job waits the short idle wait on ANY machine - a Check plan read and a publish
        # step alike. `begin` is only reached for steps where nothing of this call was sent (see `_patiently`).
        idle_cap = _env_number(READ_IDLE_WAIT_ENV, DEFAULT_READ_IDLE_WAIT_S, 0.0, 600.0)
        pid = self.sess.profile_id
        # ACL-2341: `begin` is only reached where nothing of this call was sent (see `_patiently`), so a silent tab is
        # waited for the short idle wait on any machine - a read-only graph (Check plan dry run), a publish step, and
        # the first call after the profile opened alike. A Check plan stopped after ~30 s with no tab_patience row
        # because a quiet machine with `writes=False` got no wait.
        self.registry.note_freeze(pid)
        limit, quiet = self.registry._patience_limit(pid, left,
                                                     reads=True,
                                                     idle_left_s=idle_cap - self.idle_spent_s)
        shared = self.registry.shared_stall(pid)
        if shared and left > 0:
            limit, quiet = left, True        # a machine/network stall: the full limit, whatever the load reads
        check = (self.registry.patience_check(pid, limit, always=quiet, min_s=min(left, idle_cap - self.idle_spent_s))
                 if limit > 0 else None)
        if check is None:
            self.registry.annotate_stop(stop, self.sess, waited_s=0.0, patience_spent_s=round(self.spent_s, 1))
            return None
        return PatientEpisode(self, check, stop, shared=shared)

    def charge(self, seconds: float, *, resolved: bool = False) -> None:
        seconds = max(0.0, float(seconds))
        self.spent_s += seconds
        if not resolved:
            self.idle_spent_s += seconds


# ───────────────────────── подставляемые части ─────────────────────────

def _chip(state: str, text: str, title: str, *, since: str = "", closable: bool = False,
          busy: bool = False) -> dict:
    return {"state": state, "text": text, "title": title, "since": since,
            "closable": bool(closable), "busy": bool(busy)}


def _open_step(name: str):
    from src.fb_api import open_timing

    return open_timing.step(name)


def _open_note(key: str, value: Any, *, first: bool = False) -> None:
    """ACL-2972: короткая отметка в событии `profile.open` (без идентификаторов); без замера — ничего."""
    from src.fb_api import open_timing

    open_timing.note(key, value, first=first)


def _slot_of(account: str) -> str:
    """ACL-2822: слот Multilogin аккаунта из карты ("A"/"B"); пусто — карта не знает аккаунта."""
    try:
        from src.fb_api import mlx_session

        return mlx_session.instance_of(account) if account else ""
    except Exception:  # noqa: BLE001
        return ""


def _proxy_refusal(profile_id: str, instance: str, label: str) -> str:
    """Текст отказа, если у профиля в Multilogin нет прокси (ACL-1138); иначе пусто."""
    from types import SimpleNamespace

    from src.fb_ads_rpa import profile_proxy_gate, profile_trouble

    try:
        profile_proxy_gate.ensure_profile_has_proxy(
            SimpleNamespace(profile_id=profile_id, multilogin_instance=instance), label or profile_id)
    except profile_trouble.ProfileStop as stop:
        return profile_trouble.message(stop.code) or str(stop)
    return ""


def _require_checkout_lease(profile_id: str) -> None:
    """ACL-1862 (G1): `checkout` закрыт без замка физического профиля у вызывающего потока."""
    from src.fb_ads_rpa.operations import profile_lock
    from src.fb_ads_rpa.profile_lease import ProfileLeaseError

    try:
        held = profile_lock(profile_id).held_by_current_thread()
        message = "This profile is not reserved by this action; nothing was changed."
    except ProfileLeaseError as exc:
        held, message = False, f"{exc} Nothing was changed."
    if not held:
        _lease_refused("profile_lease", "checkout")
        raise WarmError(message, "profile_lease")


@contextlib.contextmanager
def try_lease(pid: str, *, busy_message: str, busy_code: str):
    """ACL-1862: неблокирующий замок физического профиля; даёт `None` (замок взят) или готовый отказ.

    Занят другой операцией ACM (в том числе другим процессом) — обычный ответ `_result`, а не
    исключение и не ожидание: один занятый профиль не рвёт пачку и не вешает кнопку на минуты.
    Папка замков недоступна / в карте не UUID — `profile_lease` со словами ошибки. Отказ ничего не
    меняет и не уходит в обычный браузер. Тот же помощник берёт ACL-2091 («показать окно»).
    """
    from src.fb_ads_rpa.operations import profile_lock
    from src.fb_ads_rpa.profile_lease import ProfileLeaseError

    lease = None
    refusal = None
    try:
        candidate = profile_lock(pid)
        if candidate.acquire(blocking=False):
            lease = candidate
        else:
            refusal = _result(False, busy_message, busy_code)
    except ProfileLeaseError as exc:
        refusal = _result(False, f"{exc} Nothing was changed.", _lease_code(exc))
    if refusal is not None:
        _lease_refused(refusal["code"])
        yield refusal
        return
    try:
        yield None
    finally:
        lease.release()


def _lease_refused(code: str, path: str = "") -> None:
    """Строка в журнал пилота: что отказали, без id профиля и аккаунта."""
    try:
        from src.fb_api import telemetry

        telemetry.record({"event": "profile_lease_refused", "code": code, **({"path": path} if path else {})})
    except Exception:  # noqa: BLE001 — журнал не должен ломать отказ
        pass


_CLOSE_BUSY = "Not closed: another ACM operation is using this profile. Try again when it ends. Nothing was changed."
_OPEN_BUSY = "Not started: another ACM operation is using the {label} profile. Nothing was started."


def _lease_code(exc: BaseException) -> str:
    """ACL-3173: an account with a buyer is "held" (no retry), any other lease refusal "profile_lease"."""
    from src.web.buyer_holds import ProfileHeld

    return "held" if isinstance(exc, ProfileHeld) else "profile_lease"


def _result(ok: bool, message: str, code: str, **extra: Any) -> dict:
    return {"ok": ok, "message": message, "code": code, "started": bool(extra.pop("started", False)),
            **extra}


def scan_local(profile_ids: list[str]) -> dict[str, tuple[str, int | None]]:
    """Один обход процессов на все профили: `{profile_id: (kind, port)}`. Только чтение."""
    try:
        import psutil  # type: ignore
    except Exception:
        return {pid: ("unknown", None) for pid in profile_ids}
    try:
        procs = list(psutil.process_iter(["name", "exe"]))
    except Exception:
        return {pid: ("unknown", None) for pid in profile_ids}
    # ACL-2971: командную строку читаем один раз и только у Mimic/MLX-процессов.
    procs = [p for p in procs if _fb_profile.is_mimic_exe((getattr(p, "info", None) or {}).get("exe"))
             and _fb_profile.with_mimic_details(p) is not None]

    def listens(proc: Any, port: int) -> bool:
        try:
            return any(c.status == psutil.CONN_LISTEN and c.laddr.port == port
                       for c in proc.net_connections(kind="tcp"))
        except Exception:
            return False

    out: dict[str, tuple[str, int | None]] = {}
    for pid in profile_ids:
        try:
            # Браузер, переживший нашу недавнюю остановку, — "closing", а не порт.
            out[pid] = _fb_profile.local_debug_port(
                pid, process_iter=lambda: procs, profile_dir=lambda pid=pid: _fb_profile.find_profile_dir_fast(pid),
                listens=listens, stopped_at=_stop_log.default().recent_stop_at(pid))
        except Exception:
            out[pid] = ("unknown", None)
    return out


def _default_cpu() -> float | None:
    """Machine CPU share over a short local sample; None when it cannot be read."""
    try:
        import psutil  # type: ignore

        return float(psutil.cpu_percent(interval=0.5))
    except Exception:  # noqa: BLE001
        return None


def _default_tab(cdp_url: str) -> Any:
    from src.fb_api.cdp import PageTab

    return PageTab.open(cdp_url)


def _held_elsewhere(msg: str) -> bool:
    """MLX: profile held by another machine/user (same marks as fb_ads_rpa.browser._start_held_elsewhere, ACL-2300)."""
    return any(mark in msg for mark in ("another device", "other device", "another machine",
                                        "another user", "different user"))


def _default_start(profile_id: str, folder_id: str, instance: str) -> Any:
    return _fb_profile.open_profile(profile_id, folder_id, instance)


def _default_lock_state(profile_id: str, instance: str) -> str | None:
    from src.fb_api import profile as _p

    return _p._default_launcher(instance).profile_run_state(profile_id)


def _default_release_lock(profile_id: str, folder_id: str, instance: str) -> None:
    from src.fb_api import profile as _p

    _p._default_launcher(instance).release_stale_lock(profile_id, folder_id=folder_id or None)


def _default_pending_close(profile_id: str) -> Any:
    """Забрать у чтения отложенное закрытие профиля (`CLOSE_GRACE_S`) и вернуть его запись."""
    from src.analysis_agent import account_spend as _as

    return _as.take_pending_close(profile_id)


def _default_pending_restore(profile_id: str, prev: Any) -> None:
    from src.analysis_agent import account_spend as _as

    with _as._PENDING_LOCK:
        _as._PENDING_CLOSE.setdefault(profile_id, prev)


def _default_slot_queue() -> Any:
    from src.web import publish_jobs

    return publish_jobs._slots


_REGISTRY: WarmRegistry | None = None
_REGISTRY_LOCK = threading.Lock()


def registry() -> WarmRegistry:
    global _REGISTRY
    with _REGISTRY_LOCK:
        if _REGISTRY is None:
            _REGISTRY = WarmRegistry()
            _REGISTRY._stops.on_stop(_REGISTRY.forget_stopped)
        return _REGISTRY

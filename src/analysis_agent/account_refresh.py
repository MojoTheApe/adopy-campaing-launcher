"""ACL-2063: очередь обновления списка кампаний аккаунтов (только структура).

До «Profiles at once» аккаунтов читаются сразу, аккаунт - одним чтением (ACL-2668). Порядок: action > retry > attention
> schedule. Свежий аккаунт (снимок ok/partial/empty моложе часа) не читается. Сбой одного
аккаунта не останавливает очередь: чекпоинт, лимит Meta, отказ по политике, разлогин,
зависшая вкладка и потолок вызовов помечают только свой аккаунт (ACL-2668, решение 1).
Паузу всей очереди с одной причиной ставит только сбой машины: Multilogin не запущен
или его сессия/токен мертвы, выключенный API, недоступное общее состояние машины.
Периода здесь нет: даты читать аккаунты не заставляют.
"""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
import heapq
import hashlib
import logging
import os
import threading
import time
import sys
from datetime import datetime, timezone
from typing import Callable, Literal

from src.analysis_agent import campaign_inventory
from src.analysis_agent.campaign_inventory import Snapshot, run_read
from src.analysis_agent.account_refresh_state import RefreshStore
from src.analysis_agent.account_refresh_machine import MachineStore, binding, CoordinationError, MACHINE_STOP_KIND

log = logging.getLogger(__name__)

FRESH_S = 3600.0
#: `open` (ACL-2419): профиль только что открыт кнопкой Open — статус кабинета обновляется
#: тем же чтением, что и список; приоритет как у Retry, но паузу очереди он не обходит.
PRIORITY = {"action": 0, "retry": 1, "open": 1, "attention": 2, "schedule": 3}
WINDOWS = ("08:00", "13:00", "18:00")


def current_window(now: datetime) -> str | None:
    return next((w for w in reversed(WINDOWS) if now.strftime("%H:%M") >= w), None)


def auto_refresh_enabled(port: int) -> bool:
    if (os.environ.get("ACL_WEB_USER") or "").strip():
        return False   # ACL-3098 M7: в ребёнке веб-режима кабинеты читаются только по запросу
    value = os.environ.get("ACL_AUTO_REFRESH", "").strip().lower()
    if value:
        return value in {"1", "true", "yes", "on"}
    return bool(getattr(sys, "frozen", False)) or port == 9090

def _publishing_busy() -> bool:
    """A publish job is live or queued (ACL-2260; a kept window does not count, ACL-2668). No import side effects."""
    module = sys.modules.get("src.web.publish_jobs")
    try:
        return bool(module is not None and module.publishing_busy())
    except Exception:  # noqa: BLE001 - unreadable state must not stop the reads for good
        return False


#: Коды ошибки снимка, общие для всей машины: код → (причина, сколько секунд ждать | None).
#: ACL-2668 (решение 1): только поломки машины. Всё, что случилось с одним аккаунтом
#: (чекпоинт, лимит Meta, политика, потолок вызовов), сюда не входит и помечает лишь его строку.
_GLOBAL_CODES: dict[str, tuple[str, float | None]] = {
    campaign_inventory.NEEDS_API_CODE: (
        "Account reads are off: the API backend is not enabled on this server. Enable it, then press Retry.", None),
    "mlx_session_lost": ("Multilogin lost its session. Reopen Multilogin, then press Retry.", None),
    "mlx_token_expired": ("The Multilogin token has expired. Update it in Multilogin, then press Retry.", None),
    "mlx_token_workspace": ("The Multilogin token belongs to another workspace. Fix it, then press Retry.", None),
    "coordination_unavailable": ("The machine account-read state is unavailable. Restore access, then press Retry.", None),
}

#: Вид единственной оставшейся паузы машины (в общем `state.json` и в локальном хранилище очереди).
MACHINE_HALT_KIND = MACHINE_STOP_KIND

#: ACL-2653: a read that stays "updating" longer than this ends as failed (the row then shows Retry).
STUCK_UPDATING_S = 1200.0
STUCK_TEXT = "The read did not finish in 20 minutes. Press Retry."


def _action_text(trigger: str) -> str:
    """Human text of the action that found a stop (`a background read`, `Retry`...)."""
    try:
        from src.fb_api import account_blocks

        return account_blocks.ACTION_TEXT.get(account_blocks.action_for_trigger(trigger.split(":")[0]), "a read")
    except Exception:  # noqa: BLE001
        return "a read"


def _parse_utc(value: str) -> float | None:
    try:
        return datetime.fromisoformat(value).timestamp()
    except (TypeError, ValueError):
        return None


def is_fresh(account: str, *, now: float | None = None) -> bool:
    """Успешный снимок, включая пустой аккаунт, моложе часа без стопа/упавшего шага."""
    snap = campaign_inventory.get_snapshot(account)
    if snap is None or snap.state not in ("ok", "partial", "empty"):
        return False
    # Неполное чтение после сбоя не считается удачей даже при сохранённых кампаниях.
    if classify(snap) != "ok":
        return False
    # Неудачная последняя попытка сохраняет хороший снимок для показа, но
    # его возраст не должен скрывать ошибку и Retry. Новая удача очищает attempt.
    attempt = campaign_inventory.get_attempt(account)
    if attempt and attempt.get("state") == "failed":
        return False
    done = _parse_utc(snap.finished_at_utc)
    if done is None:
        return False
    return 0 <= (time.time() if now is None else now) - done < FRESH_S


def _profile_held(account: str) -> bool:
    """ACL-2091: the physical profile of this account has a persisted hold (checkpoint, login, policy, frozen)."""
    try:
        from src.analysis_agent import account_spend
        from src.fb_api import account_blocks

        key = account_spend._profile_key(account)  # noqa: SLF001
        if account_blocks.is_held(key):
            return True
    except Exception:  # noqa: BLE001 — an unreadable hold file never stops the queue
        return False
    try:
        # ACL-3173: the account is with a buyer on their own PC; the tick skips it quietly.
        from src.web import buyer_holds

        return buyer_holds.get(key) is not None
    except Exception:  # noqa: BLE001
        return False


def _held_blocks(account: str, trigger: str, force: bool = False) -> bool:
    """ACL-2548: a held profile is not touched by any read except a person's Retry (D8).

    Scheduled, background, page-open and after-action reads all stop here, forced or not.
    The skip writes no attempt row, so `campaign_inventory.latest_stops()` and a persisted
    global halt stay exactly as they were.
    """
    kind = trigger.split(":")[0]
    if kind == "retry":
        return False
    if kind == "open" and force:
        return False        # ACL-2653: a person's Open profile reads the status right away, through any hold
    return _profile_held(account)


def _global_stop(snap: Snapshot) -> tuple[str, float | None] | None:
    """Остановка всей машины: `(причина по-английски, сколько секунд ждать | None)`.

    ACL-2668 (решение 1): только Multilogin, выключенный API и общее состояние машины.
    Остановка Meta (`snap.stop`: чекпоинт, лимит, политика, потолок вызовов, разлогин,
    зависшая вкладка) — проблема одного аккаунта и машину не останавливает.
    """
    code = (snap.error_code or "").strip()
    if code == "account_blocked":
        return None   # ACL-2548: a refusal of a held profile is an account-level code; nothing was read
    if code in _GLOBAL_CODES:
        return _GLOBAL_CODES[code]
    text = (snap.error or "").lower()
    if "10061" in text or "launcher.mlx.yt" in text or "multilogin is not running" in text:
        return ("Multilogin is not reachable on this computer. Start the Multilogin app, then press Retry.", None)
    return None


def is_person_stop(snap: Snapshot) -> bool:
    """ACL-2653: the read ended on a Facebook checkpoint/lock of ONE profile (a person's problem, not the machine's)."""
    if (snap.error_code or "").strip() == "account_blocked":
        return False
    if _global_stop(snap):
        return False
    kind = (snap.stop or "").strip()
    if kind:
        return kind == "checkpoint"
    return "checkpoint" in (snap.error or "").lower()


def classify(snap: Snapshot) -> Literal["ok", "account", "global", "person"]:
    # ACL-2653: a checkpoint holds only its own profile; reads of the other accounts go on.
    if is_person_stop(snap):
        return "person"
    if _global_stop(snap):
        return "global"
    # Любой иной обрыв (включая PageFailed и обычную ошибку транспорта) оставляет
    # прочитанное доступным, но строка показывает причину и Retry. Обычное
    # ограничение числа страниц без упавших шагов остаётся пригодным partial.
    return "ok" if campaign_inventory.read_succeeded(snap) else "account"


def _halt_kind(snap: Snapshot) -> str:
    """Вид общей паузы: остался один — поломка машины (ACL-2668)."""
    return MACHINE_HALT_KIND


def is_machine_halt(halt: dict | None) -> bool:
    """Пауза машины, а не старая сохранённая пауза одного аккаунта (чекпоинт, лимит, потолок вызовов).

    ACL-2668: такие паузы, записанные прежними сборками в `state.json` или в хранилище очереди,
    больше ничего не останавливают."""
    return bool(halt) and halt.get("kind", MACHINE_HALT_KIND) == MACHINE_HALT_KIND


class RefreshQueue:
    def __init__(self, reader: Callable[[str, str], Snapshot] | None = None,
                 clock: Callable[[], float] = time.time, *, store: RefreshStore | None = None,
                 accounts: Callable[[], list[str]] | None = None,
                 machine: MachineStore | None = None):
        self._reader = reader or (lambda account, trigger: run_read(account, trigger=trigger,
                                                                   machine=self._machine, now=self._clock))
        self._injected_reader = reader is not None
        self._clock = clock
        self._store = store
        self._accounts = accounts
        # An injected reader is a standalone/test executor; production queue()
        # always uses run_read and the real machine coordinator.
        self._machine = machine if machine is not None else (MachineStore() if reader is None and store else None)
        self._owner = hashlib.sha256(str(store.root.resolve()).encode()).hexdigest() if store else ""
        self._lock = threading.Lock()
        self._wake = threading.Condition(self._lock)
        #: Один диспетчер на процесс; сами чтения идут параллельно в его потоках (ACL-2668).
        self._drain_lock = threading.Lock()
        self._heap: list[tuple[int, int, str]] = []
        #: account → (приоритет, номер, триггер, force); устаревшие записи кучи отбрасываются по номеру
        self._entries: dict[str, tuple[int, int, str, bool]] = {}
        #: Аккаунты с явным Retry/действием: на паузе без таймера читаются в обход неё (только они).
        self._bypass: set[str] = set()
        self._seq = 0
        #: Аккаунты, которые сейчас читаются этим процессом (ACL-2668: их может быть несколько).
        self._reading: list[str] = []
        #: Заявка каждого идущего чтения: после рестарта посреди чтения оно ставится заново (ACL-2668 №11).
        self._reading_triggers: dict[str, str] = {}
        self._halt: dict | None = None
        self._sweep: dict | None = None
        self._rows: dict[str, dict] = {}
        self._keys: dict[str, str] = {}
        self._thread: threading.Thread | None = None
        self._stop = False
        #: Заявки, отброшенные при выборе как уже свежие: телеметрию пишем вне замка.
        self._pending_skips: list[tuple[str, str]] = []

    def _bindings(self, accounts) -> dict[str, str]:
        keys = {}
        for account in accounts:
            try:
                keys[account] = binding(account)
            except (ValueError, CoordinationError):
                # A bad/removed map row must not prevent the other rows' reads.
                continue
        return keys

    def _invalid_row(self, account: str) -> None:
        self._entries.pop(account, None)
        self._rows[account] = {**self._rows.get(account, {}), "state": "failed",
                              "error": "This account needs a valid ad-account ID and physical profile in the account map."}
        self._sweep_complete(account)

    def _migrate_legacy(self) -> None:
        old = self._store.read()
        if old.get("machine_migrated"):
            return
        local = datetime.fromtimestamp(self._clock()).astimezone()
        window = current_window(local)
        keys = self._bindings(self._accounts() if self._accounts else [])
        self._machine.migrate(self._owner, f"{local:%Y-%m-%d}/{window}" if window else None,
                              list(keys.values()),
                              seen=bool(window and window in old["windows_done"].get(f"{local:%Y-%m-%d}", [])),
                              halt=old.get("halt") if is_machine_halt(old.get("halt")) else None,
                              bindings=keys, now=self._clock())
        with self._store.transaction() as state:
            state["machine_migrated"] = True

    def _pull_results(self, accounts=None) -> None:
        if self._machine is None:
            return
        # ACL-2668: идущие чтения других аккаунтов не мешают: прерванным считается
        # только чтение, чья аренда аккаунта свободна (`MachineStore.recover_running`).
        self._migrate_legacy()
        self._machine.recover_running(now=self._clock())
        members = list(accounts if accounts is not None else (self._accounts() if self._accounts else self._entries))
        keys = self._bindings(members)
        results = self._machine.results(list(keys.values()))
        for account, key in keys.items():
            self._import_result(account, shared=results.get(key), known=True)

    def _import_result(self, account: str, *, shared=None, known: bool = False) -> None:
        if self._machine is None or not self._known_account(account):
            return
        key = binding(account)
        if not known:
            shared = self._machine.result(key)
        if not shared or shared.get("binding") != key:
            return  # a prefetched old binding is never relabelled as the new map
        payload = shared["payload"]
        if shared.get("snapshot") and shared.get("snapshot_revision") != shared["revision"]:
            accepted = Snapshot(account=account, **{k: v for k, v in shared["snapshot"].items() if k != "ok"})
            accepted._machine_binding = key
            campaign_inventory.adopt_machine_result(accepted, shared["snapshot_revision"])
        snap = Snapshot(account=account, **{k: v for k, v in payload.items() if k != "ok"})
        snap._machine_binding = key
        if binding(account) != key:
            return
        if campaign_inventory.adopt_machine_result(snap, shared["revision"]):
            with self._state_guard():
                previous = self._rows.get(account, {}).get("list_at", "")
                self._rows[account] = {"list_at": snap.finished_at if payload["ok"] else previous,
                                       "state": snap.state if payload["ok"] else "failed", "error": snap.error}

    def _publish_result(self, snap: Snapshot, *, force: bool = False, recovery: int | None = None,
                        token: int | None = None, own_recovery: int | None = None) -> None:
        if self._machine is not None and not getattr(snap, "_machine_committed", False):
            key = binding(snap.account)
            revision = self._machine.publish(key, snap, now=self._clock(), force=force, recovery=recovery, own_recovery=own_recovery, token=token)
            snap._machine_revision = revision
            snap._machine_binding = key
            snap._machine_committed = True
            try:
                campaign_inventory.put_result(snap)
            except Exception:
                log.exception("The committed account result awaits its local cache projection")

    @contextmanager
    def _state_guard(self):
        """Сначала поток, затем короткий OS-замок; не держать его во время чтения."""
        with self._lock:
            if self._store is None:
                yield
                return
            with self._store.transaction() as state:
                self._seq = int(state.get("seq", 0))
                self._entries = {a: tuple(v) for a, v in state["entries"].items()}
                self._heap = [(v[0], v[1], a) for a, v in self._entries.items()]
                heapq.heapify(self._heap)
                reading = state.get("reading")
                if not isinstance(reading, list):
                    # Состояние прежней версии: одно поле `running`.
                    reading = [state["running"]] if state.get("running") else []
                self._reading = list(reading)
                triggers = state.get("reading_triggers")
                if not isinstance(triggers, dict):
                    triggers = {state["running"]: str(state.get("running_trigger") or "")} if state.get("running") else {}
                self._reading_triggers = {a: str(t or "") for a, t in triggers.items()}
                self._rows = state["rows"]
                self._keys = state.get("machine_bindings", {})
                self._halt = state.get("halt")
                self._sweep = state.get("sweep")
                self._bypass = set(state.get("bypass", []))
                yield state
                # `running` (первый из читаемых) оставлен для прежних версий на том же каталоге настроек.
                state.update(seq=self._seq, entries=self._entries, reading=self._reading,
                             reading_triggers={a: t for a, t in self._reading_triggers.items() if a in self._reading},
                             running=self._reading[0] if self._reading else None,
                             rows=self._rows, halt=self._halt, sweep=self._sweep,
                             bypass=sorted(self._bypass), machine_bindings=self._keys)

    def _known_account(self, account: str) -> bool:
        return self._accounts is None or account.casefold() in {a.casefold() for a in self._accounts()}

    def _sweep_complete(self, account: str, trigger: str = "") -> None:
        if self._machine and account in self._keys:
            self._machine.withdraw(self._keys[account], self._owner)
        if not self._sweep:
            return
        pending = self._sweep.get("_pending")
        if isinstance(pending, list):
            if account in pending:
                pending.remove(account)
            self._sweep["done"] = self._sweep["total"] - len(pending)
        elif trigger.split(":")[0] == "schedule":
            self._sweep["done"] = min(self._sweep["total"], self._sweep["done"] + 1)

    def page_open(self, *, now: datetime | None = None, port: int, view_only: bool = False) -> dict:
        """Первое обычное открытие страницы в окне; смена дат профили не открывает."""
        if view_only:
            return {"sweep": "view_only", "window": None, "queued": 0}
        if not auto_refresh_enabled(port):
            return {"sweep": "disabled", "window": None, "queued": 0}
        now = now or datetime.now().astimezone()
        window = current_window(now)
        if window is None:
            return {"sweep": "no_window", "window": None, "queued": 0}
        if _publishing_busy():
            # ACL-2260: reads open profiles; not while a publish runs. ACL-2668: a window
            # kept open after a publish or Check plan does not defer the sweep.
            # The window is not marked done, so the next page open retries.
            return {"sweep": "deferred_publish", "window": window, "queued": 0}
        if self._store is None or self._accounts is None:
            raise RuntimeError("Scheduled account reads require persisted dashboard settings.")
        day = now.strftime("%Y-%m-%d")
        accounts = list({a.casefold(): a for a in self._accounts()}.values())
        machine_started = True
        if self._machine is not None:
            keys = self._bindings(accounts)
            self._migrate_legacy()
            machine_started = self._machine.admit(f"{day}/{window}", list(keys.values()), self._owner)
            self._pull_results(accounts)
        skipped = []
        queued = 0
        with self._state_guard() as state:
            seen = state["windows_done"].setdefault(day, [])
            tag = f"{day}/{window}"
            bindings = self._bindings(accounts) if self._machine else {}
            previous = state.setdefault("machine_members", {}).get(tag, {}) if self._machine else {}
            added = {a for a, key in bindings.items() if previous.get(a) != key}
            if window in seen and (not self._machine or not added):
                return {"sweep": "already_done", "window": window, "queued": 0}
            if window not in seen:
                seen.append(window)
            if self._machine:
                state["machine_members"][tag] = bindings
            self._maybe_lift()
            # Старые, ещё не начатые окна не догоняем. Действие/Retry/attention
            # остаются; идущее чтение не прерывается.
            self._entries = {a: v for a, v in self._entries.items() if v[2].split(":")[0] != "schedule"}
            self._sweep = {"window": f"{day}/{window}", "done": 0, "total": len(accounts),
                           "_pending": list(accounts)}
            label = f"schedule:{day}/{window}"
            for account in accounts:
                if self._machine and account not in bindings:
                    self._invalid_row(account)
                    continue
                if account in self._reading:
                    continue
                if self._machine and self._machine.satisfied(bindings[account], tag):
                    self._sweep_complete(account)
                    continue
                if is_fresh(account, now=self._clock()):
                    snap = campaign_inventory.get_snapshot(account)
                    self._rows[account] = {"list_at": snap.finished_at, "state": snap.state, "error": ""}
                    self._sweep_complete(account)
                    skipped.append((account, label))
                elif _profile_held(account):
                    # ACL-2091: удержанный профиль ждёт человека. Обычная неудача окно не пропускает
                    # (ACL-2668 #26): следующее окно 08/13/18 читает аккаунт снова.
                    self._sweep_complete(account)
                else:
                    self._push(account, "schedule", label, False)
                    queued += 1
            self._wake.notify_all()
        for account, label in skipped:
            self._telemetry_skipped(account, label)
        return {"sweep": "started" if machine_started else "joined", "window": window, "queued": queued}

    # ───────── заявки ─────────

    def _prune_machine_stops(self) -> None:
        """ACL-2653: drop machine stops that cannot lift on their own: an unmapped key (the account was removed)
        and the old per-account stops (checkpoint, rate limit, policy, call budget; ACL-2668). A dropped checkpoint of a known account becomes that
        profile's hold, so the profile itself stays untouched until a person presses Retry.
        Runs under the machine read lease; if a read owns it, the next call tries again."""
        if self._machine is None:
            return
        accounts = list(self._accounts()) if self._accounts is not None else []
        keys = self._bindings(accounts) if accounts else {}
        try:
            hold = self._machine.lease("account-structure-read.lock").holding(timeout=0)
            hold.__enter__()
        except TimeoutError:
            return
        try:
            dropped = self._machine.prune_stops()
        finally:
            hold.__exit__(None, None, None)
        by_key = {key: account for account, key in keys.items()}
        for stop in dropped:
            log.info("Dropped a per-account machine stop %s (%s)", stop["kind"],
                     "known account" if stop["key"] in by_key else "other config")
            account = by_key.get(stop["key"])
            if account and stop["kind"] == "checkpoint":
                self._hold_person_lock(account, "a background read")

    def _hold_person_lock(self, account: str, action: str = "") -> None:
        """ACL-2653: record the profile's Facebook lock as a hold (kept `at` if it exists). Never raises."""
        try:
            from src.analysis_agent import account_spend
            from src.fb_api import account_blocks

            account_blocks.note_person_lock(account_spend._profile_key(account), account, action)  # noqa: SLF001
        except Exception:  # noqa: BLE001 - an unreadable map/hold file never stops the queue
            log.debug("The Facebook lock hold was not written", exc_info=True)

    def _expire_stuck(self) -> None:
        """ACL-2653: each read that is RUNNING and stays so past STUCK_UPDATING_S ends as failed, so the row shows Retry.

        Only the running row: queue and machine entries are never withdrawn. A running row without a start stamp
        (saved by an older build) is stamped now. Under the state lock. The real read, if it is still alive,
        overwrites this with its true result when it ends."""
        now = self._clock()
        for account in list(self._reading):
            row = self._rows.get(account)
            if not row or row.get("state") != "updating":
                continue        # queued or paused rows are never expired: they are waiting, not reading
            since = row.get("since")
            if not isinstance(since, (int, float)):
                row["since"] = now
                continue
            if now - since <= STUCK_UPDATING_S:
                continue
            self._rows[account] = {"list_at": row.get("list_at", ""), "state": "failed", "error": STUCK_TEXT}
            self._reading.remove(account)

    def _maybe_lift(self) -> None:
        self._expire_stuck()
        if self._halt and self._halt.get("kind") == "checkpoint":
            self._halt = None       # ACL-2653: an old saved checkpoint halt no longer stops anything
        if self._machine is not None:
            shared = self._machine.halt(now=self._clock())
            if shared or getattr(self._machine, "stale_stops", False):
                try:
                    self._prune_machine_stops()
                    shared = self._machine.halt(now=self._clock())
                except Exception:  # noqa: BLE001 - a cleanup problem keeps the stop, never raises into the queue
                    log.debug("Machine stops were not pruned", exc_info=True)
            if shared:
                account = next((a for a, key in self._bindings(self._accounts() if self._accounts else []).items()
                                if key == shared["key"]), "")
                self._halt = {**shared, "account": account, "machine_generation": shared["generation"]}
                return
            if self._halt and "machine_generation" in self._halt:
                self._halt = None
        halt = self._halt
        if halt and (halt.get("persisted") or not is_machine_halt(halt)):
            # ACL-2668: сохранённая прежней сборкой пауза одного аккаунта больше не держит очередь.
            self._halt = halt = None
            self._bypass.clear()
        if halt and halt["until"] is not None and self._clock() >= halt["until"]:
            self._halt = None
            self._bypass.clear()

    def forget(self, accounts: list[str]) -> None:
        """ACL-2653: a removed account leaves the queue, its row and its sweep slot."""
        with self._state_guard():
            for account in accounts:
                self._entries.pop(account, None)
                self._bypass.discard(account)
                self._rows.pop(account, None)
                if account in self._reading:
                    self._reading.remove(account)
                self._sweep_complete(account)
                self._keys.pop(account, None)
            self._maybe_lift()

    def request(self, account: str, trigger: str, *, force: bool = False, window: str = "") -> dict:
        """Поставить аккаунт в очередь.

        Явный `retry`/`action` (force) пересчитывает свежесть. Пауза всей очереди бывает только
        у поломки машины (Multilogin, выключенный API) и таймера не имеет (ACL-2668): явная заявка
        читает только свой аккаунт мимо неё, и пауза уходит, лишь если чтение удалось.
        Остальные заявки на паузе встают в очередь.
        Упавшее чтение без удержания профиля не ждёт часа (ACL-2668 #26): раскрытие аккаунта
        (`attention`) читает его сразу, обход по расписанию — в следующем окне. Удержанный
        профиль (ACL-2091) автоматические заявки не трогают. `window` помечает обход по
        расписанию в телеметрии.
        """
        if trigger not in PRIORITY:
            raise ValueError(f"unknown trigger {trigger!r}")
        label = f"schedule:{window}" if trigger == "schedule" and window else trigger
        skipped = False
        halted = False
        with self._state_guard():
            self._maybe_lift()
            if not self._known_account(account):
                return {"queued": False, "reason": "removed"}
            if self._machine and account not in self._bindings([account]):
                self._invalid_row(account)
                return {"queued": False, "reason": "invalid_account_map"}
            if account in self._reading:
                return {"queued": False, "reason": "running"}
            if _held_blocks(account, trigger, force):
                return {"queued": False, "reason": "profile_held"}
            if not force and is_fresh(account, now=self._clock()):
                snap = campaign_inventory.get_snapshot(account)
                self._rows[account] = {"list_at": snap.finished_at if snap else "",
                                       "state": snap.state if snap else "", "error": ""}
                self._sweep_complete(account, label)
                skipped = True
            else:
                # A request joins a currently running read; inline action refreshes
                # use their already-open session and settle separately.
                self._push(account, trigger, label, force)
                halted = self._halt is not None
                if halted and force and trigger in ("retry", "action", "open") and self._halt["until"] is None:
                    self._bypass.add(account)
                    halted = False
                self._wake.notify()
        if skipped:
            self._telemetry_skipped(account, label)
            return {"queued": False, "reason": "fresh"}
        return {"queued": True, "reason": "halted" if halted else "queued"}

    def _push(self, account: str, trigger: str, label: str, force: bool) -> None:
        prio = PRIORITY[trigger]
        if self._machine is not None:
            key = binding(account)
            self._keys[account] = key
            self._machine.request(key, self._owner, prio, label, force)
        current = self._entries.get(account)
        if current is not None and current[0] <= prio:
            # Уже стоит с тем же или более высоким приоритетом; force не теряем.
            if force and not current[3]:
                self._entries[account] = (*current[:3], True)
            return
        self._seq += 1
        self._entries[account] = (prio, self._seq, label, force or bool(current and current[3]))
        heapq.heappush(self._heap, (prio, self._seq, account))

    def _telemetry_skipped(self, account: str, trigger: str) -> None:
        try:
            from src.analysis_agent import account_spend_api

            account_spend_api._telemetry_skip(account, trigger)  # noqa: SLF001
        except Exception:  # noqa: BLE001 — телеметрия не должна ломать очередь
            log.debug("skipped_fresh telemetry was not written", exc_info=True)

    def begin_sweep(self, window: str, total: int, *, accounts: list[str] | None = None) -> None:
        """Обход окна: показывает `Refreshing accounts done/total` (ставит Task 3)."""
        with self._state_guard():
            self._sweep = {"window": window, "done": 0, "total": total}
            if accounts is not None:
                self._sweep["_pending"] = list(accounts)

    def record_result(self, snap: Snapshot, *, trigger: str) -> None:
        """Настоящее чтение в уже открытой сессии команды; повторной заявки нет."""
        if not self._known_account(snap.account):
            return
        self._publish_result(snap, force=trigger in {"action", "retry"},
                             recovery=(self._halt or {}).get("machine_generation"))
        with self._state_guard():
            if not self._known_account(snap.account):
                return
            self._maybe_lift()
            bypassed = bool(trigger in {"action", "retry"} and self._halt
                            and self._halt["until"] is None)
            self._entries.pop(snap.account, None)  # this same-session result satisfies queued attention/schedule
            self._settle(snap.account, trigger, snap, bypassed)

    def state(self) -> dict:
        self._pull_results()
        with self._state_guard():
            self._maybe_lift()
            queued = [{"account": a, "trigger": e[2]}
                      for a, e in sorted(self._entries.items(), key=lambda kv: kv[1][:2])]
            # `running` - первый из читаемых (прежний вид ответа), `reading` - все (ACL-2668).
            return {"running": self._reading[0] if self._reading else None,
                    "reading": list(self._reading), "queued": queued,
                    "halt": dict(self._halt) if self._halt else None,
                    "sweep": {k: v for k, v in self._sweep.items() if not k.startswith("_")} if self._sweep else None,
                    "rows": {a: dict(r) for a, r in self._rows.items()}}

    # ───────── работа ─────────

    def _pop(self) -> tuple[str, str, bool] | None:
        """Следующая заявка `(аккаунт, триггер, мимо паузы)` или None. Вызывать под замком."""
        if self._stop:
            return None
        self._maybe_lift()
        if self._halt is not None:
            # Пауза: только аккаунты с явным Retry/действием, самый приоритетный первым.
            for a in [a for a, e in self._entries.items() if a in self._bypass and _held_blocks(a, e[2], e[3])]:
                self._sweep_complete(a, self._entries.pop(a)[2])   # ACL-2548: held while queued; nothing is read
                self._bypass.discard(a)
            ready = [(e[:2], a) for a, e in self._entries.items() if a in self._bypass]
            if not ready:
                return None
            _, account = min(ready)
            entry = self._entries.pop(account)
            self._bypass.discard(account)
            return account, entry[2], True
        self._bypass.clear()
        while self._heap:
            _prio, seq, account = heapq.heappop(self._heap)
            entry = self._entries.get(account)
            if entry is None or entry[1] != seq:
                continue  # заменена более приоритетной
            del self._entries[account]
            # A process may restart before the next page opening. Never replay
            # an unfinished, earlier schedule window on startup.
            if entry[2].startswith("schedule:") and "/" in entry[2]:
                local = datetime.fromtimestamp(self._clock()).astimezone()
                window = current_window(local)
                expected = f"schedule:{local:%Y-%m-%d}/{window}"
                if window is None or entry[2] != expected:
                    self._sweep_complete(account, entry[2])
                    continue
            if not self._known_account(account):
                self._sweep_complete(account, entry[2])
                continue
            if _held_blocks(account, entry[2], entry[3]):
                self._sweep_complete(account, entry[2])   # ACL-2548: a hold appeared while it waited, even a forced one
                continue
            # Свежесть проверяется и при выборе: пока заявка стояла, аккаунт могли прочитать
            # другой триггер или второй процесс дешборда. Явные заявки (force) читаются всегда.
            if not entry[3]:
                if is_fresh(account, now=self._clock()):
                    self._pending_skips.append((account, entry[2]))
                    self._sweep_complete(account, entry[2])
                    continue
            return account, entry[2], False
        return None

    def _read(self, account: str, trigger: str) -> Snapshot:
        # In Web a queued read uses the person's current scope: a removed or reassigned account is not read.
        from src.web import operational_auth
        try:
            if not self._known_account(account):
                return Snapshot(account=account, state="failed", error="This account was removed from the dashboard.")
            if self._machine is not None and self._injected_reader:
                key = binding(account)
                self._machine.recover_running(now=self._clock())
                own_recovery = self._machine.stop_generation(key)
                with self._machine.run(key, self._owner, trigger) as token:
                    try:
                        snap = operational_auth.run_current(account, self._reader, account, trigger)
                    except Exception as exc:
                        stamp = datetime.fromtimestamp(self._clock(), timezone.utc)
                        snap = Snapshot(account=account, state="failed", error=f"{type(exc).__name__}: {exc}",
                                        finished_at=stamp.astimezone().strftime("%Y-%m-%d %H:%M:%S"),
                                        finished_at_utc=stamp.isoformat())
                    self._publish_result(snap, force=trigger.split(":")[0] in {"action", "retry"},
                                         recovery=(self._halt or {}).get("machine_generation"), own_recovery=own_recovery, token=token)
                    return snap
            snap = operational_auth.run_current(account, self._reader, account, trigger)
            self._publish_result(snap, force=trigger.split(":")[0] in {"action", "retry"},
                                 recovery=(self._halt or {}).get("machine_generation"))
            return snap
        except Exception as exc:  # noqa: BLE001
            return Snapshot(account=account, state="failed", error=f"{type(exc).__name__}: {exc}")

    def _drain_once(self) -> int:
        if self._machine is not None:
            hold = self._machine.lease(f"worker-{self._owner}.lock").holding(timeout=0)
            try:
                hold.__enter__()
            except TimeoutError:
                return 0
            try:
                return self._drain_machine()
            finally:
                hold.__exit__(None, None, None)
        return self._drain_owned()

    @contextmanager
    def _execution_available(self, account: str):
        """Never occupy the machine dispatcher while waiting for a live target."""
        from src.analysis_agent import account_spend
        from src.analysis_agent.account_refresh_state import target_lease
        from src.fb_ads_rpa.operations import browser_operation
        stack = ExitStack()
        try:
            stack.enter_context(browser_operation.reading())
            physical = account_spend._lock_for(account)
            from src.web.buyer_holds import ProfileHeld
            try:
                got = physical.acquire(blocking=False)
            except ProfileHeld:
                got = False                  # ACL-3173: with a buyer; the skip is in the hold audit
            if not got:
                yield False
                return
            stack.callback(physical.release)
            try:
                stack.enter_context(target_lease(account_spend._profile_key(account)).holding(timeout=0))
            except TimeoutError:
                stack.close()
                yield False
                return
            yield True
        finally:
            stack.close()

    def _requeue(self, account: str, trigger: str, force: bool, bypassed: bool) -> None:
        with self._state_guard():
            self._push(account, trigger.split(":")[0], trigger, force)
            if bypassed:
                self._bypass.add(account)

    def _execute_selected(self, account: str, trigger: str, bypassed: bool) -> Snapshot | None:
        with self._state_guard():
            if account not in self._reading:
                self._reading.append(account)
            self._reading_triggers[account] = trigger
            self._rows[account] = {**self._rows.get(account, {}), "state": "updating", "error": "", "since": self._clock()}
        snap = None
        try:
            snap = self._read(account, trigger)
        finally:
            with self._state_guard():
                if account in self._reading:
                    self._reading.remove(account)
                if snap is not None:
                    self._settle(account, trigger, snap, bypassed)
                else:
                    previous = self._rows.get(account, {}).get("list_at", "")
                    self._rows[account] = {"list_at": previous, "state": "failed",
                                           "error": "The read was interrupted. Press Retry."}
                    self._sweep_complete(account, trigger)
        return snap

    def _resume_interrupted(self) -> None:
        """Чтение, оборванное концом прежнего процесса, встаёт в очередь заново. Под замком.

        ACL-2668 №11: обновление ACM больше не ждёт чтений — рестарт их
        обрывает, и аккаунт просто читается снова, без Retry. Заявка та же,
        что была, но принудительная: координатор машины уже записал оборванное
        чтение неудачей, и без force автоматическая заявка её бы не повторила.
        Удержанный профиль это не трогает (`_held_blocks` смотрит на вид заявки),
        а заявка обхода окна переходит в `attention`: окно оборванное чтение уже
        засчитало.
        """
        interrupted, triggers = list(self._reading), self._reading_triggers
        self._reading, self._reading_triggers = [], {}
        for account in interrupted:
            self._resume_one(account, triggers.get(account) or "attention")

    def _resume_one(self, account: str, trigger: str) -> None:
        kind = trigger.split(":")[0]
        if kind not in PRIORITY or kind == "schedule":
            kind = trigger = "attention"
        row = self._rows.get(account, {})
        if self._known_account(account):
            try:
                self._push(account, kind, trigger, True)
            except (ValueError, CoordinationError):
                pass
            else:
                snap = campaign_inventory.get_snapshot(account)
                self._rows[account] = {"list_at": row.get("list_at", ""),
                                       "state": snap.state if snap else "", "error": ""}
                return
        self._rows[account] = {"list_at": row.get("list_at", ""), "state": "failed",
                               "error": "The read was interrupted. Press Retry."}
        self._sweep_complete(account)

    @staticmethod
    def _read_limit() -> int:
        """ACL-2668: сколько аккаунтов читать сразу - потолок «Profiles at once» (ACL_MAX_PROFILES).

        Читается на каждое решение: смена в Settings действует на следующее чтение.
        Память проверяет общая очередь профилей, когда чтению нужно открыть профиль.
        """
        from src.web.profile_slots import load_settings

        return max(1, int(load_settings().ceiling))

    def _dispatch_one(self, account: str, trigger: str, force: bool, bypassed: bool) -> str:
        """Одна заявка в своём потоке. Итог: done | skipped | paused | blocked | yield."""
        key = binding(account)
        with self._execution_available(account) as available:
            self._machine.availability(key, self._owner, available)
            if not available:
                self._requeue(account, trigger, force, bypassed)
                self._machine.availability(key, self._owner, False)
                return "blocked"
            # Короткий машинный замок только на выбор: само чтение идёт без него,
            # параллельно с чтениями других аккаунтов (ACL-2668).
            dispatch = self._machine.lease("dispatch.lock").holding(timeout=5)
            try:
                dispatch.__enter__()
            except TimeoutError:
                self._requeue(account, trigger, force, bypassed)
                return "yield"
            try:
                if not self._machine.may_dispatch(key):
                    self._requeue(account, trigger, force, bypassed)
                    return "yield"
                self._import_result(account)
                skip = (_held_blocks(account, trigger, force)      # ACL-2548: nothing is read, no attempt row
                        or (force and not self._machine.pending(key, self._owner))
                        or (not force and is_fresh(account, now=self._clock())))
            finally:
                dispatch.__exit__(None, None, None)
            if skip:
                with self._state_guard():
                    self._sweep_complete(account, trigger)
                return "skipped"
            snap = self._execute_selected(account, trigger, bypassed)
            if campaign_inventory.is_status_only_ok(snap):
                # ACL-2419: статус-чтение результата описи не публикует - заявку снимаем.
                self._machine.withdraw(key, self._owner)
                with self._state_guard():
                    self._sweep_complete(account, trigger)
                return "done"
            if snap is not None and not getattr(snap, "_machine_paused", None):
                self._machine.finish(key, getattr(snap, "_machine_revision", None))
                return "done"
            return "paused"

    def _refuse(self, account: str, trigger: str, reason: str) -> None:
        """Web: the person lost the account while it waited. The row says so, the request does not come back."""
        with self._state_guard():
            if account in self._reading:
                self._reading.remove(account)
            self._rows[account] = {"list_at": self._rows.get(account, {}).get("list_at", ""), "state": "failed",
                                   "error": reason}
            self._sweep_complete(account, trigger)
        try:
            self._machine.withdraw(binding(account), self._owner)
        except (ValueError, CoordinationError, OSError):
            log.warning("Could not withdraw the refused read of %s", account, exc_info=True)

    def _drain_machine(self) -> int:
        from src.web import operational_auth
        if not self._drain_lock.acquire(blocking=False):
            return 0
        local = self._store.dispatch_lock.holding(timeout=0)
        entered = False
        active: dict[str, threading.Thread] = {}
        finished: list[tuple[str, str]] = []
        changed = threading.Condition()

        def work(account: str, trigger: str, force: bool, bypassed: bool) -> None:
            outcome = "yield"
            try:
                # The profile lease is taken inside: in Web it needs the person's current grant already.
                outcome = operational_auth.run_current(account, self._dispatch_one, account, trigger, force, bypassed)
            except operational_auth.Denied as exc:
                outcome = "skipped"
                self._refuse(account, trigger, str(exc))
            except Exception:  # noqa: BLE001 - сбой одного чтения не роняет диспетчер
                log.exception("Account refresh read of %s failed", account)
            finally:
                with changed:
                    finished.append((account, outcome))
                    changed.notify_all()

        try:
            try:
                local.__enter__()
                entered = True
            except TimeoutError:
                return 0
            done, blocked, yielded = 0, set(), False
            with self._state_guard():
                self._resume_interrupted()
            while True:
                with changed:
                    for account, outcome in finished:
                        active.pop(account, None)
                        done += outcome == "done"
                        if outcome == "blocked":
                            blocked.add(account)
                        yielded = yielded or outcome == "yield"
                    finished.clear()
                if not yielded and len(active) < self._read_limit():
                    self._pull_results()
                    with self._state_guard():
                        held_back = blocked | set(active)
                        deferred = {a: self._entries.pop(a) for a in held_back if a in self._entries}
                        self._heap = [(e[0], e[1], a) for a, e in self._entries.items()]
                        heapq.heapify(self._heap)
                        forces = {a: e[3] for a, e in self._entries.items()}
                        item = self._pop()
                        self._entries.update(deferred)
                        skips, self._pending_skips = self._pending_skips, []
                    for acc, label in skips:
                        self._telemetry_skipped(acc, label)
                    if item is not None:
                        account, trigger, bypassed = item
                        try:
                            binding(account)
                        except (ValueError, CoordinationError):
                            with self._state_guard():
                                self._invalid_row(account)
                            continue
                        thread = threading.Thread(target=work, args=(account, trigger, forces[account], bypassed),
                                                  name=f"account-refresh-read-{len(active) + 1}", daemon=True)
                        active[account] = thread
                        thread.start()
                        continue
                with changed:
                    if not active and not finished:
                        return done
                    if not finished:
                        changed.wait(timeout=1.0)
        finally:
            # Диспетчер не уходит, пока его чтения не закончились: аренда процесса
            # держится всё время чтений, по ней другие видят, что они живы.
            for thread in list(active.values()):
                thread.join()
            if entered:
                local.__exit__(None, None, None)
            self._drain_lock.release()

    def _drain_owned(self) -> int:
        """Прочитать всё, что стоит и не на паузе. Возвращает число чтений."""
        if not self._drain_lock.acquire(blocking=False):
            return 0  # читает другой вызов: два чтения сразу не бывает
        dispatch = None
        try:
            if self._store is not None:
                lock = self._store.dispatch_lock
                dispatch = lock.holding(timeout=0)
                try:
                    dispatch.__enter__()
                except TimeoutError:
                    dispatch = None
                    return 0
                with self._state_guard():
                    # OS-аренда свободна: сохранённое «читается» осталось от прерванного процесса.
                    self._resume_interrupted()
            done = 0
            while True:
                with self._state_guard():
                    item = self._pop()
                    skips, self._pending_skips = self._pending_skips, []
                    if item is not None:
                        account, trigger, bypassed = item
                        self._reading.append(account)
                        self._reading_triggers[account] = trigger
                        self._rows[account] = {**self._rows.get(account, {}), "state": "updating", "error": "", "since": self._clock()}
                for acc, label in skips:
                    self._telemetry_skipped(acc, label)
                if item is None:
                    return done
                snap = None
                try:
                    snap = self._read(account, trigger)
                finally:
                    with self._state_guard():
                        if account in self._reading:
                            self._reading.remove(account)
                        if snap is not None:
                            self._settle(account, trigger, snap, bypassed)
                        else:
                            # Чтение оборвано не-Exception (выход, KeyboardInterrupt): строка не висит в «updating».
                            prev = self._rows.get(account, {}).get("list_at", "")
                            self._rows[account] = {"list_at": prev, "state": "failed",
                                                   "error": "The read was interrupted. Press Retry."}
                            self._sweep_complete(account, trigger)
                done += 1
        finally:
            if dispatch is not None:
                dispatch.__exit__(None, None, None)
            self._drain_lock.release()

    def _settle(self, account: str, trigger: str, snap: Snapshot, bypassed: bool) -> None:
        """Записать итог чтения. Под замком."""
        paused = getattr(snap, "_machine_paused", None)
        if paused:
            self._halt = {**paused, "account": account, "machine_generation": paused["generation"]}
            self._push(account, trigger.split(":")[0], trigger, bypassed)
            if trigger.split(":")[0] in ("open", "retry", "action"):
                # ACL-2653: a person's read held back by a timed stop says why, not "updating".
                until = paused.get("until")
                when = f" Until {datetime.fromtimestamp(until).strftime('%H:%M')}." if until else ""
                prev = self._rows.get(account, {}).get("list_at", "")
                self._rows[account] = {"list_at": prev, "state": "failed", "error": f"{paused['reason']}{when}"}
            return
        verdict = classify(snap)
        self._sweep_complete(account, trigger)
        if campaign_inventory.is_status_only_ok(snap):
            # ACL-2419: список не читался - время списка и пауза остаются как были.
            kept = campaign_inventory.get_snapshot(account)
            row = self._rows.get(account, {})
            self._rows[account] = {"list_at": row.get("list_at", ""), "state": kept.state if kept else "idle", "error": ""}
            return
        prev_at = self._rows.get(account, {}).get("list_at", "")
        if verdict == "ok":
            self._rows[account] = {"list_at": snap.finished_at, "state": snap.state, "error": ""}
            if bypassed and self._halt is not None:
                # Удачное чтение мимо паузы машины доказывает, что Multilogin снова работает.
                self._halt = None
                self._bypass.clear()
            return
        why = snap.error or (snap.problems[-1] if snap.problems else "") or snap.error_code or snap.stop or "failed"
        self._rows[account] = {"list_at": prev_at, "state": "failed", "error": why}
        if verdict == "person":
            # ACL-2653: only this profile waits for a person; the queue of the other accounts is not halted.
            self._hold_person_lock(account, _action_text(trigger))
            return
        # ACL-2668: verdict "account" (лимит Meta, политика, потолок вызовов, разлогин, зависшая
        # вкладка) помечает только эту строку; остальные аккаунты читаются дальше.
        if verdict == "global":
            reason, wait = _global_stop(snap)  # type: ignore[misc]
            self._halt = {"reason": reason, "until": self._clock() + wait if wait else None,
                          "kind": _halt_kind(snap), "account": account}

    def _has_work(self) -> bool:
        self._maybe_lift()
        if self._halt is None:
            return bool(self._entries)
        return any(a in self._bypass for a in self._entries)

    def _loop(self) -> None:
        if self._machine is not None:
            while not self._stop:
                try:
                    with self._machine.lease(f"worker-{self._owner}.lock").holding(timeout=0):
                        self._loop_owned()
                    return
                except TimeoutError:
                    with self._wake:
                        if not self._stop:
                            self._wake.wait(timeout=1)
        else:
            self._loop_owned()

    def _loop_owned(self) -> None:
        while True:
            try:
                self._pull_results()
                with self._state_guard():
                    if self._stop:
                        if self._thread is threading.current_thread():
                            self._thread = None
                        return
                    ready = self._has_work()
                if ready:
                    self._drain_once()
            except Exception:  # noqa: BLE001
                log.exception("Account refresh worker failed")
            # Только локальная очередь/таймер уже разрешённой паузы. Новое окно
            # и чтение Meta этот опрос не создаёт. OS-замка здесь нет.
            with self._wake:
                if not self._stop:
                    self._wake.wait(timeout=1.0)

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                # Старый поток ещё жив (дочитывает после stop с истёкшим ожиданием): второго не заводим,
                # а отменяем остановку, иначе после чтения очередь осталась бы без рабочего.
                self._stop = False
                return
            self._stop = False
            self._thread = threading.Thread(target=self._loop, name="account-refresh", daemon=True)
            self._thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        """Остановить рабочий поток: новых чтений не начнётся; идущее дочитывается."""
        with self._lock:
            self._stop = True
            self._wake.notify_all()
            thread = self._thread
        if thread is None:
            return
        thread.join(timeout=timeout)
        with self._lock:
            if not thread.is_alive() and self._thread is thread:
                self._thread = None


_QUEUE: RefreshQueue | None = None
_QUEUE_LOCK = threading.Lock()


def queue() -> RefreshQueue:
    global _QUEUE
    with _QUEUE_LOCK:
        if _QUEUE is None:
            _QUEUE = RefreshQueue(store=RefreshStore(), accounts=dashboard_accounts)
        return _QUEUE


def dashboard_accounts() -> list[str]:
    """Актуальные локальные привязки, не копия списка из HTML/прошлого окна."""
    from src.meta_campaign_agent.ad_account_map import load_ad_account_map
    from config import paths

    return list(load_ad_account_map(paths.get_ad_account_map_path()))


def removal_keys(accounts: list[str]) -> dict[str, tuple[str, str]]:
    """ACL-2653: `{account: (machine binding, physical profile key)}` for accounts about to leave the map.

    Taken BEFORE the map row is deleted: afterwards neither key can be derived. An invalid row gives no key."""
    out: dict[str, tuple[str, str]] = {}
    from src.analysis_agent import account_spend

    for account in accounts:
        try:
            bound = binding(account)
        except Exception:  # noqa: BLE001 - no valid binding: nothing machine-wide can exist for it
            bound = ""
        try:
            profile = account_spend._profile_key(account)  # noqa: SLF001
        except Exception:  # noqa: BLE001
            profile = ""
        if bound or profile:
            out[account] = (bound, profile)
    return out


def forget_accounts(removed: dict[str, tuple[str, str]], remaining: list[str] | None = None) -> None:
    """ACL-2653: Remove from ACL drops the machine stop and the hold of the account, so nothing waits for it forever.

    The stop belongs to the binding and the hold to the physical profile: each is kept while another remaining
    label (an alias) shares it. Blocking: call it off the event loop. Each step has its own try, so a lease
    timeout still clears the hold and the queue entry. Never raises (the removal itself has already succeeded)."""
    if not removed:
        return
    from src.analysis_agent import account_spend

    shared_profiles, shared_bindings = set(), set()
    for label in remaining or []:
        try:
            shared_profiles.add(account_spend._profile_key(label))  # noqa: SLF001
        except Exception:  # noqa: BLE001
            pass
        try:
            shared_bindings.add(binding(label))
        except Exception:  # noqa: BLE001
            pass
    try:
        keys = {b for b, _p in removed.values() if b and b not in shared_bindings}
        if keys:
            with MachineStore().lease("account-structure-read.lock").holding(timeout=10):
                MachineStore().drop_stops(keys)
    except Exception:  # noqa: BLE001
        log.warning("Could not drop the machine stop of a removed account", exc_info=True)
    try:
        from src.fb_api import account_blocks

        for _account, (_b, profile) in removed.items():
            if profile and profile not in shared_profiles:
                account_blocks.clear(profile, "removed")
    except Exception:  # noqa: BLE001
        log.warning("Could not clear the hold of a removed account", exc_info=True)
    try:
        if _QUEUE is not None:
            _QUEUE.forget(list(removed))
    except Exception:  # noqa: BLE001
        log.warning("Could not drop a removed account from the queue", exc_info=True)


def resolve_account(account: str) -> str | None:
    wanted = account.strip().casefold()
    return next((a for a in dashboard_accounts() if a.casefold() == wanted), None)


def stop_queue() -> None:
    if _QUEUE is not None:
        _QUEUE.stop()

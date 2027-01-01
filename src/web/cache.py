"""Source-version-keyed in-process cache for the morning report.

Single-user, single-uvicorn-worker tool. The cache holds:

  - enriched statistics DataFrame (keyed by the source key: BI revision, or the
    local archive's file version without BI) — expensive to rebuild
  - full report dict (GSheet + statistics) — Refresh reuses the DF when the
    source is unchanged

  - GET /  : if report cache matches the source key, return instantly.
  - POST /refresh : force-rebuild report (reuse the DF if the source is unchanged).
  - GET /details : uses cached enriched_df; builds if empty.

Known race (per design 7C, accepted): if /refresh swaps the cache while a
GET / render is mid-flight, the in-flight render may see partially-stale
state. Single-user, sub-second renders, low blast radius.
"""
from __future__ import annotations

import csv
import functools
import hashlib
import json
import logging
import threading
from itertools import count
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import pandas as pd

from src.analysis_agent import bi_archive, bi_stats
from src.analysis_agent.morning_service import load_morning_report


# Reports are cached PER campaign manager: the enriched DataFrame is the
# expensive part and is the same for everyone, while the report assembled on
# top of it is per-CM. Keying only by the source meant switching buyer
# would have thrown away the parsed statistics and re-read them each time.
_REVISIONS = count(1)
_CACHE: Dict[str, Any] = {
    "key": None,            # source key for full report — None means empty
    "reports": {},          # cm (and signed-in person) -> report dict
    "df": None,             # pd.DataFrame (same as source_df when warm)
    "warnings": [],         # list[str]
    "built_at": None,       # ISO datetime string
    "source_key": None,     # source key for reused DF
    "source_df": None,      # pd.DataFrame — survives report-only refresh
    # (key, {cm: report}, df, warnings) — то, что видят читатели (ACL-1399)
    "entry": None,
}


def _current_key():
    # ACL-103 / ACL-3094: при BI ключ — последняя известная ревизия BI (без
    # сети); ревизию обновляет get_cached_report из рабочего потока. Без BI —
    # версия файла локального архива (None, пока архива нет).
    if bi_stats.bi_enabled():
        source = bi_stats.source_key()
    else:
        version = bi_archive.archive_version()
        source = ("archive", version) if version is not None else None
    from src.analysis_agent import web_bi_mapping
    mapping_key = web_bi_mapping.cache_key()
    return (*source, mapping_key) if source is not None and mapping_key is not None else source


# ACL-1399: сборку ведёт один поток за раз. Пока отчёт собирался прямо в
# обработчике запроса, каждый следующий запрос, которому нужен отчёт, начинал
# СВОЮ холодную сборку — и страница, и фрагменты карты, и /api/buyers. Теперь
# второй ждёт первого и берёт готовое.
_BUILD_LOCK = threading.Lock()


def _cm_key(my_cm: Optional[str]) -> str:
    if my_cm is None:
        from src.web.buyer import get_selected_cm

        my_cm = get_selected_cm()
    return (my_cm or "").strip()


def _report_key(my_cm: Optional[str]) -> str:
    """ACL-3603: a report lists accounts, so it belongs to one manager AND one signed-in person."""
    from config import signed_in

    person = signed_in.tag()
    return _cm_key(my_cm) + (f"{_PERSON}{person}" if person else "")


_PERSON = "\x00"


def _accounts_now() -> str:
    """Digest of the account names and removed accounts a report is made from (Desktop).

    An added or removed account makes a new report. Countries and connections do not: every page draws them over the
    report from the files themselves."""
    from config import paths

    if paths.is_web_child():
        return ""
    files = (Path(paths.get_ad_account_map_path()), Path(paths.person_dir()) / "server_accounts.json",
             Path(paths.get_local_config_dir()) / "hub_pending_adds.json")
    stamp = tuple(_stamp(path) for path in files)
    known = _ACCOUNTS_SEEN.get(files)
    if known is not None and known[0] == stamp:
        return known[1]
    try:
        with open(files[0], encoding="utf-8-sig", newline="") as f:
            names = sorted({(r.get("account_name") or "").strip() for r in csv.DictReader(f)} - {""})
    except (OSError, ValueError, csv.Error):
        names = []
    from src.web import user_accounts

    digest = hashlib.sha256(json.dumps([names, sorted(user_accounts.removed_keys())]).encode("utf-8")).hexdigest()[:16]
    while len(_ACCOUNTS_SEEN) >= 8:
        _ACCOUNTS_SEEN.pop(next(iter(_ACCOUNTS_SEEN)), None)
    _ACCOUNTS_SEEN[files] = (stamp, digest)
    return digest


def _stamp(path: Path) -> tuple:
    try:
        st = path.stat()
        return st.st_mtime_ns, st.st_size
    except OSError:
        return ()


#: (map file, hidden file) -> (their stamps, digest); the files are different ones for every person.
_ACCOUNTS_SEEN: Dict[tuple, tuple] = {}


def _as_one_person(fn):
    """The key and the data of a build are about the same person, also if another one signs in meanwhile."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        from config import signed_in

        with signed_in.person_scope(signed_in.current()):
            return fn(*args, **kwargs)

    return wrapper


def _warm_hit(expected_key, cm_key: str):
    # Один снимок, прочитанный одной операцией (ревью PR #408, R6): ключ,
    # отчёты, статистика и предупреждения всегда из одной сборки — чтение по
    # полям могло взять новый df к старому отчёту или словарь, который
    # сборка другого источника успела заменить между проверкой и индексом.
    entry = _CACHE["entry"]
    if entry is None or expected_key is None or entry[0] != expected_key:
        return None
    report = entry[1].get(cm_key)
    if report is None:
        return None
    if "_accounts_key" in report and report["_accounts_key"] != _accounts_now():
        return None
    return report, entry[2], report.get("_warnings", entry[3])


def peek_cached_report(my_cm: Optional[str] = None):
    """Тёплый (report, df, warnings) или None. Никогда не собирает и не ждёт.

    Дёшево (stat файла) и без замка: вызывается из цикла событий, чтобы
    решить, отдавать страницу или экран «цифры загружаются».
    """
    from src.analysis_agent import web_bi_mapping
    with web_bi_mapping.pinned():
        try:
            expected_key = _current_key()
        except Exception:  # noqa: BLE001 — источник не читается: «не готово»
            return None
        return _warm_hit(expected_key, _report_key(my_cm))


def report_ready(my_cm: Optional[str] = None) -> bool:
    """Отчёт этого менеджера уже в памяти и источник с тех пор не менялся."""
    return peek_cached_report(my_cm) is not None


def _read_memory():
    """Память машины для `rebuild_deferred` (тесты подменяют здесь, не трогая profile_slots)."""
    # Ленивый импорт: cache грузится раньше всего веба, profile_slots лёгкий.
    from src.web import profile_slots

    return profile_slots.read_memory()


def rebuild_deferred() -> bool:
    """ACL-2668 (#24): the computer is short of memory - the same 92 % gate that
    holds a new profile back (`ACL_MEMORY_MAX_USED_PCT`, ACL-2400).

    A rebuild of the report reads tens of thousands of statistics rows and takes
    memory, so it does not start by itself while memory is short. A running
    publish or a kept profile window no longer defers it (ACL-2260 did): the
    rebuild reads BI / the local archive, not Meta. Refresh (force_rebuild) is the person's own choice
    and is never deferred. Memory that cannot be read does not block the page.
    """
    try:
        from src.web import profile_slots

        memory = _read_memory()
        if memory is None:
            return False
        keep = profile_slots.keep_free_mb(memory.total_mb, profile_slots.load_settings())
        return memory.available_mb < keep
    except Exception:  # noqa: BLE001 - an unreadable state must not block the page
        return False


def _compatible_entry(entry, cm_key: str, mapping_key: str | None):
    """Read only the captured immutable entry, even if another build publishes."""
    if entry is None:
        return None
    if mapping_key is not None and (entry[0] is None or len(entry[0]) != 3 or entry[0][-1] != mapping_key):
        return None
    report = entry[1].get(cm_key)
    return None if report is None else (report, entry[2], report.get("_warnings", entry[3]))


def has_entry(my_cm: Optional[str] = None) -> bool:
    """Some report (possibly of an older source) is in memory for this manager."""
    from src.analysis_agent import web_bi_mapping
    with web_bi_mapping.pinned():
        entry = _CACHE["entry"]
        return _compatible_entry(entry, _report_key(my_cm), web_bi_mapping.cache_key()) is not None


def loaded_statistics() -> Optional[pd.DataFrame]:
    """ACL-3534: статистика, которая уже в памяти (пусть и прежней ревизии), для любого менеджера; иначе None.

    Ничего не собирает и не ждёт: страница, которой хватает строк, не запускает сборку отчёта.
    """
    from src.analysis_agent import web_bi_mapping
    with web_bi_mapping.pinned():
        entry = _CACHE["entry"]
        mapping = web_bi_mapping.cache_key()
        if entry is None or entry[2] is None or (
                mapping is not None and (entry[0] is None or len(entry[0]) != 3 or entry[0][-1] != mapping)):
            return None
        return entry[2]


@_as_one_person
def get_cached_report(
    *, force_rebuild: bool = False, my_cm: Optional[str] = None,
    progress: Callable[[str], None] | None = None,
) -> Tuple[Dict[str, Any], pd.DataFrame, List[str]]:
    """Return the latest (report, df, warnings).

    Rebuilds when the source key differs from the cached entry, or when
    force_rebuild is set. On force_rebuild, reuses the enriched DataFrame if
    the source key is unchanged (only GSheet + report assembly re-run).

    Blocking: a cold build takes a minute. Never call it on the event loop —
    handlers go through a worker thread (see src/web/app.py, ACL-1399).
    """
    if bi_stats.bi_enabled():
        # Сеть — только когда ревизии ещё нет или нажат Refresh. Смену
        # периода проверяет recheck_bi_revision; фонового опроса нет
        # (ACL-2668 #21): запрос страницы не ждёт BI (ACL-1399).
        if force_rebuild or bi_stats.known_revision() is None:
            bi_stats.refresh_revision(force=True)
    from src.analysis_agent import web_bi_mapping
    with web_bi_mapping.pinned():
        expected_key = _current_key()
        cm_key = _report_key(my_cm)

        if not force_rebuild:
            hit = _warm_hit(expected_key, cm_key)
            if hit is not None:
                return hit
            # ACL-2260 / ACL-2668: the source moved (new BI revision / archive), but
            # memory is short: keep serving the report already in memory. Only when
            # there is none at all the build must run - there is nothing to show instead.
            if rebuild_deferred():
                # A concurrent builder may swap _CACHE["entry"] at any point.
                # Validate and return the very same captured report tuple.
                entry = _CACHE["entry"]
                deferred = _compatible_entry(entry, cm_key, web_bi_mapping.cache_key())
                if deferred is not None:
                    return deferred

    requested = _BUILDS_STARTED[0]
    with _BUILD_LOCK, web_bi_mapping.pinned():
        # Пока ждали замок, отчёт мог собрать другой поток. Для обычного
        # запроса это готовый ответ; для force_rebuild — только если та сборка
        # НАЧАЛАСЬ после нашего запроса (сборки идут строго по одной), иначе
        # её данные старше нажатия Refresh.
        expected_key = _current_key()
        cm_key = _report_key(my_cm)
        if not force_rebuild or _BUILDS_STARTED[0] > requested:
            hit = _warm_hit(expected_key, cm_key)
            if hit is not None:
                return hit
        if force_rebuild and cm_key in _CACHE["reports"]:
            _CACHE["reports"][cm_key].pop("_sheet_rows", None)       # Refresh reads the accounts sheet again
        _BUILDS_STARTED[0] += 1
        return _build_locked(expected_key, cm_key, progress=progress)


# Сколько сборок начато — см. force_rebuild выше.
_BUILDS_STARTED = [0]


def _build_locked(expected_key, cm_key: str, *, progress=None):
    reused_df = None
    if (
        expected_key is not None
        and _CACHE.get("source_key") == expected_key
        and _CACHE.get("source_df") is not None
    ):
        reused_df = _CACHE["source_df"]

    options = {"progress": progress} if progress is not None else {}
    accounts = _accounts_now()                   # before the read: a later change makes the next report
    # Only this person's own list changed: no second trip to the accounts sheet.
    sheet = (_CACHE["reports"].get(cm_key) or {}).get("_sheet_rows") if reused_df is not None else None
    if sheet is not None:
        options["account_rows_cached"] = sheet
    report, df, warnings = load_morning_report(
        enriched_df=reused_df, my_cm=cm_key.partition(_PERSON)[0] or None, **options
    )
    report["_accounts_key"], report["_warnings"] = accounts, warnings
    if sheet is not None:
        report["_sheet_rows"] = sheet
    # Refresh can change values or account rows without changing the DF length.
    # Derived period reports must belong to this exact rebuild.
    report["_cache_revision"] = next(_REVISIONS)

    # A new source version invalidates every buyer's report, not just this one.
    # ACL-1399: читатели берут тёплый отчёт без замка (из цикла и из пула) —
    # только через снимок `entry` ниже, который ставится последним.
    new_source = _CACHE["key"] != expected_key
    reports = {} if new_source else dict(_CACHE["reports"])
    reports[cm_key] = report
    _CACHE["df"] = df
    _CACHE["warnings"] = warnings
    _CACHE["source_key"] = expected_key
    # ACL-103: архив, прочитанный вместо упавшего BI, не переиспользуется —
    # следующий Refresh снова пробует BI, а не держит фолбэк до новой загрузки.
    # Без BI (ACL-3094) архив и есть источник: его DF переиспользуется по ключу.
    # Окно BI без архива (архив был занят или сломан) тоже не переиспользуется:
    # в нём нет истории, а следующий Refresh снова читает архив (ACL-3094 F4).
    bi_fallback = bi_stats.bi_enabled() and (
        df.attrs.get("stats_source") != "bi" or bool(df.attrs.get("archive_failed")))
    _CACHE["source_df"] = None if bi_fallback else df
    _CACHE["reports"] = reports
    from datetime import datetime
    _CACHE["built_at"] = datetime.now().isoformat(timespec="seconds")
    _CACHE["key"] = expected_key
    # Читатели без замка видят только этот кортеж — он заменяется целиком.
    _CACHE["entry"] = (expected_key, reports, df, warnings)
    if new_source:
        _notify_new_source(expected_key)
    return report, df, warnings


_log = logging.getLogger(__name__)

# ACL-1816: слушатели «собран новый источник статистики» (ключ кэша сменился).
# Rules ставит здесь только задание в очередь; пересборка отчёта другого
# менеджера по тому же источнику слушателей не будит.
_BUILD_LISTENERS: List[Callable[[Any], None]] = []


def add_build_listener(fn: Callable[[Any], None]) -> None:
    if fn not in _BUILD_LISTENERS:
        _BUILD_LISTENERS.append(fn)


def _notify_new_source(key: Any) -> None:
    for fn in list(_BUILD_LISTENERS):
        try:
            fn(key)
        except Exception:  # noqa: BLE001 - слушатель не должен ломать сборку отчёта
            _log.exception("Statistics source listener failed")


# ── Фоновая сборка (ACL-1399) ──────────────────────────────────────────
#
# После перезапуска первая страница ждала холодную сборку (~минуту), и всё
# это время сервер не отвечал ни на что — даже на /health. Теперь страница
# сразу отдаёт «цифры загружаются», а сборка идёт здесь, в своём потоке.
_WARM_LOCK = threading.Lock()
_WARM: Dict[str, Any] = {"thread": None, "error": None, "token": None, "stage": None}


def background_progress_callback() -> Callable[[str], None]:
    """Bind progress to the owning background job, including its pool workers.

    A callback from a foreground build or an earlier finished job cannot update
    the active loading screen. No file reads or report work happen under this lock.
    """
    owner = threading.current_thread()

    def update(stage: str) -> None:
        if stage not in ("reading", "processing", "preparing"):
            return
        with _WARM_LOCK:
            if _WARM["thread"] is owner:
                _WARM["stage"] = stage

    return update


def start_background_build(job: Callable[[], Any], *, token: Any = None) -> bool:
    """Запустить `job` в фоновом потоке, если такой ещё не идёт.

    `token` — что именно собирается (период страницы): статус отвечает «идёт»
    только для той же страницы. Ошибка сборки запоминается, а не теряется:
    страница покажет её обычным путём.
    """
    with _WARM_LOCK:
        running = _WARM["thread"]
        if running is not None and running.is_alive():
            return False
        _WARM["error"] = None
        _WARM["token"] = token
        _WARM["stage"] = None

        def run() -> None:
            try:
                job()
            except Exception as exc:  # noqa: BLE001 — покажем на странице
                with _WARM_LOCK:
                    _WARM["error"] = str(exc) or type(exc).__name__
            finally:
                with _WARM_LOCK:
                    if _WARM["thread"] is threading.current_thread():
                        _WARM["thread"] = None

        thread = threading.Thread(target=run, name="acl-report-build", daemon=True)
        _WARM["thread"] = thread
        thread.start()
        return True


def background_build_state() -> Dict[str, Any]:
    """{"building": bool, "error": str|None, "token": ...} — без ожидания."""
    with _WARM_LOCK:
        thread = _WARM["thread"]
        return {
            "building": thread is not None and thread.is_alive(),
            "error": _WARM["error"],
            "token": _WARM["token"],
            "stage": _WARM["stage"],
        }


def forget_background_error() -> Optional[str]:
    with _WARM_LOCK:
        error, _WARM["error"] = _WARM["error"], None
        return error


def entry_source_key():
    """Source key of the report now in memory (what the last build was made from)."""
    entry = _CACHE["entry"]
    return entry[0] if entry is not None else None


def recheck_bi_revision(timeout: float = 4.0) -> None:
    """Спросить BI о новой ревизии по событию страницы (ACL-2668 #21).

    Вызывается при смене периода или сравнения: новые данные в BI видны
    тогда, когда байер что-то делает, а не опросом раз в пять минут. Вопрос
    идёт в отдельном потоке, страница ждёт не дольше `timeout` секунд; если
    BI отвечает дольше, ответ всё равно обновит ревизию, и новый ключ
    пересоберёт отчёт при следующем запросе. Не вызывать из цикла событий.
    """
    if not bi_stats.bi_enabled():
        return
    worker = threading.Thread(
        target=bi_stats.refresh_revision, kwargs={"force": True},
        name="acl-bi-revision-event", daemon=True,
    )
    worker.start()
    worker.join(timeout)


def verified_source_key(timeout: float = 4.0):
    """Current source key, asking BI for its revision if it is not known yet.

    ACL-2207: after a restart the revision is unknown, and a stored page can
    only be called current once it has been compared with it. The question goes
    to BI in a helper thread so an unreachable server costs `timeout` seconds,
    not the connect timeout; if it stays unknown the key is None, which the
    caller must treat as "not verified". Never call on the event loop.
    """
    try:
        if bi_stats.bi_enabled() and bi_stats.known_revision() is None:
            worker = threading.Thread(
                target=bi_stats.refresh_revision, name="acl-bi-revision-once", daemon=True
            )
            worker.start()
            worker.join(timeout)
        key = _current_key()
    except Exception:  # noqa: BLE001 — unreadable source / BI settings: not verified
        return None
    # BI answered "unavailable": the revision is a placeholder, not a version.
    if bi_stats.bi_enabled() and bi_stats.known_revision() in (None, "unavailable"):
        return None
    return key


def cache_built_at() -> Optional[str]:
    return _CACHE["built_at"]


def cache_clear(*, keep_source_df: bool = False) -> None:
    """Evict report cache. Optionally keep the enriched statistics DF for a fast rebuild."""
    source_key = _CACHE.get("source_key") if keep_source_df else None
    source_df = _CACHE.get("source_df") if keep_source_df else None
    _CACHE["entry"] = None
    _CACHE["key"] = None
    _CACHE["reports"] = {}
    _CACHE["df"] = None
    _CACHE["warnings"] = []
    _CACHE["built_at"] = None
    _CACHE["source_key"] = source_key
    _CACHE["source_df"] = source_df

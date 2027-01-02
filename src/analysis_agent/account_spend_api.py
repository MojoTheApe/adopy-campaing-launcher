"""Чтение спенда, состояния кабинета и дерева через Graph API внутри профиля (ACL-1760).

По умолчанию (ACL-2785) работает API; `ACL_FB_BACKEND=rpa` в `.env` машины включает RPA вручную. Тогда
«Read spend» / «Read all spend» и разбивка по странам идут не кликами по Ads
Manager, а GET-запросами `fetch()` из своей вкладки профиля (`src/fb_api`,
ACL-1756). Ответ — ровно тот же `SpendReading` / `CountrySplit`, что отдаёт
RPA, поэтому экран не меняется; отличается только `source: "api"`.

Что берётся там же, где у RPA-чтения, и не обходится:

* очередь и замок — вызов приходит из `account_spend.start_read` /
  `country_split.start_split`, то есть под `browser_operation.reading()` и
  замком профиля, как и RPA-чтение;
* место по памяти (ACL-1603) и жизнь профиля — как у RPA-чтения (ACL-1580):
  закрытый профиль поднимается только после `publish_jobs._slots.acquire(...)`
  (та же очередь, `share_profile=True`), а после чтения мягко останавливается
  ТОЛЬКО профиль, который поднял это чтение (`account_spend._finish_started` →
  `stop_profile_on_request`, `allow_kill=False`), и место отпускается — и при
  отказе тоже. Удачный Read spend, после которого ещё нужна разбивка стран,
  держит окно `CLOSE_GRACE_S`; страны подхватывают его (`_take_over_pending`).
  Уже работавший профиль, окно руками, профиль Publish не останавливаются;
* открытый профиль цепляем по его локальному порту отладки, без MLX и без
  очереди (как `attach_existing_only` у RPA); окно, открытое руками, не
  трогаем — отказ с кодом `open_by_hand`.

Лимиты: пауза между вызовами (`ACL_FB_API_MIN_INTERVAL_S`); своего потолка
вызовов на чтение нет (решение владельца, ACL-2668: «надо безлимитно»).
Заголовков лимитов из страницы не видно, поэтому опора — коды 4/17/32/613/80000–80014: после такого кода профиль на
время «остывает», новое чтение отказывает без единого вызова.

Токен сессии остаётся во вкладке: сюда приходят только JSON-ответы.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from src.analysis_agent import account_spend as _as
from src.fb_ads_rpa.operations import browser_operation
from src.fb_api import account_blocks as _blocks
from src.fb_api import account_status as _account_status
from src.fb_api import profile as _fb_profile
from src.fb_api import telemetry as _tm
from src.fb_api.graph import (
    CallBudget,
    Checkpoint,
    GraphClient,
    GraphError,
    GraphStop,
    LoggedOut,
    PageFailed,
    PageUnresponsive,
    PolicyBlocked,
    RateLimited,
    WritesBlocked,
    WriteUnknown,
    normalize_act,
    page_state_stop,
)

log = logging.getLogger(__name__)

BACKEND_ENV = "ACL_FB_BACKEND"
MIN_INTERVAL_ENV = "ACL_FB_API_MIN_INTERVAL_S"

DEFAULT_MIN_INTERVAL_S = 1.0
#: Сколько ждать токен Ads Manager в своей вкладке.
READY_TIMEOUT_S = 90.0

#: Сколько секунд профиль «остывает» после остановки, чтобы не стучать снова.
COOLDOWN_S = {"rate_limited": 300.0, "checkpoint": 600.0, "policy_block": 1800.0,
              "logged_out": 60.0, "page_unresponsive": 600.0}


def backend() -> str:
    """`api` (по умолчанию, ACL-2785) или `rpa` — только при явном `ACL_FB_BACKEND=rpa`."""
    from src.fb_api import backend as _backend

    return _backend.backend()


def api_enabled() -> bool:
    return backend() == "api"


def _env_number(name: str, default: float, lo: float, hi: float) -> float:
    try:
        value = float(os.environ.get(name, "") or default)
    except ValueError:
        value = default
    return max(lo, min(hi, value))


# ───────────────────────── состояние кабинета ─────────────────────────

#: ACL-3043: таблица `account_status` и её разбор живут в `src/fb_api/account_status.py`
#: (одна для Publish all, Check plan и публикации). Старые имена остаются здесь.
_STATUS_MAP = _account_status.STATUS_MAP
_DISABLE_REASONS = _account_status.DISABLE_REASONS
_as_int = _account_status.as_int
map_status = _account_status.map_status
status_from_account = _account_status.status_from_account


# ───────────────────── ACL-2610: ограничение при account_status = 1 ─────────────────────

AUTH_RESTRICTED_TEXT = ("Ad account is restricted: Meta asks to authenticate the account "
                        "(Start authentication in Ads Manager)")

_ACT_RE = re.compile(r"act_\d+", re.IGNORECASE)
_LONG_NUM_RE = re.compile(r"\d{6,}")
_TOKEN_RE = re.compile(r"EAA[A-Za-z0-9]{10,}")
#: Фразы баннера Meta. НЕПРОВЕРЕНО на живом образце (кабинет уже прошёл проверку):
#: подобраны по тексту баннера и по старому списку RPA («we restricted your ad account»).
#: Образец с ошибки записи (publish 13.11, код 31 / подкод 3858385) добавил две последние фразы.
_AUTH_PHRASES = ("restricted your ad account", "authenticate your account", "authenticate your ad account",
                 "start authentication", "confirm your identity to keep running ads",
                 "please authenticate your account", "authenticate your account in ads manager")
#: Graph-код «Please authenticate your account»: чтение и запись отвечают им, а `account_status` остаётся 1.
AUTH_CODE, AUTH_SUBCODE = 31, 3858385
MAX_ISSUES = 20


def _redact(text: Any, limit: int = 200) -> str:
    out = _TOKEN_RE.sub("[token]", str(text or ""))
    out = _ACT_RE.sub("[act]", out)
    out = _LONG_NUM_RE.sub("[id]", out)
    return " ".join(out.split())[:limit]


def compact_issues(rows: Any, level: str = "") -> list[dict]:
    """`issues_info` строк Graph → короткие записи без id (код, уровень, текст). Пусто — пусто."""
    out: list[dict] = []
    for row in rows or []:
        info = (row or {}).get("issues_info") if isinstance(row, dict) else None
        if not isinstance(info, list):
            continue
        for item in info:
            if not isinstance(item, dict):
                continue
            rec = {"level": _redact(item.get("level") or level, 30),
                   "code": _as_int(item.get("error_code")),
                   "summary": _redact(item.get("error_summary")),
                   "message": _redact(item.get("error_message") or item.get("mid_level_message"))}
            if rec["code"] is None and not rec["summary"] and not rec["message"]:
                continue
            if rec not in out:
                out.append(rec)
    return out[:MAX_ISSUES]


def is_auth_restriction(issue: dict) -> bool:
    """Это проблема «кабинет ограничен, пройдите аутентификацию»? Только по тексту Meta."""
    text = f"{issue.get('summary', '')} {issue.get('message', '')}".lower()
    return any(p in text for p in _AUTH_PHRASES)


def is_auth_stop(stop: Any) -> bool:
    """Стоп Graph «authenticate your account»: класс `AuthRequired` или пара 31/3858385."""
    return (getattr(stop, "code", None) == AUTH_CODE and getattr(stop, "subcode", None) == AUTH_SUBCODE)         or type(stop).__name__ == "AuthRequired"


def note_auth_stop(stop: Any, account: str) -> bool:
    """Стоп 31/3858385 по кабинету → его статус `restricted` с шагом аутентификации (ACL-2610).

    Ни одного запроса: стоп уже получен чтением или записью. Идёт через `put_status` (правила ACL-2419).
    """
    if not account or not is_auth_stop(stop):
        return False
    try:
        return _as.put_status(account, "restricted", AUTH_RESTRICTED_TEXT, source="api", at=_as._now())  # noqa: SLF001
    except Exception:  # noqa: BLE001 — статус вторичен, стоп важнее
        log.exception("Could not store the authentication status of %s", account)
        return False


def has_auth_restriction(issues: Any) -> bool:
    return any(is_auth_restriction(i) for i in issues or [] if isinstance(i, dict))


# ───────────────────────── дерево ─────────────────────────

#: `effective_status` → слово колонки Delivery. Слова подобраны так, чтобы
#: экран (`/off|review|reject|not deliver|error/`) красил остановленное.
_DELIVERY = {
    "ACTIVE": "Active",
    "PAUSED": "Off",
    "CAMPAIGN_PAUSED": "Campaign off",
    "ADSET_PAUSED": "Ad set off",
    "PENDING_REVIEW": "In review",
    "IN_PROCESS": "In review",
    "PREAPPROVED": "In review",
    "DISAPPROVED": "Rejected",
    "WITH_ISSUES": "Active, with issues",
    "PENDING_BILLING_INFO": "Error: billing info needed",
}

LEAD_ACTIONS = ("lead", "onsite_conversion.lead_grouped", "offsite_conversion.fb_pixel_lead")


def _num(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


#: Знак, которым Ads Manager подписывает сумму (RPA записывал его, а не код:
#: `_written_currency`, ACL-1760 live 10.10). Только четыре знака, которые
#: знают `money_format.fmt_currency` и `amapMoney`; остальное остаётся кодом
#: (`BRL 21.61`), а `R$`/`MX$` экран не знает бы и показал «currency unknown».
_SIGNS = {"USD": "$", "EUR": "€", "GBP": "£", "ILS": "₪"}


def display_currency(code: Any) -> str:
    """ISO-код из Graph → то, что хранило RPA-чтение: знак или код как есть."""
    text = str(code or "").strip().upper()
    return _SIGNS.get(text, text)


def _money(amount: float, currency: str) -> str:
    """«$100.00» / «BRL 100.00» — как пишет Ads Manager; число разбирает `amapMoneyIn`."""
    shown = display_currency(currency)
    if shown in _SIGNS.values():
        return f"{shown}{amount:,.2f}"
    return f"{shown} {amount:,.2f}".strip()


def _leads(row: dict) -> int:
    """Лиды строки: `lead` — общий счёт, если его нет — самый большой из частных."""
    by_kind: dict[str, int] = {}
    for action in row.get("actions") or []:
        if isinstance(action, dict) and str(action.get("action_type") or "") in LEAD_ACTIONS:
            by_kind[str(action["action_type"])] = int(_num(action.get("value")))
    if "lead" in by_kind:
        return by_kind["lead"]
    return max(by_kind.values()) if by_kind else 0


def _object(level: str, row: dict, ins: dict | None, currency: str, parent_id: str = "") -> dict:
    status = str(row.get("status") or "").upper()
    effective = str(row.get("effective_status") or "").upper()
    spend = results = cost = ""
    if ins:
        amount = _num(ins.get("spend"))
        spend = _money(amount, currency)
        leads = _leads(ins)
        if leads:
            results = f"{leads} Leads"
            cost = _money(amount / leads, currency) + " per lead"
    return _as.AdObject(
        level=level,
        id=str(row.get("id") or ""),
        name=_as.clean_object_name(row.get("name")),
        switch="on" if status == "ACTIVE" else "off" if status == "PAUSED" else "unknown",
        switch_label=f"Meta status {status}" if status else "",
        delivery=_DELIVERY.get(effective, effective.replace("_", " ").capitalize()),
        spend=spend,
        results=results,
        cost_per_result=cost,
        id_from="graph api",
        parent_id=parent_id,
    ).to_dict()


def build_objects(campaigns: list[dict], ads: list[dict], campaign_ins: dict[str, dict],
                  ad_ins: dict[str, dict], currency: str) -> list[dict]:
    """Дерево той же формы, что `_read_tree`: кампании, потом объявления по родителям."""
    out = [_object("campaign", c, campaign_ins.get(str(c.get("id"))), currency) for c in campaigns]
    order = {str(c.get("id")): i for i, c in enumerate(campaigns)}
    shown = [a for a in ads if str(a.get("campaign_id") or "") in order]
    shown.sort(key=lambda a: order[str(a.get("campaign_id"))])
    out += [_object("ad", a, ad_ins.get(str(a.get("id"))), currency, parent_id=str(a.get("campaign_id")))
            for a in shown]
    return out


# ───────────────────────── охлаждение после лимита ─────────────────────────

_COOLDOWN: dict[str, tuple[float, str]] = {}
_COOLDOWN_LOCK = threading.Lock()


def _cooldown_state(key: str) -> tuple[float, str]:
    """`(сколько секунд ещё остывать, по какой причине)`.

    ACL-2091: a persisted hold has no timer, so it reads as `(inf, kind)` (a cheap read of the small holds
    file): the readers that ask "may I touch this profile?" (warm gate, publish, background reads) all see it.
    """
    with _COOLDOWN_LOCK:
        until, kind = _COOLDOWN.get(key, (0.0, ""))
    left = max(0.0, until - time.monotonic())
    if left > 0:
        return left, kind
    held = _blocks.hold_of(key)
    return (float("inf"), str(held.get("kind") or "")) if held else (0.0, kind)


#: ACL-2262: ключи профилей, чья пауза «вкладка не отвечает» уже снималась в этом эпизоде зависания.
_FROZEN_RELEASED: set[str] = set()


def frozen_tab_replaceable(key: str) -> bool:
    """ACL-2262: пауза «вкладка не отвечает» может быть снята ради ОДНОЙ замены вкладки.

    Только если включены managed sessions и в этом эпизоде зависания пауза ещё не снималась. Если
    замена тоже зависла, пауза ставится заново и остаётся полной (профиль не долбим).
    """
    with _COOLDOWN_LOCK:
        until, kind = _COOLDOWN.get(key, (0.0, ""))
        if kind != "page_unresponsive" or until <= time.monotonic() or key in _FROZEN_RELEASED:
            return False
    try:
        from src.fb_api.connection import settings

        return bool(settings()["managed_sessions"])
    except Exception:  # noqa: BLE001 — unreadable settings: keep the wait
        return False


def release_frozen_tab_cooldown(key: str) -> bool:
    """Снять паузу прямо перед тёплой выдачей вкладки (где зависшая вкладка заменяется). Один раз за эпизод."""
    if not frozen_tab_replaceable(key):
        return False
    with _COOLDOWN_LOCK:
        if _COOLDOWN.get(key, (0.0, ""))[1] == "page_unresponsive":
            del _COOLDOWN[key]
            _FROZEN_RELEASED.add(key)
            _blocks.forget_timed(key)
            return True
    return False


def clear_frozen_tab_cooldown(key: str) -> None:
    """ACL-2299: a job that waits in the queue after its replacement tab froze too starts again on its own
    backoff; the 10-minute frozen-tab pause would only add a second, blind wait. Never used for a plain stop."""
    with _COOLDOWN_LOCK:
        if _COOLDOWN.get(key, (0.0, ""))[1] == "page_unresponsive":
            del _COOLDOWN[key]
        _FROZEN_RELEASED.discard(key)
    _blocks.forget_timed(key)


def note_tab_recovered(key: str) -> None:
    """Вкладка выдана и отвечает: эпизод зависания закончен, следующий получит новую замену."""
    with _COOLDOWN_LOCK:
        _FROZEN_RELEASED.discard(key)
    _blocks.forget_timed(key)
    _blocks.clear(key, "recovered", kind="page_unresponsive")     # ACL-2091: the tab answers, the freeze is over


def _person_started() -> bool:
    """ACL-2668: действие запустил человек (кнопка, команда, Publish/Check plan), а не расписание или фон."""
    try:
        from src.fb_api.connection import person_started

        if person_started():
            return True
    except Exception:  # noqa: BLE001 - нечитаемый флаг: считаем фоном, пауза остаётся
        pass
    return _blocks.buyer_started()


def _cooldown_left(key: str) -> float:
    return _cooldown_state(key)[0]


def _launch_note_session(profile_id: str, state: dict, account: str) -> None:
    """ACL-2117: телеметрия — была ли сессия Graph на первой странице после переоткрытия."""
    try:
        from src.fb_api import launch as _launch

        _launch.note_graph_session(profile_id, bool(state.get("has_token")), account=account)
    except Exception:  # noqa: BLE001
        pass


def _replacement_spent(key: str) -> bool:
    """ACL-2091 D4: the one tab replacement of this freeze episode is used (or cannot happen)."""
    with _COOLDOWN_LOCK:
        if key in _FROZEN_RELEASED:
            return True
    try:
        from src.fb_api.connection import settings

        return not bool(settings()["managed_sessions"])
    except Exception:  # noqa: BLE001 — unreadable settings: nothing will replace the tab
        return True


def _start_cooldown(key: str, stop: GraphStop, label: str = "") -> None:
    secs = COOLDOWN_S.get(stop.kind)
    if secs is None:
        return
    note_auth_stop(stop, label)
    # ACL-2091: checkpoint, a login page, a policy block and a frozen tab whose replacement is spent are
    # holds: persisted, no timer, lifted only by a person (Retry). Everything else stays a timed pause.
    if _blocks.note_stop(key, label, stop, replacement_spent=_replacement_spent(key)):
        with _COOLDOWN_LOCK:
            _COOLDOWN.pop(key, None)
        return
    secs = max(secs, float(getattr(stop, "retry_after_s", None) or 0))
    with _COOLDOWN_LOCK:
        _COOLDOWN[key] = (time.monotonic() + secs, stop.kind)


# ───────────────────────── сессия: профиль → вкладка → клиент ─────────────────────────

class ApiReadError(RuntimeError):
    """Отказ чтения с текстом человеку и устойчивым кодом для экрана."""

    def __init__(self, message: str, code: str = ""):
        super().__init__(_tm.scrub(message))
        self.code = code


@dataclass
class _Session:
    client: GraphClient
    act: str
    account: str
    notes: dict = field(default_factory=dict)
    #: Профиль, который это чтение подняло, держится ещё `CLOSE_GRACE_S` после
    #: удачного чтения: за ним придёт чтение стран (ACL-1580).
    keep_next: bool = False
    #: ACL-2117: сколько секунд держать такое окно (вместо `CLOSE_GRACE_S`); None — обычно.
    keep_grace_s: float | None = None
    #: ACL-2117: keep-open включён — окно остаётся «удобным» kept-окном без своего таймера.
    keep_convenience: bool = False
    #: ACL-3559: keep this read's tab for the composition read that follows (`_park_tab`).
    park_tab: bool = False
    #: Immutable actual producer identity; never inferred from a later map read.
    profile_id: str = ""


#: ACL-3559: profile -> (cabinet, tab, graph) of a finished read, for the follow-up read of the same cabinet.
_PARKED: dict[str, tuple[str, Any, Any]] = {}
_PARKED_LOCK = threading.Lock()


def _park_tab(profile_id: str, act: str, tab: Any, graph: Any) -> None:
    _drop_parked(profile_id)
    with _PARKED_LOCK:
        _PARKED[profile_id] = (act, tab, graph)


def _take_parked(profile_id: str, act: str) -> tuple[Any, Any] | None:
    """The kept tab of this cabinet; a tab of another cabinet is closed."""
    with _PARKED_LOCK:
        kept = _PARKED.pop(profile_id, None)
    if kept is None:
        return None
    if kept[0] != act:
        _close_quietly(kept[1])
        return None
    return kept[1], kept[2]


def _drop_parked(profile_id: str) -> None:
    with _PARKED_LOCK:
        kept = _PARKED.pop(profile_id, None)
    if kept is not None:
        _close_quietly(kept[1])


def _close_quietly(tab: Any) -> None:
    try:
        tab.close()
    except Exception:  # noqa: BLE001 — the browser may be gone already
        log.debug("a kept tab was not closed", exc_info=True)


# Точки подмены в тестах: настоящий браузер здесь не нужен.
def _probe_local(profile_id: str) -> tuple[str, int | None]:
    # Браузер, переживший нашу недавнюю остановку, — "closing": к его порту не цепляемся.
    return _fb_profile.probe_local(profile_id)


def _open_profile(profile_id: str, folder_id: str, instance: str):
    return _fb_profile.open_profile(profile_id, folder_id, instance)


@dataclass
class _LegacyLease:
    """ACL-2316: the little a `TabPatience` needs from a lease, for a session that is not in the warm registry."""
    profile_id: str
    account: str
    tab: Any = None


def _open_tab(cdp_url: str):
    from src.fb_api.cdp import PageTab

    return PageTab.open(cdp_url)


def _make_graph(tab, *, commands_act: str | None = None, photo: bool = False):
    from src.fb_api.token_capture import InPageGraph

    if photo:
        # ACL-2533: only the form-background upload (web session); no Graph writes, no object edits.
        return InPageGraph(tab, form_photo=True)
    if commands_act:
        # ACL-1800: правка существующих объектов — отдельный режим записи.
        return InPageGraph(tab, allow_object_updates=True, write_act=commands_act)
    return InPageGraph(tab)


def _open_gated(entry, account: str, held: "_as._ReadOpen"):
    """Профиль с портом отладки; закрытый поднимается только с местом в очереди.

    Что чтение подняло само, отмечается в `held` (`_ReadOpen`, как у RPA):
    после чтения `_finish_started` мягко остановит ровно его и отпустит место.
    Профиль, который уже работал, был открыт руками или делится с Publish,
    `held` не получает — его чтение не закроет.
    """
    profile_id = (getattr(entry, "profile_id", "") or "").strip()
    if not profile_id:
        raise ApiReadError(f"{account} has no profile_id in the account map")
    folder_id = (getattr(entry, "folder_id", "") or "").strip()
    instance = (getattr(entry, "multilogin_instance", "") or "A").strip() or "A"

    queue = None
    slot_id = ""
    shared = False
    gated = False
    kind, _port = _probe_local(profile_id)
    if kind in ("none", "closing") and not _as.may_open_closed_profile():
        # ACL-2272 (owner rule 2026-10-28): page load, background and scheduled reads only use a profile that
        # is already open. A closed one is left alone: nothing started, no slot taken, nothing read.
        raise ApiReadError(_as.profile_closed_message(account), code=_as.PROFILE_CLOSED_CODE)
    if kind == "none":
        # ACL-1812 (ревью #813, B1): закрыли недавно — не поднимаем, и в очередь за местом не встаём.
        from src.fb_api import stop_log as _stop_log

        # ACL-2117: ждём, пока MLX досохранит профиль после остановки; отказ — только если ждать слишком долго.
        why = _stop_log.wait_or_refusal(profile_id, on_wait=lambda text: _as._set_wait_note(account, text))
        if why:
            raise ApiReadError(why, code="restart_cooldown")
        # Профиль не работает: его поднимет MLX — значит, нужно место по памяти
        # (ACL-1603), та же очередь, что у RPA-чтений и Publish.
        queue = _as._slot_queue()
        slot_id = f"read-api:{account}:{uuid.uuid4().hex[:8]}"
        try:
            grant = queue.acquire(
                slot_id, profile_id,
                on_wait=lambda verdict: _as._set_wait_note(account, _as._slot_wait_note(verdict)),
                share_profile=True,
            )
        finally:
            _as._set_wait_note(account, "")
        shared = bool(grant and grant.get("shared"))
        gated = True
        # Ожидание места долгое, а профиль мог открыть кто-то ещё (Publish,
        # человек): тогда он не наш, место отпускаем (ревью PR #583, F2).
        if _probe_local(profile_id)[0] != "none":
            if not shared:
                queue.release(slot_id)
            gated = False
    began = time.monotonic()
    try:
        if gated:
            _as._set_wait_note(account, _as.STARTING_NOTE.format(account=account))
        from src.fb_api import mlx_session as _mlx

        # ACL-2821: у чтения своя пачка — отказанный слот в её пределах не стартуем снова и снова.
        from src.web import operational_auth
        operational_auth.verify_entry(entry, account)
        with _mlx.scope(account=account, batch=f"read-{uuid.uuid4().hex[:12]}"):
            opened = _open_profile(profile_id, folder_id, instance)
    except BaseException:
        if gated and not shared:
            try:
                queue.release(slot_id)
            except Exception:
                log.exception("Could not release the profile slot of %s", account)
        raise
    finally:
        if gated:
            _as._set_wait_note(account, "")

    if gated and getattr(opened, "started_now", False):
        # Подняли мы: чтение закроет профиль и отпустит место (если оно своё).
        held.started = not shared
        held.slot_id = "" if shared else slot_id
        held.profile_id = profile_id
        held.entry = entry
        held.started_mono = began
        try:
            held.grants_seen = int(queue.grants(profile_id))
        except Exception:
            held.grants_seen = 0
        if held.started and getattr(opened, "port", None):
            # ACL-3739: окно подняли мы — «Close profiles» сможет его закрыть и после рестарта.
            _warm_registry().mark_started(profile_id, opened.port)
    else:
        if gated and not shared:
            queue.release(slot_id)           # профиль уже работал — место не нужно
        # Профиль, поднятый прошлым чтением и ждущий закрытия, закроет это чтение.
        _as._take_over_pending(profile_id, held)
    return opened


#: Что видит человек, пока действие ждёт, пока кончится чужое тяжёлое (ACL-1812).
WARM_WAIT_NOTE = "Waiting for another account action to finish"
WARM_MEMORY_NOTE = "Waiting for free memory"


def _warm_registry():
    from src.fb_api import warm

    return warm.registry()


@contextmanager
def _warm_session(account: str, act: str, key: str, profile_id: str, commands: bool, photo: bool = False,
                  preview: bool = False):
    """ACL-1862 (G1): сессия на тёплой вкладке всегда под замком физического профиля.

    Замок реентерантный: чтение/команда/публикация, уже державшие его, не ждут и не берут другой ключ;
    вызывающий без замка (боковой путь) берёт его здесь на всю сессию, включая сверку и возврат вкладки.
    `checkout` без замка у потока закрыт (`profile_lease`).
    """
    from src.fb_ads_rpa.operations import READ_WAIT_SECONDS, profile_lock
    from src.fb_ads_rpa.profile_lease import ProfileLeaseError

    try:
        hold = profile_lock(profile_id).holding(timeout=READ_WAIT_SECONDS)
        hold.__enter__()
    except ProfileLeaseError as exc:
        from src.web.buyer_holds import ProfileHeld

        raise ApiReadError(str(exc), code="held" if isinstance(exc, ProfileHeld) else "profile_lease") from exc
    try:
        extra = {"photo": True} if photo else {}        # ACL-2533: only when set, so older call shapes stay valid
        if preview:
            extra["preview"] = True
        with _warm_session_held(account, act, key, profile_id, commands, **extra) as sess:
            yield sess
    finally:
        hold.__exit__(None, None, None)


@contextmanager
def _warm_session_held(account: str, act: str, key: str, profile_id: str, commands: bool, photo: bool = False,
                       preview: bool = False):
    """Сессия поверх тёплой вкладки: замок профиля, ворота, проверка живости, клиент.

    Вкладку после действия НЕ закрываем и профиль НЕ останавливаем. Охлаждения
    и причины остановки — те же, что у обычного пути, и
    считаются на каждое действие.
    """
    from src.fb_api import warm as _warm

    # ACL-2791: the preview of a command takes the SAME graph mode as its execute (reads only: the client
    # below stays without writes), so the kept light tab already holds that graph and execute needs no new
    # capture tab and no second token hand-over. A lost tab simply gets one lease as before.
    with_object_edits = bool(commands or preview)
    mode = "photo" if photo else (f"commands:{act}" if with_object_edits else "read")

    def make(tab):
        if photo:
            return _make_graph(tab, photo=True)
        return _make_graph(tab, commands_act=act) if with_object_edits else _make_graph(tab)

    release_frozen_tab_cooldown(key)
    try:
        lease = _warm_registry().checkout(
            profile_id, account=account, act=act, mode=mode, make_graph=make,
            ready_timeout=READY_TIMEOUT_S,
            on_wait=lambda why: _as._set_wait_note(
                account, WARM_MEMORY_NOTE if why in ("below_reserve", "memory_low", "memory_unknown")
                else WARM_WAIT_NOTE))
        note_tab_recovered(key)
        _blocks.lift_after_probe(key)      # ACL-2091/2668: the page answered a person's own action: the hold is over
    except _warm.WarmError as exc:
        raise ApiReadError(str(exc), code=exc.code) from exc
    except GraphStop as exc:
        _start_cooldown(key, exc, account)
        raise
    finally:
        _as._set_wait_note(account, "")
    stop: BaseException | None = None
    try:
        client = GraphClient(
            lease.graph,
            allow_writes=bool(commands),
            min_interval_s=_env_number(MIN_INTERVAL_ENV, DEFAULT_MIN_INTERVAL_S, 0.5, 10.0),
            max_calls=None,      # ACL-2668: без своего потолка; лимиты Meta - состояние аккаунта
        )
        sess = _Session(client=client, act=act, account=account, profile_id=profile_id)
        try:
            yield sess
        except GraphStop as exc:
            stop = exc
            raise
        finally:
            if client.stopped is not None:
                _start_cooldown(key, client.stopped, account)
                stop = stop or client.stopped
            sess.notes["calls"] = client.calls
            _blocks.settle_person_probe(key, client)      # ACL-2652: Meta answered a person's write: the code-31 hold ends
    finally:
        lease.release(stop)


def _touch_kept_window(account: str) -> None:
    """ACL-2113: окно аккаунта использовали — оставленное «для удобства» окно не простаивает."""
    try:
        from src.web import publish_jobs

        publish_jobs.touch_kept(account)
    except Exception:
        pass


@contextmanager
def _session(account: str, *, commands: bool = False, photo: bool = False, preview: bool = False,
             act_hint: str = ""):
    """Сессия чтения; по её окончании срок простоя оставленного окна идёт с нуля (ACL-2113)."""
    from src.analysis_agent.account_refresh_state import target_activity

    try:
        # Вызывающий уже держит физическую аренду профиля. ACL-2668: общей машинной
        # читалки нет — чтения разных аккаунтов идут параллельно.
        with (target_activity(_as._profile_key(account)),
              _blocks.problem_action("command" if commands else "read", only_if_unset=True)):
            extra = {"photo": True} if photo else {}    # ACL-2533: only when set
            if preview:
                extra["preview"] = True                  # ACL-2791: only when set
            if act_hint:
                extra["act_hint"] = act_hint             # ACL-3031: only when set
            with _open_session(account, commands=commands, **extra) as sess:
                yield sess
    finally:
        _touch_kept_window(account)


@contextmanager
def _open_session(account: str, *, commands: bool = False, photo: bool = False, preview: bool = False,
                  act_hint: str = ""):
    """Профиль → вкладка → клиент. `commands=True` (ACL-1800) — клиент с правом
    ТОЛЬКО на правку существующих объектов (статус/бюджет/ставка)."""
    from src.web import operational_auth, web_child
    if web_child.is_web_child() and (commands or photo):
        # A write needs a complete account; the client below rechecks the same grant before every call.
        grant = operational_auth.current_grant()
        if grant is None or grant.prepare_only:
            raise operational_auth.Denied(403, "This account is not ready for changes.")
    entry = _as._entry_for(account)
    operational_auth.verify_entry(entry, account)
    if entry is None:
        raise ApiReadError(f"{account} is not in the account map")
    # ACL-3031: an account added in bulk has no number yet; the tab opens on the cabinet Ads Manager itself named
    # in this profile (`act_hint`), only to list the cabinets the profile sees. A number in the map always wins.
    raw_act = (getattr(entry, "ad_account_id", "") or "").strip() or (act_hint or "").strip()
    if not raw_act:
        raise ApiReadError(f"{account} has no ad_account_id in the account map")
    try:
        act = normalize_act(raw_act)
    except ValueError as exc:
        raise ApiReadError(str(exc)) from exc

    if not (getattr(entry, "profile_id", "") or "").strip():
        raise ApiReadError(f"{account} has no profile_id in the account map")
    from src.analysis_agent.account_refresh_machine import verify_binding
    from src.fb_ads_rpa.profile_lease import physical_profile_key
    profile_id = entry.profile_id.strip()
    verify_binding(act, profile_id)
    # The entry is immutable. A later map lookup must not move this actual
    # session's cooldown to another physical profile.
    key = physical_profile_key(profile_id)
    left, why = _cooldown_state(key)
    # ACL-2262: a hung tab is replaced once per episode by the warm checkout below; the pause is lifted
    # only right before it. If the action does not go through the warm path, the pause stands.
    frozen_deferred = left > 0 and why == "page_unresponsive" and frozen_tab_replaceable(key)
    # ACL-2091: a held profile (checkpoint, login page, policy block, frozen tab) is refused for everything
    # except an action a person started on purpose (Retry / Read / Open / command / Check plan, ACL-2668): that one
    # looks at the page, and lifts the hold below once the page is healthy.
    # ACL-2652: a person's own write may also pass a code-31 hold (one attempt; the hold is cleared only after Meta answers).
    probing = left == float("inf") and ((_blocks.buyer_started() and not _blocks.lock_seen_now(key))
                                        or _blocks.person_auth_probe(key))
    # ACL-2668 (decision 7): the timed pause after a Meta stop holds background reads only (schedule, page refreshes).
    # An action the person pressed (command, Read/Retry, Check plan) goes at once; the reason stays on the account row.
    person = _person_started()
    blocked = None if probing else _blocks.refusal(
        key, account, "read",
        timed=(left, why) if left > 0 and not frozen_deferred and not person else None, replaceable=False)
    if blocked:
        held = _blocks.is_held(key)
        raise ApiReadError(blocked[0], code=_as.LOGGED_OUT_CODE if (why == "logged_out" and not held) else blocked[1])

    # ACL-1812: профиль, который человек держит «тёплым» (Open profiles for today),
    # работает через реестр: одна вкладка робота на все действия, без перезагрузки.
    from src.fb_api.connection import prepare_existing
    try:
        # The legacy warm registry can hold unrelated previously opened profiles.
        managed = not web_child.is_web_child() and profile_id and prepare_existing(_warm_registry(), entry, account)
    except Exception as exc:
        from src.fb_api.warm import WarmError
        if isinstance(exc, WarmError):
            raise ApiReadError(str(exc), code=exc.code) from exc
        raise
    if managed:
        extra = {"photo": True} if photo else {}
        if preview:
            extra["preview"] = True
        with _warm_session(account, act, key, profile_id, commands, **extra) as warm_sess:
            yield warm_sess
        return
    if frozen_deferred and not person:
        raise ApiReadError(
            f"The Ads Manager tab for {account} stopped answering on the last read; it is not "
            f"reopened for about {int(left // 60) + 1} min. Nothing was called.")

    held = _as._ReadOpen(account)
    tab = None
    sess: _Session | None = None
    problem: BaseException | None = None
    try:
        try:
            opened = _open_gated(entry, account, held)
        except _fb_profile.ProfileError as exc:
            raise ApiReadError(str(exc), code=getattr(exc, "code", "")) from exc
        except ApiReadError:
            raise
        except Exception as exc:  # noqa: BLE001 — MLX/сеть: отказ с понятным текстом
            from src.fb_api import mlx_session as _mlx

            text, code = _mlx.humanize(exc, "", account)   # ACL-1826: потеря сессии / вход в прокси
            if code:
                raise ApiReadError(text, code=code) from exc
            raise ApiReadError(
                f"{account}: the profile could not be opened with automation: {_tm.scrub(str(exc))}"
            ) from exc

        operational_auth.verify_entry(entry, account)
        state = None
        kept = None if (commands or photo) else _take_parked(profile_id, act)
        if kept is not None:                       # ACL-3559: the tab of the refresh, if it is still healthy
            tab, graph = kept
            state = graph.state()
            if not state.get("has_token") or page_state_stop(state) is not None:
                _close_quietly(tab)
                tab, state = None, None
        if state is None:
            tab = _open_tab(opened.cdp_url)
            graph = (_make_graph(tab, photo=True) if photo
                     else _make_graph(tab, commands_act=act) if commands else _make_graph(tab))
            graph.install()
            # ACL-2316: a Check plan (nothing is written) waits for a silent tab on ANY machine, then takes ONE
            # replacement tab; a second freeze stops as before. Other readers keep today's behaviour.
            from src.fb_api import warm as _warm

            patient = _warm.read_patience_active()
            shim = _LegacyLease(profile_id=profile_id, account=account, tab=tab)
            if patient:
                graph.patience = _warm_registry().patience_for(shim)
            try:
                try:
                    operational_auth.verify_entry(entry, account)
                    operational_auth.verify_provider_account(act)
                    graph.navigate(act, timeout=60.0)
                    state = graph.wait_ready(timeout=READY_TIMEOUT_S) if not patient else                     graph._patiently(lambda: graph.wait_ready(timeout=READY_TIMEOUT_S))
                except PageUnresponsive as first:
                    if not patient:
                        raise
                    _warm_registry().annotate_stop(first, shim)
                    log.info("%s: the tab stayed silent after the wait; one replacement tab (ACL-2316)", account)
                    try:
                        tab.close()
                    except Exception:
                        log.exception("Could not close the silent tab of %s", account)
                    operational_auth.verify_entry(entry, account)
                    tab = _open_tab(opened.cdp_url)
                    shim.tab = tab
                    graph = _make_graph(tab)
                    graph.install()
                    operational_auth.verify_entry(entry, account)
                    operational_auth.verify_provider_account(act)
                    graph.navigate(act, timeout=60.0)
                    state = graph.wait_ready(timeout=READY_TIMEOUT_S)
            except GraphStop as exc:
                # Вкладка не ответила, браузер назвал причину (ACL-1761 F1): охлаждение и стоп.
                if patient:
                    try:
                        prior = getattr(exc, "tab_load", None)
                        if not prior:
                            _warm_registry().annotate_stop(exc, shim)
                    except Exception:
                        pass
                _start_cooldown(key, exc, account)
                raise
        _launch_note_session(getattr(opened, "profile_id", ""), state, account)
        # ACL-3106: a checkpoint/login page stops, named by the page it was seen on (sanitized).
        page_stop = page_state_stop(state)
        if page_stop is None and not state.get("has_token"):
            raise PageFailed("Ads Manager did not finish loading (no Graph session in the page); "
                             "the profile may be logged out")
        if page_stop is not None:
            # Найдено на странице, ещё до клиента: охлаждение тоже (ревью S2).
            _start_cooldown(key, page_stop, account)
            raise page_stop
        _blocks.lift_after_probe(key)      # ACL-2091/2668: healthy page on a person's own action: the hold is over
        authorize = None
        if web_child.is_web_child():
            def authorize():
                try:
                    operational_auth.verify_entry(entry, account)
                    operational_auth.verify_provider_account(act)
                except operational_auth.Denied as exc:
                    raise GraphStop(str(exc)) from exc

        client = GraphClient(
            graph,
            allow_writes=bool(commands),
            min_interval_s=_env_number(MIN_INTERVAL_ENV, DEFAULT_MIN_INTERVAL_S, 0.5, 10.0),
            authorize=authorize,
            max_calls=None,      # ACL-2668: без своего потолка; лимиты Meta - состояние аккаунта
        )
        sess = _Session(client=client, act=act, account=account, profile_id=profile_id)
        try:
            operational_auth.verify_entry(entry, account)
            operational_auth.verify_provider_account(act)
            yield sess
        finally:
            if client.stopped is not None:
                _start_cooldown(key, client.stopped, account)
                problem = client.stopped
            sess.notes["calls"] = client.calls
            _blocks.settle_person_probe(key, client)      # ACL-2652: Meta answered a person's write: the code-31 hold ends
    except BaseException as exc:
        problem = problem or exc
        raise
    finally:
        if tab is not None:
            try:
                from src.fb_api.graph import keeps_tab_open

                if keeps_tab_open(problem) and callable(getattr(tab, "leave_open", None)):
                    tab.leave_open()      # ACL-2549: the buyer solves the checkpoint / login in this tab
                elif sess is not None and sess.park_tab and problem is None and not (commands or photo):
                    _park_tab(profile_id, act, tab, graph)
                else:
                    tab.close()
            except Exception:
                log.exception("Could not close our tab for %s", account)
        # ACL-1580: профиль, который поднято этим чтением, закрывается мягкой
        # остановкой (и при отказе тоже) или ждёт `CLOSE_GRACE_S` под страны.
        # ACL-2091: разлогинен / checkpoint / зависшая вкладка / блок 368 — окно остаётся.
        try:
            _as._finish_started(held, keep_for_next=bool(sess and sess.keep_next),
                                grace_s=(sess.keep_grace_s if sess else None),
                                convenience=bool(sess and sess.keep_convenience),
                                problem=problem, api=True)
        except Exception:
            log.exception("Could not finish the profile the read started (%s)", account)


def _failure(account: str, exc: BaseException) -> tuple[str, str]:
    """Исключение чтения → `(текст человеку, код для экрана)`."""
    if isinstance(exc, ApiReadError):
        return str(exc), exc.code
    from src.fb_ads_rpa.profile_lease import ProfileLeaseError

    if isinstance(exc, ProfileLeaseError):   # ACL-1853: отказ замка профиля уже написан словами
        return str(exc), ""
    from src.fb_api.cdp import ProxyNotConnectedError

    if isinstance(exc, ProxyNotConnectedError):   # ACL-2321: текст уже написан словами
        return str(exc), ""
    if isinstance(exc, LoggedOut):
        return _as.logged_out_message(account), _as.LOGGED_OUT_CODE
    if isinstance(exc, Checkpoint):
        return (f"The {account} profile is on a Facebook checkpoint — solve it inside Multilogin, "
                "then Read again"), ""
    if isinstance(exc, CallBudget):
        # Чтение потолка не имеет (ACL-2668); сюда доходит только потолок команды в той же сессии.
        return f"Stopped: this action used up its call allowance. Meta did not limit us; try again. ({exc})", ""
    if isinstance(exc, RateLimited):
        wait = f" Try again in about {int(exc.retry_after_s // 60) + 1} min." if exc.retry_after_s else ""
        return f"Meta rate limit reached; the read was stopped.{wait} ({exc})", ""
    if isinstance(exc, PolicyBlocked):
        return f"Meta refused the request and it was not retried: {exc}", ""
    if isinstance(exc, GraphError):
        if exc.code in (10, 100, 200, 273):
            return (f"This profile has no access to the ad account for {account} "
                    f"(Graph API error {exc.code}). Check the account map and the profile."), ""
        return f"Graph API error: {exc}", ""
    if isinstance(exc, GraphStop):
        return f"Graph API read stopped: {exc}", ""
    return f"{type(exc).__name__}: {_tm.scrub(str(exc))}", ""


def _telemetry(kind: str, account: str, ok: bool, took_s: float, sess_notes: dict,
               error: str = "", stop: str = "", extra: dict | None = None) -> None:
    event = {"event": "fb_api_read", "kind": kind, "source": "api", "ok": ok,
             "took_s": round(took_s, 1), "calls": sess_notes.get("calls", 0)}
    if extra:
        event.update(extra)    # ACL-2850: wait_s / capture_s / call_s у чтений списков
    if error:
        event["error"] = error[:200]
    if stop:
        event["stop"] = stop
    trigger = sess_notes.get("trigger")
    if trigger:
        event["trigger"] = trigger  # ACL-2063: чем вызвано чтение (schedule/attention/...)
    _tm.record(event)
    _as._record("api_read", ok, took_s,
                {"account": account, "kind": kind, "source": "api",
                 "calls": sess_notes.get("calls", 0), **({"stop": stop} if stop else {}),
                 **({"trigger": trigger} if trigger else {})})


def _telemetry_skip(account: str, trigger: str, reason: str = "skipped_fresh") -> None:
    """ACL-2063: чтение пропущено (свежо) — отдельное событие, не шаг `api_read`.

    Счёт `api_read` остаётся числом настоящих открытий профиля.
    """
    _tm.record({"event": "fb_api_skip", "kind": reason, "source": "api", "trigger": trigger})
    _as._record("api_read_skip", True, 0.0, {"account": account, "reason": reason, "trigger": trigger})


def _report_stop(exc: BaseException, account: str) -> None:
    if isinstance(exc, GraphStop) and not isinstance(exc, (LoggedOut, CallBudget)):
        _tm.report_stop(exc.kind, str(exc), {"account": account, "code": exc.code, "source": "dashboard"})


# ───────────────────────── чтение спенда ─────────────────────────

def _check_account(row: dict, act: str) -> None:
    got = str(row.get("account_id") or "").strip()
    if got and got != act.removeprefix("act_"):
        raise ApiReadError("Graph API answered for a different ad account; the reading was refused.")


def _period_total(client: GraphClient, act: str, date_from: str, date_to: str,
                  fallback_currency: str) -> tuple[float, str]:
    rows = client.insights_range(act, date_from, date_to)
    row = rows[0] if rows else {}
    currency = str(row.get("account_currency") or fallback_currency or "")
    return round(_num(row.get("spend")), 2), currency


def _tree(client: GraphClient, act: str, date_from: str, date_to: str,
          currency: str) -> tuple[list[dict], str, str, bool]:
    """Кампании и объявления. Возвращает `(объекты, как, ошибка, дошли_до_списка)`."""
    errors: list[str] = []
    try:
        campaigns = client.shown_campaigns(act)
    except GraphStop as exc:
        return [], "", f"Campaign tree was not read: {_failure('', exc)[0]}", False
    except GraphError as exc:
        return [], "", f"Campaign tree was not read: {exc}", False
    if "/campaigns" in _truncated(client):
        errors.append("the campaign list is partial: the page limit was reached")

    ads: list[dict] = []
    camp_ins: dict[str, dict] = {}
    ad_ins: dict[str, dict] = {}
    steps = (
        ("ads", lambda: client.ads(act)),
        ("campaign spend", lambda: client.insights_range(
            act, date_from, date_to, level="campaign",
            fields="campaign_id,spend,actions", max_pages=3)),
        ("ad spend", lambda: client.insights_range(
            act, date_from, date_to, level="ad", fields="ad_id,spend,actions", max_pages=3)),
    )
    for name, call in steps:
        if not campaigns and name == "ads":
            continue
        try:
            got = call()
        except GraphStop as exc:
            errors.append(f"{name} were not read: {_failure('', exc)[0]}")
            break
        except GraphError as exc:
            errors.append(f"{name} were not read: {exc}")
            continue
        if name == "ads":
            ads = got
        elif name == "campaign spend":
            camp_ins = {str(r.get("campaign_id")): r for r in got}
        else:
            ad_ins = {str(r.get("ad_id")): r for r in got}
    truncated = _truncated(client)
    for path_key, label in (("/ads", "ad list"), ("level=campaign", "campaign spend"),
                            ("level=ad", "ad spend")):
        if path_key in truncated:
            errors.append(f"the {label} is partial: the page limit was reached")
    objects = build_objects(campaigns, ads, camp_ins, ad_ins, currency)
    how = f"graph api: {len(campaigns)} campaigns, {len([o for o in objects if o['level'] == 'ad'])} ads"
    return objects, how, "; ".join(errors), True


def _truncated(client: GraphClient) -> str:
    return " ".join(getattr(client, "truncated", []) or [])


# ───────────────────────── чтение спенда + страны ─────────────────────────

def _country_name(code: str) -> str:
    """Название страны, как пишет Reporting, если код известен; иначе сам код."""
    from src.analysis_agent.country_names import COUNTRY_CODES

    code = (code or "").strip().upper()
    for name, known in COUNTRY_CODES.items():
        if known == code:
            return name.title()
    return code


def _country_rows(client: GraphClient, act: str, date_from: str, date_to: str,
                  fallback_currency: str) -> list[dict]:
    """Строки `{country, spend, currency}` из `insights?breakdowns=country`.

    Неполный или нечитаемый список — отказ, как у RPA: половина стран выглядела
    бы целой.
    """
    before = len(getattr(client, "truncated", []) or [])
    rows = client.insights_range(act, date_from, date_to, breakdowns="country",
                                 fields="spend,account_currency", max_pages=3)
    # Только пометки этого чтения: страница, не взятая из-за usage или лимита, — «неполно».
    fresh = " ".join((getattr(client, "truncated", []) or [])[before:])
    if "level=account" in fresh:
        raise ApiReadError("The country list is partial (page limit reached); nothing was taken.")
    parsed = []
    for row in rows:
        code = str(row.get("country") or "").strip()
        if not code:
            raise ApiReadError("A row of the country report has no country; nothing was taken.")
        parsed.append({"country": _country_name(code), "spend": round(_num(row.get("spend")), 2),
                       "currency": str(row.get("account_currency") or fallback_currency)})
    parsed.sort(key=lambda r: -r["spend"])
    return parsed


def _split_needed(account: str, date_from: str, date_to: str, spend: float, currency: str) -> bool:
    """Нужна ли разбивка стран сейчас — тем же правилом, что у страницы (ACL-1282).

    Сбой вопроса — «нужна»: лишний вызов дешевле молча потерянной разбивки.
    """
    try:
        from src.analysis_agent import country_split
        from src.web import account_links

        countries = len({str(v).strip().casefold()
                         for v in account_links.values_for(account, "country") if str(v).strip()})
        why = country_split.why_split_is_needed(
            countries=countries, split=country_split.get_split(account, date_from, date_to),
            spend_finished_at=_as._now(), spend=spend, currency=currency)
        return bool(why)
    except Exception:  # noqa: BLE001
        return True


def _split_in_session(sess: _Session, out: "_as.SpendReading", acc: dict) -> None:
    """Разбивка стран в той же вкладке, что и спенд (ревью S1): второй загрузки нет."""
    from src.analysis_agent import country_split

    if not _split_needed(sess.account, out.date_from, out.date_to, out.spend or 0.0, out.currency):
        return
    split = country_split.CountrySplit(
        account=sess.account, date_from=out.date_from, date_to=out.date_to, source="api",
        status=out.status, status_text=out.status_text, started_at=_as._now())
    try:
        rows = _country_rows(sess.client, sess.act, out.date_from, out.date_to,
                             str(acc.get("currency") or out.currency))
        split.rows = rows
        split.state = "ok" if rows else "empty"
        split.how = f"graph api: insights breakdowns=country {out.date_from}..{out.date_to}"
    except Exception as exc:  # noqa: BLE001 — разбивка спенд не отменяет
        split.state, split.rows = "failed", []
        split.error, split.error_code = _failure(sess.account, exc)
        # Страница спросит страны отдельно: окно держим под это (ACL-1580).
        sess.keep_next = True
    # Какой спенд эта разбивка объясняет (ACL-1282).
    split.finished_at = split.spend_at = _as._now()
    split.spend, split.spend_currency = out.spend, out.currency
    try:
        country_split.save_split(split)
    except Exception:  # noqa: BLE001
        log.exception("Could not save the country split of %s", sess.account)


def ad_accounts_in_profile(account: str, act_hint: str = "") -> list[dict]:
    """ACL-3031: the ad accounts this account's own profile sees (/me/adaccounts inside the profile, its proxy).

    Reads only; `act_hint` is the cabinet Ads Manager opened in this profile, used when the map has no number yet.
    Returns [{"act": "act_<digits>", "name": ...}] in Meta's order. Errors are raised (ApiReadError / GraphStop)."""
    from src.fb_api.connection import user_started_action

    out: list[dict] = []
    with user_started_action(), _session(account, act_hint=act_hint) as sess:
        rows = sess.client.ad_accounts()
    for row in rows:
        digits = "".join(ch for ch in str(row.get("account_id") or row.get("id") or "") if ch.isdigit())
        if digits and all(o["act"] != "act_" + digits for o in out):
            out.append({"act": "act_" + digits, "name": str(row.get("name") or "")})
    return out


def read_via_api(account: str, date_from: str, date_to: str = "") -> "_as.SpendReading":
    """Спенд, состояние кабинета и дерево через Graph API. Тот же ответ, что у `read_via_rpa`."""
    date_to = date_to or date_from
    out = _as.SpendReading(account=account, date_from=date_from, date_to=date_to,
                           source="api", state="failed")
    started = time.monotonic()
    notes: dict = {}
    stop = ""
    try:
        with _session(account) as sess:
            try:
                acc = sess.client.account(sess.act)
                _check_account(acc, sess.act)
                out.status, out.status_text = map_status(acc.get("account_status"), acc.get("disable_reason"))
                spend, currency = _period_total(sess.client, sess.act, date_from, date_to,
                                                str(acc.get("currency") or ""))
                out.spend, out.currency = spend, display_currency(currency)
                from src.analysis_agent.bi_compare import currency_code

                out.currency_code = currency_code(currency)
                out.timezone = str(acc.get("timezone_name") or "").strip()
                out.day_boundary = "calendar_day"
                out.how = f"graph api: insights {date_from}..{date_to}"
                out.state = "ok"
                # Дерево — после принятого спенда; его отказ спенд не отменяет.
                try:
                    out.objects, out.objects_how, out.objects_error, reached = _tree(
                        sess.client, sess.act, date_from, date_to, currency)
                    out.objects_read = reached
                    if not reached:
                        out.objects_how = ""
                except Exception as exc:  # noqa: BLE001
                    out.objects_error = f"Campaign tree was not read: {_failure(account, exc)[0]}"
                    out.objects_read = False
                # Страны — в той же вкладке, если они сейчас нужны (ревью S1).
                if sess.client.stopped is None:
                    _split_in_session(sess, out, acc)
                if sess.client.stopped is not None:
                    stop = sess.client.stopped.kind
                    _report_stop(sess.client.stopped, account)
            finally:
                notes = sess.notes
    except Exception as exc:  # noqa: BLE001 — чтение не должно ронять сервер
        if out.state != "ok":
            out.state = "failed"
            out.error, out.error_code = _failure(account, exc)
        if isinstance(exc, GraphStop):
            stop = exc.kind
            _report_stop(exc, account)
        if out.state == "ok":                       # спенд уже прочитан
            out.objects_error = out.objects_error or _failure(account, exc)[0]
    if out.state == "ok" and not out.objects_read and not out.objects_error:
        out.objects_error = "Campaign tree was not read"
    _telemetry("spend", account, out.state == "ok", time.monotonic() - started, notes,
               error=out.error, stop=stop)
    return out


# ───────────────────────── разбивка по странам, отдельно ─────────────────────────

def _split_lease_error(exc, account, date_from, date_to=""):
    from src.analysis_agent import country_split

    return country_split._lease_error(exc, account, date_from, date_to)  # noqa: SLF001


@_as.serialized_browser(key=_as._profile_key, reading=True, on_lease_error=_split_lease_error)
def read_country_split_via_api(account: str, date_from: str, date_to: str = ""):
    """Разбивка спенда по странам через `insights?breakdowns=country`.

    Отдельный путь: страница просит его, когда разбивка нужна, а в спенде она
    не прочиталась. Окно, оставленное спенд-чтением на `CLOSE_GRACE_S`,
    подхватывается (`_take_over_pending`), второй загрузки профиля нет.
    """
    from src.analysis_agent import country_split

    date_to = date_to or date_from
    out = country_split.CountrySplit(account=account, date_from=date_from, date_to=date_to,
                                     source="api")
    started = time.monotonic()
    notes: dict = {}
    stop = ""
    try:
        with _session(account) as sess:
            try:
                acc = sess.client.account(sess.act)
                _check_account(acc, sess.act)
                out.status, out.status_text = map_status(acc.get("account_status"), acc.get("disable_reason"))
                out.rows = _country_rows(sess.client, sess.act, date_from, date_to,
                                         str(acc.get("currency") or ""))
                out.state = "ok" if out.rows else "empty"
                out.how = f"graph api: insights breakdowns=country {date_from}..{date_to}"
            finally:
                notes = sess.notes
    except Exception as exc:  # noqa: BLE001
        out.state, out.rows = "failed", []
        out.error, out.error_code = _failure(account, exc)
        if isinstance(exc, GraphStop):
            stop = exc.kind
            _report_stop(exc, account)
    _telemetry("countries", account, out.state != "failed", time.monotonic() - started, notes,
               error=out.error, stop=stop)
    return out


# ───────────────────────── выключить кампанию по id (ACL-1945) ─────────────────────────
#
# Под `ACL_FB_BACKEND=api` выключение идёт не кликом по тумблеру в Ads Manager, а
# `POST /<id>` со `status=PAUSED` из своей вкладки профиля, потом чтение обратно.
# id известен всегда (дерево, прочитанное через API, даёт его каждой строке), поэтому
# одноимённые кампании различимы и разметка страницы Meta ни при чём.
#
# **Только выключение** (решение владельца 12.09): ACTIVE отсюда не ставится.
# Политика записи (`write_policy.check_object_update`) пускает только `/<id>` с одним
# полем; сам этот путь шлёт ровно `status=PAUSED` и больше ничего.

#: Отказ, пока в этом же профиле идёт сборка кампаний (тот же текст, что у ACL-1379).
PROFILE_BUSY_ERROR = "The robot is building campaigns in this profile — wait for it to finish."

#: Вызовов на одно выключение: чтение, запись, чтение обратно + запас на пересъёмку токена.
TURN_OFF_API_CALLS = 8
#: Пауза перед сверкой записи, на которую Meta не ответила: запрос мог ещё лететь.
TURN_OFF_RECONCILE_PAUSE_S = 4.0
#: `effective_status`, при котором PAUSED у самого объекта доставкой не подтверждён.
_STILL_RUNNING = {"ACTIVE", "WITH_ISSUES"}


def _api_result(account: str, level: str, object_id: str, expected_name: str,
                requester: str) -> "_as.TurnOffResult":
    return _as.TurnOffResult(account=account, level=level, object_id=str(object_id),
                             name=expected_name, at=_as._now(), requester=requester,
                             route="api", matched_by="id")


def _delivery_word(effective: str) -> str:
    return _DELIVERY.get(effective, effective.replace("_", " ").capitalize())


def _turn_off_in_session(out: "_as.TurnOffResult", sess: "_Session", parent_id: str,
                         expected_name: str, wrote: list) -> None:
    """Прочитать → записать PAUSED → прочитать обратно. Итог — в `out`.

    `wrote[0]` становится True до POST: после этого любой обрыв — `unconfirmed`,
    а не `failed` (объект мог и выключиться).
    """
    from src.fb_api import commands as _cmd

    client, level, oid = sess.client, out.level, out.object_id
    if not getattr(client, "allow_writes", False):
        out.error = "This session cannot write; nothing was changed."
        return
    client.reset_budget(TURN_OFF_API_CALLS)
    try:
        snap = _cmd.read_object(client, sess.act, level, oid)
    except _cmd.CommandRefused as exc:
        out.error = f"{exc} Nothing was changed."
        return
    except GraphStop:
        raise
    except GraphError as exc:
        out.error = f"Meta could not read this {level} (Graph error {exc.code}); nothing was changed."
        return
    if level == "campaign":
        # Поля чтения кампании есть и у группы объявлений: id группы прошёл бы как
        # кампания. `objective` бывает только у кампании.
        try:
            kind = client.get(f"/{oid}", {"fields": "objective"})
        except GraphStop:
            raise
        except GraphError as exc:
            out.error = f"Meta could not confirm this is a campaign (Graph error {exc.code}); nothing was changed."
            return
        if not str((kind or {}).get("objective") or "").strip():
            out.error = "Meta does not confirm that this id is a campaign; nothing was touched."
            return
    out.name = snap["name"]
    if expected_name and _as.clean_object_name(expected_name)[:160] != _as.clean_object_name(snap["name"])[:160]:
        out.error = (f"Meta shows \"{snap['name']}\" under this id, but the dashboard showed "
                     f"\"{expected_name}\"; nothing was touched. Read the account again.")
        return
    if level == "ad":
        # Объявление — только после того, как кампания-родитель подтверждена самим API.
        camp = next((p for p in snap["parents"] if p["level"] == "campaign"), None)
        if camp is None or camp["id"] != parent_id:
            out.error = ("Meta does not confirm that this ad belongs to the campaign shown; "
                         "nothing was touched. Read the account again.")
            return
    status = snap["status"]
    if status == "PAUSED":
        out.state = "already_off"
        out.delivery = _delivery_word(snap["effective_status"])
        out.how = "graph api: status is already PAUSED; nothing was sent"
        return
    if status != "ACTIVE":
        out.error = f"Status {status or 'unknown'} cannot be changed here; nothing was touched."
        return

    path = f"/{oid}"
    unknown = False
    wrote[0] = True
    try:
        client.post(path, {"status": "PAUSED"})
    except WriteUnknown:
        unknown = True
    except GraphStop:
        # Не ответила вкладка или Meta остановила нас: запись могла уйти только если
        # стоп пришёл после отправки, а `post` в этом случае бросает `WriteUnknown`.
        wrote[0] = False
        raise
    except GraphError as exc:
        wrote[0] = False                 # Meta ответила отказом: записи нет
        out.error = f"Meta refused: {exc}"[:240]
        return
    except (WritesBlocked, ValueError) as exc:
        wrote[0] = False                 # к Meta ничего не ушло
        out.error = f"Not sent: {exc}"[:240]
        return
    if unknown:
        time.sleep(TURN_OFF_RECONCILE_PAUSE_S)
    try:
        back = _cmd.read_object(client, sess.act, level, oid)
    except (GraphStop, GraphError, _cmd.CommandRefused) as exc:
        out.state = "unconfirmed"
        out.error = f"The change was sent but could not be read back: {exc}"[:300]
        return
    effective = back["effective_status"]
    out.delivery = _delivery_word(effective)
    if back["status"] == "PAUSED" and effective not in _STILL_RUNNING:
        if unknown:
            client.reconciled(path)
        out.state = "off"
        out.how = f"graph api: POST status=PAUSED, read back status=PAUSED effective={effective or '?'}"
    elif back["status"] == "PAUSED":
        out.state = "unconfirmed"
        out.error = (f"Meta saved PAUSED but still reports delivery {effective}; "
                     "read the account again to confirm.")
    elif unknown:
        out.state = "unconfirmed"
        out.error = "No answer from Meta and the read-back still shows it on; it may yet apply. Not retried."
    else:
        out.error = f"Meta accepted the change but the read-back shows status {back['status'] or 'unknown'}."


def _record_api_turn_off(out: "_as.TurnOffResult") -> "_as.TurnOffResult":
    if out.state in ("off", "already_off"):
        try:
            _as._mark_object_off(out.account, out.object_id, out.delivery)
        except Exception:
            pass
    _as._record_turn_off(out)
    return out


@_as.serialized_browser(key=_as._profile_key)
def _turn_off_locked(account: str, level: str, object_id: str, *, parent_id: str,
                     expected_name: str, requester: str, profile_busy=None) -> "_as.TurnOffResult":
    out = _api_result(account, level, object_id, expected_name, requester)
    # Под замком профиля спрашиваем ещё раз: публикация могла встать в очередь после
    # проверки маршрута. Не смогли спросить — считаем занятым.
    busy = False
    if profile_busy is not None:
        try:
            busy = bool(profile_busy(_as._profile_key(account)))
        except Exception:
            busy = True
    if busy:
        out.error = PROFILE_BUSY_ERROR
        return _record_api_turn_off(out)
    wrote = [False]
    try:
        # Читатель браузера: обновление программы видит запись в полёте (как у команд ACL-1800).
        # ACL-2652: the shut-off is a person's write: it may pass a code-31 hold, only after the busy check above.
        with _blocks.person_edit(), browser_operation.reading(), _session(account, commands=True) as sess:
            _turn_off_in_session(out, sess, parent_id, expected_name, wrote)
    except Exception as exc:  # noqa: BLE001 — любой исход оставляет след в журнале
        if out.state not in ("off", "already_off"):
            out.state = "unconfirmed" if wrote[0] else "failed"
            known = isinstance(exc, (GraphStop, ApiReadError, GraphError))
            out.error = (_failure(account, exc)[0] if known
                         else f"{type(exc).__name__}: {_tm.scrub(str(exc))}")[:300]
            if wrote[0]:
                out.error += " The change may have been applied; check Ads Manager. Nothing was retried."
        if isinstance(exc, GraphStop):
            _report_stop(exc, account)
    return _record_api_turn_off(out)


def turn_off(account: str, level: str, object_id: str, *, parent_id: str = "",
             expected_name: str = "", requester: str = "",
             profile_busy=None) -> "_as.TurnOffResult":
    """Выключить кампанию (или объявление) через Graph API по id и записать, что вышло.

    Отказы до записи — `failed`, и к Meta в них ничего не ушло. Журнал —
    `turn_off_log.jsonl`, запись с `route: api`, `matched_by: id`.
    """
    from src.fb_api import commands as _cmd

    who = (requester or "").strip()
    level, oid, parent = (level or "").strip(), str(object_id or "").strip(), str(parent_id or "").strip()
    out = _api_result(account, level, oid, expected_name, who)
    if level not in ("campaign", "ad"):
        out.error = f"only a campaign or an ad can be turned off, not {level!r}"
    elif not _cmd._ID_RE.fullmatch(oid):
        out.error = "object id must be a numeric Meta object id"
    elif level == "ad" and not _cmd._ID_RE.fullmatch(parent):
        out.error = "turning off an ad requires its campaign"
    if out.error:
        return _record_api_turn_off(out)
    from src.fb_api.connection import user_started_action

    # ACL-2272: the person pressed the shut-off button, so this action may bring up a closed profile.
    # ACL-2668: it is the person's own campaign change, so it probes a held profile like Retry.
    with user_started_action(), _blocks.problem_action("command"):
        return _turn_off_locked(account, level, oid, parent_id=parent, expected_name=expected_name,
                                requester=who, profile_busy=profile_busy)

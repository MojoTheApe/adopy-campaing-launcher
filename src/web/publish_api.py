"""«Publish selected» через Graph API в профиле — кампании на паузе (ACL-1761).

ACL-3398: создание кампаний выполняет только Graph API; устаревший
`ACL_FB_BACKEND=rpa` не разрешает создание. `publish_jobs._run_job_inner`
зовёт `ApiPublisher`: тот же черновик билдера (`slots_to_campaign_drafts` →
`enrich_campaign_drafts`), та же очередь мест по памяти и замок профиля (их
берёт `_run_job_inner` до вызова), тот же вид итогов задания.

Решение владельца: всё создаётся в статусе PAUSED; включает только человек.

Жизнь профиля — как у чтений ACL-1760 и у робота (ACL-1444):
* работающий профиль цепляем по его локальному порту отладки, окно руками —
  отказ `open_by_hand`, ничего не останавливаем;
* закрытый поднимаем через MLX (место по памяти уже держит задание);
* в конце закрываем мягко ТОЛЬКО профиль, который подняло это задание, и
  только если всё чисто и на профиль не ждёт другое задание; иначе окно
  остаётся (место держится до «Close profile», как у робота).

Токен сессии остаётся во вкладке; сюда приходят только JSON-ответы.
"""
from __future__ import annotations

import contextlib
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable

from src.fb_api import targeting_resolver as _tr_cap
from src.fb_api import plain_errors as _plain
from src.fb_api import stop_reason as _stop_reason
from src.fb_api import operation_journal as _oj
from src.fb_api import telemetry as _tm
from src.fb_api.creator import (
    resolve_page,
    AccountFacts,
    CampaignCreator,
    Outcome,
    PlanError,
    TargetingResolver,
    plan_from_draft,
    preflight_account,
)
from src.web.api_build_progress import BuildCounter
from src.fb_api.graph import AuthRequired, CallBudget, GraphClient, GraphError, GraphStop, normalize_act
from src.fb_api.graph import LoggedOut as _LoggedOut

log = logging.getLogger(__name__)

BACKEND_ENV = "ACL_FB_BACKEND"
MIN_INTERVAL_ENV = "ACL_FB_API_MIN_INTERVAL_S"
#: Своего потолка вызовов Graph на кампанию нет (решение владельца 16.11, ACL-2668: «надо безлимитно»):
#: ни отказа заранее («split it»), ни остановки на полпути. Лимиты Meta - состояние аккаунта (охлаждение).
#: Потолок на предпроверку кабинета (один раз на задание).
PREFLIGHT_MAX_CALLS = 12
READY_TIMEOUT_S = 90.0
PROFILE_CLOSED_NOTICE = "Closed the profile — all campaigns are created and paused"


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


def blocks_run(outcome: Any, client: Any) -> bool:
    """An unknown write result blocks the next campaigns of the run, unless it stayed unknown after the one re-send
    (owner rule 12.11, ACL-2748): that stops only its own campaign. A write nobody reconciled always blocks."""
    return ((outcome.stop_kind == "unknown" and not getattr(outcome, "run_continues", False))
            or client.unreconciled is not None)


def journal_enabled() -> bool:
    """ACL-1856: durable operation journal; `ACL_OPERATION_JOURNAL=0` turns it off."""
    return os.environ.get("ACL_OPERATION_JOURNAL", "1").strip().lower() not in ("0", "false", "off", "no")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# Точки подмены в тестах.
def _resolve_entry(account_label: str):
    from config.paths import get_ad_account_map_path
    from src.meta_campaign_agent.ad_account_map import load_ad_account_map, resolve_account_entry

    return resolve_account_entry(load_ad_account_map(get_ad_account_map_path()), account_label)


def _account_map_conflict(account_label: str) -> tuple[str, str]:
    """ACL-3075: ("", "") | ("warning", text) | ("error", text) for the account's map rows (two names)."""
    from config.paths import get_ad_account_map_path
    from src.meta_campaign_agent.ad_account_map import identity_verdict, load_ad_account_map

    try:
        return identity_verdict(load_ad_account_map(get_ad_account_map_path()), account_label)
    except Exception:  # noqa: BLE001 - an unreadable map is reported by the read itself
        return "", ""


def _conflict_answer(account_label: str, conflict: str) -> dict[str, Any]:
    """Ambiguous account (no own row, two rows): not ready for this account only; nothing is read."""
    return {"account": account_label, "results": [], "dry_run": True, "error": conflict, "error_kind": "account",
            "account_audit": {"rule": "account_identity", "status": "error", "detail": conflict, "ads": []},
            "connection_code": ""}


def _with_identity(rows: list[dict[str, Any]], identity: tuple[str, str]) -> list[dict[str, Any]]:
    """A warning on the `account_identity` row of every checked campaign (fresh and cached rows); copies."""
    status, detail = identity
    if status != "warning":
        return rows
    out = []
    for row in rows:
        if isinstance(row.get("audit"), list):
            row = {**row, "audit": [v for v in row["audit"] if v.get("rule") != "account_identity"]
                   + [{"rule": "account_identity", "status": "warning", "detail": detail, "ads": []}]}
        out.append(row)
    return out


def _open_profile(profile_id: str, folder_id: str, instance: str):
    from src.fb_api import profile as _fb_profile

    return _fb_profile.open_profile(profile_id, folder_id, instance)


def _open_tab(cdp_url: str):
    from src.fb_api.cdp import PageTab

    return PageTab.open(cdp_url)


def _make_graph(tab, act: str, *, writes: bool = True):
    from src.fb_api.token_capture import InPageGraph

    if not writes:
        # Пробный запуск: обычные записи закрыты. Отдельный account-bound
        # validate-only creative может подтвердить Page, не создавая объектов.
        return InPageGraph(tab)
    return InPageGraph(tab, allow_writes=True, write_act=act)


def _stop_profile(entry, account_label: str) -> None:
    from src.fb_ads_rpa import browser as rpa_browser

    rpa_browser.stop_profile_on_request(entry, account_label)


def _keep_profiles_open() -> bool:
    try:
        from src.fb_ads_rpa.rpa_publisher import keep_profiles_open

        return keep_profiles_open()
    except Exception:
        return True


def _cooldown(account_label: str) -> tuple[float, str]:
    """Общее с чтениями охлаждение профиля после лимита/checkpoint (ACL-1760)."""
    try:
        from src.analysis_agent import account_spend as _as
        from src.analysis_agent import account_spend_api as _api

        return _api._cooldown_state(_as._profile_key(account_label))
    except Exception:
        return 0.0, ""


def _frozen_api(account_label: str):
    """(module, key) of the shared cooldown, or (None, "") when it cannot be resolved."""
    try:
        from src.analysis_agent import account_spend as _as
        from src.analysis_agent import account_spend_api as _api

        return _api, _as._profile_key(account_label)
    except Exception:
        return None, ""


def _release_frozen_tab_cooldown(account_label: str) -> None:
    _api, key = _frozen_api(account_label)
    if _api is not None:
        _api.release_frozen_tab_cooldown(key)


def _note_tab_recovered(account_label: str) -> None:
    _api, key = _frozen_api(account_label)
    if _api is not None:
        _api.note_tab_recovered(key)


def _start_cooldown(account_label: str, stop: GraphStop) -> None:
    try:
        from src.analysis_agent import account_spend as _as
        from src.analysis_agent import account_spend_api as _api

        _api._start_cooldown(_as._profile_key(account_label), stop, account_label)
    except Exception:
        pass


def _record(step: str, ok: bool | None, campaign: str = "", diag: dict | None = None,
            duration_s: float | None = None) -> None:
    try:
        from src.fb_ads_rpa import run_telemetry as _rt

        _rt.record(step, ok, campaign=campaign, duration_s=duration_s,
                   diag={"source": "api", **_tm.scrub_value(diag or {})})
    except Exception:
        pass


def build_drafts(slots: list[dict[str, Any]], *, account_label: str, country: str) -> list[Any]:
    """Тот же черновик, что у RPA (`RpaPublisher.build_drafts` без браузера)."""
    from src.fb_ads_rpa.build_draft import slots_to_campaign_drafts
    from src.fb_ads_rpa.enrich_draft import enrich_campaign_drafts

    drafts = slots_to_campaign_drafts(slots, account_label=account_label, country=country, activate=False)
    return enrich_campaign_drafts(drafts, account_label=account_label, preview_mode=False)


def _blocks_action() -> str:
    from src.fb_api import account_blocks

    return account_blocks.current_action()


class ApiPublishError(RuntimeError):
    """Отказ всего задания (профиль, страница, кабинет) с текстом человеку."""

    def __init__(self, message: str, code: str = "", *, key: str = "", stage: str = ""):
        super().__init__(_tm.scrub(message))
        self.code = code
        #: ACL-2392: the phase in plain words ("while opening the Multilogin profile").
        self.stage = stage
        #: ACL-2392: key of `plain_errors.TABLE` when the raise site knows the class.
        self.key = key


#: ACL-2283: pause before the sample taken after a failed start (the load often drops right after it).
POST_FAILURE_SAMPLE_S = 3.0


class LoadRequeue(ApiPublishError):
    """ACL-2283: the profile did not start because the machine is loaded; nothing was sent to Meta.

    The job goes back to the queue and starts again when the load clears (no attempt limit). `snapshot`
    is the local CPU / memory reading that made the decision.
    """

    def __init__(self, message: str, code: str, snapshot: dict[str, Any]):
        super().__init__(message, code=code)
        self.snapshot = dict(snapshot)


def _published_as(outcome: Outcome) -> str:
    """ACL-1902: имя в Meta, только если оно не совпадает с именем из билдера (иначе пусто)."""
    chosen = str(outcome.published_as or "")
    return chosen if chosen and chosen != outcome.campaign_name else ""


def _failure_dict(failure: Any, raw_error: str = "") -> dict | None:
    """`Failure.as_dict()` plus the raw stop text under `details.error_text` (scrubbed), so the event log keeps it."""
    if not failure:
        return None
    out = failure.as_dict()
    if raw_error:
        out["details"] = {**out["details"], "error_text": _tm.scrub(str(raw_error))}
    return out


def dry_run_result(outcome: Outcome) -> dict[str, Any]:
    """Итог пробного запуска: план и предпроверка, ничего не создано (ревью M3)."""
    ok = not outcome.error
    failure = outcome.failure if outcome.error else None
    return {
        "campaign_name": outcome.campaign_name, "published_as": _published_as(outcome),
        "name_reason": dict(outcome.name_reason),
        "backend": "api", "dry_run": True, "status": "",
        "success": ok, "publishable": False,
        "warnings": list(outcome.warnings) + (["Dry run: nothing was created"] if ok else []),
        "blocking_failures": [], "problems": list(outcome.problems), "run_id": None, "campaign_id": None,
        "adset_id": None, "creative_id": None, "ad_id": None, "ad_ids": [],
        "error": ((failure.text() if failure else "") or outcome.error) or None,
        "failure": _failure_dict(failure, outcome.error),
        # ACL-3042: who refused the plan (Meta's Graph answer or ACL's own stop); None when it passed.
        "refusal": _plain.refusal(outcome.stop_kind, outcome.failure) if outcome.error else None,
        "steps_completed": list(outcome.steps), "screenshots": [],
        "readback": {}, "plan": outcome.plan, "created": {}, "reused": {}, "ts": _now_iso(),
        # ACL-1819: вердикты серверных правил pre-flight audit (пусто, если аудит не шёл).
        "audit": list(outcome.audit),
        # ACL-1771: термины таргетинга (найдены / ждут подтверждения) и кэш подтверждённых.
        "targeting": list(outcome.targeting),
        # ACL-3044: прошедший старт сдвинут (заметка в warnings); такую строку кэш вердиктов не хранит.
        "start_moved": bool(outcome.start_moved),
    }


def result_dict(outcome: Outcome, *, error: str = "", not_started: bool = False) -> dict[str, Any]:
    """Итог кампании в виде, который рисует панель задания (как `to_job_dict`)."""
    created = bool(outcome.campaign_id)
    # ACL-2392: the panel gets the plain line; the raw text goes to `failure.details`.
    failure = None if error else outcome.failure
    error = error or (failure.text() if failure else "") or outcome.error
    mismatches = outcome.mismatches
    mismatch_lines = [f"readback mismatch: {m['object']} {m['field']} — expected {m['expected']!r}, "
                      f"got {'Not read' if m.get('not_read') else repr(m['actual'])}" for m in mismatches]
    blocking = [_plain.readback_line(mismatches)] if mismatches else []
    if created and error:
        blocking.append("not finished: " + error)
    if mismatch_lines:
        readback_failure = _plain.Failure("readback", _plain.readback_line(mismatches), severity="blocking",
                                          details=_tm.scrub_value({"readback_mismatches": mismatch_lines}))
        failure = failure or readback_failure
        failure.details.setdefault("readback_mismatches", readback_failure.details["readback_mismatches"])
    readback_ok = bool(outcome.readback) and outcome.readback.get("ok") is True
    success = created and not error
    return {
        "campaign_name": outcome.campaign_name,
        "published_as": _published_as(outcome),
        "backend": "api",
        "status": "PAUSED" if created else "",
        "success": success,
        "publishable": success and readback_ok and not blocking and not outcome.manual_required,
        "manual_required": list(outcome.manual_required),
        "warnings": list(outcome.warnings),
        "blocking_failures": blocking,
        # ACL-1805: отказы Meta и правил - списком ACL-1437 (причина и что делать).
        "problems": list(outcome.problems),
        "run_id": None,
        "campaign_id": outcome.campaign_id or None,
        "adset_id": outcome.adset_ids[0] if outcome.adset_ids else None,
        # ACL-1768: все наборы кампании (adset_id - первый, как всегда).
        "adset_ids": list(outcome.adset_ids),
        "creative_id": outcome.creative_ids[0] if outcome.creative_ids else None,
        "creative_ids": list(outcome.creative_ids),
        "ad_id": outcome.ad_ids[0] if outcome.ad_ids else None,
        "ad_ids": list(outcome.ad_ids),
        "error": error or None,
        #: ACL-2392: key / short / next / left / details of the failure; the raw text lives only in `details`.
        "failure": _failure_dict(failure, outcome.error),
        #: ACL-2299: the campaign was never begun (an earlier stop) - the panel shows it as waiting, not failed.
        "not_started": bool(not_started),
        "steps_completed": list(outcome.steps),
        "screenshots": [],
        "readback": outcome.readback,
        "created": {k: (len(v) if isinstance(v, list) else 1) for k, v in outcome.created.items()},
        "reused": {k: (len(v) if isinstance(v, list) else 1) for k, v in outcome.reused.items()},
        "ts": _now_iso(),
        #: ACL-1856: durable progress (stages, partial ids, plain next action); None when not recorded.
        "operation": outcome.operation or None,
    }


class ApiPublisher:
    """Создатель кампаний задания: профиль → своя вкладка → Graph с записью."""

    def __init__(self, *, progress: Callable[[str], None] = lambda _s: None, dry_run: bool = False):
        #: Пробный запуск: клиент и помощник без права записи, только план.
        self.dry_run = bool(dry_run)
        #: Результат прошлой записи неизвестен и не сверен — дальше не пишем (M4).
        self.blocked = ""
        #: ACL-3130: host of a link Meta refused as blocked content -> the first campaign that hit it. Later
        #: campaigns of this job with the same host are not started (one publisher per job and account).
        self.blocked_link_hosts: dict[str, str] = {}
        #: ACL-2668: ключ профиля на паузе, который это нажатие человека проверяет (пусто — пауза не проверяется).
        self._probe_key = ""
        #: Точка подмены в тестах (паузы опроса видео и сверки).
        self.sleep: Callable[[float], None] = time.sleep
        self.cancel_event = threading.Event()
        self.progress = progress
        #: ACL-1992: счёт созданных объектов кампании для процента сборки;
        #: задание подставляет свой приёмник после создания.
        self.units: Callable[[str, dict], None] = lambda _n, _u: None
        self._tab = None
        #: ACL-1812: аренда тёплой вкладки профиля (вместо своей вкладки).
        self._lease: Any = None
        self._client: GraphClient | None = None
        self._facts: AccountFacts | None = None
        self._resolver: TargetingResolver | None = None
        self._entry = None
        self._session_profile_id = ""
        self._opened = None
        #: ACL-2113: окно открыто прошлым заданием и оставлено (мы его взяли без перезапуска) —
        #: для решений «закрыть/держать» оно наше, как поднятое этим заданием.
        self.inherited_profile = False
        self.account_label = ""
        self.act = ""
        self.stop: GraphStop | None = None
        #: ACL-2250: квитанции имён кампаний, дошедших до конца сверки; удаляются в конце задания (`finish_name_records`).
        self._finished_receipts: list[tuple[str, str]] = []
        #: ACL-2283: local load reading taken right before the profile start (None - unknown).
        self._load_before: dict[str, Any] | None = None
        #: ACL-2353: снимок ревью (имя кампании -> отпечаток, Page, пиксель); None - задание без ревью.
        self.reviewed: dict[str, Any] | None = None
        #: ACL-3532: актив и карточка билдера по имени кампании - для записи о публикации.
        self.assets: dict[str, str] = {}
        self.builder_forms: dict[str, dict] = {}
        #: ACL-2787: (кабинет, Страница), для которых «Use Facebook Page» уже пробовали в этом прогоне (все объявления).
        self.ig_pressed: set[tuple[str, str]] = set()
        #: ACL-2593: the job will upload a form-background picture: its work lease runs on the Ads Manager tab.
        self.needs_form_photo = False
        #: ACL-2593: why the lease left the light mode (telemetry `fallback_reason`); "" - it did not.
        self.light_fallback_reason = ""

    def plan_form_photo(self, drafts: list[Any], account_label: str = "") -> bool:
        """ACL-2593: decide BEFORE the lease starts whether this job has to upload a form background.

        ACL-2596: an "Automatic" Page is resolved from the Page list already stored on this computer (no reads).
        """
        try:
            label = account_label or self.account_label
            self.needs_form_photo = drafts_need_form_photo(drafts, auto_page=lambda: _stored_automatic_page(label))
        except Exception:  # noqa: BLE001 - unknown = the safe side (Ads Manager mode)
            self.needs_form_photo = True
        return self.needs_form_photo

    # -- совместимость с `publish_jobs` (как у RpaPublisher)
    def cancel(self) -> None:
        self.cancel_event.set()

    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    @property
    def started_profile(self) -> bool:
        """Профиль поднят самим заданием (не пользователем) — ACL-1784."""
        return bool(getattr(self._opened, "started_now", False)) or bool(self.inherited_profile)

    @property
    def writes(self) -> int:
        """Сколько записей ушло в Meta за задание, включая с неизвестным итогом (ACL-1784)."""
        now = int(getattr(self._client, "writes", 0) or 0) if self._client is not None else 0
        return self._writes_base + now

    #: ACL-2345: this job already took its one automatic resume (the final campaign row says so).
    auto_resumed = False
    #: ACL-1856: the page's submit key (set by publish_jobs); bound to the plan revision per campaign.
    request_id = ""
    #: ACL-1856: position of each draft in its submit (`id(draft)` -> index); set by the job, else first-seen order.
    draft_slots: dict | None = None

    #: ACL-2299: writes of clients replaced by a fresh tab earlier in the same job (the count never goes down).
    _writes_base = 0

    def frozen_before_write(self, writes_before: int) -> bool:
        """ACL-2299 (B2): the tab outlasted the patient wait (busy machine) and NOTHING was written for the
        campaign that just ran, nor is any earlier write unreconciled: it is safe to replace the tab (ACL-2262)
        and, if that fails too, to put the remaining campaigns back in the queue."""
        stop = self.stop
        load = getattr(stop, "tab_load", None)
        return bool(isinstance(stop, _PageUnresponsive) and isinstance(load, dict) and load.get("waited_patiently")
                    and self.writes == writes_before and not self.blocked
                    and (self._client is None or self._client.unreconciled is None))

    def drop_frozen_tab(self, *, clear_pause: bool = False) -> dict[str, Any]:
        """ACL-2299 (B2): release the frozen tab (the warm lease drops it) so the next `open` brings a fresh one.

        Returns the readings of the stop. `clear_pause` also lifts the frozen-tab pause: only for a job that
        waits in the queue (its own backoff paces the next start), never for a plain stop.
        """
        load = _tab_load(self.stop)
        if self._client is not None:
            self._writes_base += int(getattr(self._client, "writes", 0) or 0)
            self._client = None
        self.close()
        self.stop = None
        if clear_pause:
            _api, key = _frozen_api(self.account_label)
            if _api is not None:
                _api.clear_frozen_tab_cooldown(key)
        return load

    #: ACL-2345: stops that an automatic resume may follow (the tab died; the account itself is fine).
    RESUMABLE_STOPS = ("page_unresponsive", "page_failed")

    def auto_resume_refusal(self, writes_before: int, res: dict[str, Any] | None = None) -> str:
        """ACL-2345: "" when the stop that just came up may be followed by ONE automatic resume, else why not.

        Only a tab stop (`page_unresponsive` / `page_failed`) with a reconciled state resumes: no unknown write,
        no readback mismatch on what was written, no owner Stop. A `page_failed` also needs proof that no write
        was in flight when the tab died - nothing was sent for the campaign that just ran; otherwise it counts
        as unknown. Nothing is ever resent: the rerun reuses what exists (the reuse-by-tag path).
        """
        stop = self.stop
        kind = str(getattr(stop, "kind", "") or "")
        if self.cancelled():
            return "owner_stop"
        if kind not in self.RESUMABLE_STOPS:
            return f"stop_{kind or 'none'}"
        if self.blocked or (self._client is not None and self._client.unreconciled is not None):
            return "write_unknown"
        if any(_plain.READBACK_MARK in str(x) for x in ((res or {}).get("blocking_failures") or [])):
            return "mismatches"
        if kind == "page_failed" and self.writes != writes_before:
            return "write_may_be_in_flight"
        return ""

    def build_drafts(self, slots, *, account_label: str, country: str, **_ignored) -> list[Any]:
        return build_drafts(slots, account_label=account_label, country=country)

    # -- открыть
    def open(self, account_label: str) -> None:
        """Профиль, вкладка, токен, предпроверка кабинета. Ни одной записи."""
        self.account_label = account_label
        self._load_before = None        # ACL-2283: a sample from an earlier attempt must not count
        entry = _resolve_entry(account_label)
        from src.web import operational_auth

        operational_auth.verify_entry(entry, account_label)
        if entry is None:
            raise ApiPublishError(f"{account_label} is not in the account map", stage="while looking up the account")
        try:
            self.act = normalize_act(str(getattr(entry, "ad_account_id", "") or ""))
        except ValueError as exc:
            raise ApiPublishError(f"{account_label}: {exc}", stage="while looking up the account") from exc
        profile_id = (getattr(entry, "profile_id", "") or "").strip()
        if not profile_id:
            raise ApiPublishError(f"{account_label} has no profile_id in the account map")
        self._auth_probe = False
        try:
            # ACL-2595/2652: pressing Publish after the owner finished the Meta check passes that one hold (code 31)
            # and makes the account check. The hold file is cleared only once Meta has answered it without a stop
            # (`_finish_open`); a pending check sets it again, and a failure before any call leaves it in place.
            from src.analysis_agent import account_spend as _as_
            from src.fb_api import account_blocks as _b_

            self._auth_probe = _b_.is_auth_hold(_as_._profile_key(account_label))
        except Exception:  # noqa: BLE001 - never breaks the open
            log.debug("auth hold check failed", exc_info=True)
        # ACL-2847: a person-started action (Check plan, Publish) reaches an already open profile: its tabs are read
        # once from the local debugging port, so a profile that fell to the login page is held before the refusal below.
        try:
            from src.web import warm_api as _warm_api_

            _warm_api_.note_tab_lock(account_label, action=_blocks_action())
        except Exception:  # noqa: BLE001 - a failed look is only "not detected"
            log.debug("tab look before the open failed", exc_info=True)
        left, why = _cooldown(account_label)
        from src.fb_api import account_blocks as _blocks

        key = _frozen_api(account_label)[1]
        # ACL-2668: Publish and Check plan are the person's own press: a held profile is probed like Retry
        # (`_finish_open` lifts the hold on a healthy page; a stop on the page sets it again with its reason).
        # ACL-2847: a tab that is on the login/checkpoint page right now was just looked at: that is the probe's answer.
        self._probe_key = key if left == float("inf") and _blocks.buyer_started() and not _blocks.lock_seen_now(key) else ""
        # ACL-2091: a held profile (checkpoint, login page, policy block, frozen tab after its one replacement)
        # is explained by the one owner of that state.
        # ACL-2668 (decision 7): a timed pause after a Meta stop (rate limit, frozen tab) no longer refuses Publish /
        # Check plan: the person pressed, the action goes. The pause holds background reads only.
        # ACL-2652: only a bare hold is passed; a held frozen tab is about the tab, not the account: Publish / Check plan
        # opens a fresh tab itself and the hold ends in `_note_tab_recovered` once the page answers; a page that is still
        # frozen sets it again (code page_unresponsive).
        frozen_probe = left == float("inf") and why == "page_unresponsive"
        blocked = None if (self._probe_key or self._auth_probe or frozen_probe) and left == float("inf") else _blocks.refusal(
            key, account_label, "publish")
        if blocked:
            raise ApiPublishError(blocked[0], code=blocked[1])

        def frozen_error() -> ApiPublishError:
            # Built only when it is raised: building it explains (and logs) a refusal that never happens.
            return ApiPublishError(
                (_blocks.refusal(key, account_label, "publish", timed=(max(left, 1.0), "page_unresponsive")) or
                 (f"{account_label}: the Ads Manager tab stopped answering. Nothing was created.",))[0],
                code="page_unresponsive")

        self._entry = entry
        self._session_profile_id = profile_id
        from src.fb_api import profile as _fb_profile

        operational_auth.verify_entry(entry, account_label)
        from src.web import web_child

        if not web_child.is_web_child() and self._open_warm(account_label, profile_id):
            return
        if frozen_probe:
            raise frozen_error()      # not the warm path: nothing replaces the hung tab, the hold stands
        self._load_before = self._load_now()
        from src.fb_api import mlx_session as _mlx

        try:
            from src.fb_api import stop_log as _stop_log

            # ACL-2821: у публикации своя пачка — отказанный слот в её пределах не стартуем снова и снова.
            if not getattr(self, "_mlx_batch", ""):
                self._mlx_batch = f"publish-{uuid.uuid4().hex[:12]}"
            with _mlx.scope(account=account_label, batch=self._mlx_batch), _stop_log.cancel_scope(self.cancelled):
                operational_auth.verify_entry(entry, account_label)
                earlier = self._opened
                self._opened = _open_profile(profile_id, (getattr(entry, "folder_id", "") or "").strip(),
                                             (getattr(entry, "multilogin_instance", "") or "A").strip() or "A")
                if earlier is not None and getattr(earlier, "started_now", False):
                    self.inherited_profile = True      # ACL-2283: a retry attaches; the window is still ours
        except _fb_profile.ProfileError as exc:
            raise ApiPublishError(str(exc), code=getattr(exc, "code", ""),
                                  stage="while opening the Multilogin profile") from exc
        except Exception as exc:  # noqa: BLE001
            raise ApiPublishError(f"{account_label}: the profile could not be opened with automation: "
                                  f"{_tm.scrub(str(exc))}", stage="while opening the Multilogin profile") from exc
        self.progress("profile attached")
        operational_auth.verify_entry(entry, account_label)
        self._tab = _open_tab(self._opened.cdp_url)
        graph = _make_graph(self._tab, self.act, writes=not self.dry_run)
        from src.fb_api.graph import page_state_stop

        try:
            graph.install()
            operational_auth.verify_entry(entry, account_label)
            operational_auth.verify_provider_account(self.act)
            graph.navigate(self.act, timeout=60.0)
            state = graph.wait_ready(timeout=READY_TIMEOUT_S)
        except GraphStop as exc:
            # Вкладка не ответила, браузер сказал почему (логин/checkpoint/молчит): стоп, без повторов.
            self._halt(exc)

        try:
            from src.fb_api import launch as _launch

            _launch.note_graph_session(profile_id, bool(state.get("has_token")), account=account_label)
        except Exception:  # noqa: BLE001 — телеметрия не роняет публикацию
            pass
        # ACL-3106: a checkpoint/login page stops, named by the page it was seen on (sanitized).
        page_stop = page_state_stop(state)
        if page_stop is not None:
            self._halt(page_stop)
        if not state.get("has_token"):
            raise ApiPublishError(f"{account_label}: Ads Manager did not finish loading "
                                  "(no Graph session in the page); nothing was created",
                                  stage="while loading Ads Manager")
        self._finish_open(account_label, graph)

    def _finish_open(self, account_label: str, graph: Any) -> None:
        """Клиент Graph на готовой вкладке и предпроверка кабинета (общее для обоих путей)."""
        if self._probe_key:
            from src.fb_api import account_blocks as _blocks

            _blocks.lift_after_probe(self._probe_key)     # ACL-2668: страница здорова — пауза снята
        from src.web import operational_auth, web_child

        authorize = None
        if web_child.is_web_child():
            entry = self._entry

            def authorize():
                try:
                    operational_auth.verify_entry(entry, account_label)
                    operational_auth.verify_provider_account(self.act)
                except operational_auth.Denied as exc:
                    raise GraphStop(str(exc)) from exc

            authorize()
            if not self.dry_run:
                operational_auth.verify_provider_account(str(getattr(graph, "write_act", "") or ""))
        self._client = GraphClient(
            graph, allow_writes=not self.dry_run,
            min_interval_s=_env_number(MIN_INTERVAL_ENV, 1.0, 0.5, 10.0),
            max_calls=PREFLIGHT_MAX_CALLS, authorize=authorize)
        self.progress("Ads Manager session ready")
        _note_tab_recovered(account_label)     # ACL-2652: the fresh tab answers: a frozen-tab hold (only that kind) ends
        try:
            self._facts = preflight_account(self._client, self.act)
        except PlanError as exc:
            raise ApiPublishError(f"{account_label}: {exc}", stage="while checking the ad account") from exc
        except GraphStop as exc:
            exc.stage = "while checking the ad account"
            self._halt(exc)
        except GraphError as exc:
            raise ApiPublishError(f"{account_label}: Graph API error in the account check: {exc}",
                                  stage="while checking the ad account") from exc
        self._resolver = TargetingResolver(self._client, search_cache=PLAN_SEARCH_CACHE, cache_scope=account_label,
                                           act=self.act)
        _fill_pixel_cache(account_label, self._facts)      # ACL-2850
        self.progress("ad account verified")
        self._settle_auth_probe()

    def _settle_auth_probe(self) -> None:
        """ACL-2652: Meta answered the account check without a stop: the code-31 hold is over. No call, no clear."""
        if not getattr(self, "_auth_probe", False):
            return
        client = self._client
        if client is None or client.stopped is not None or not client.calls:
            return
        self._auth_probe = False
        try:
            from src.analysis_agent import account_spend as _as_
            from src.fb_api import account_blocks as _b_

            _b_.clear_auth_hold(_as_._profile_key(self.account_label), "publish")
        except Exception:  # noqa: BLE001
            log.debug("auth hold clear failed", exc_info=True)

    def _open_warm(self, account_label: str, profile_id: str) -> bool:
        """ACL-1812: профиль «на сегодня» — берём его вкладку робота, без перезагрузки.

        True — вкладка взята, клиент и предпроверка кабинета сделаны. Профиль не
        поднимаем и не останавливаем; вкладку по концу задания отпускаем, не закрывая.
        """
        from src.fb_api import warm as _warm

        reg = _warm.registry()
        self._load_before = self._load_now()      # before the profile start (ACL-2283)
        from src.fb_api.connection import prepare_existing
        from src.fb_api.connection import opening_closed_profile
        try:
            # ACL-2262: Check plan and Publish may bring up a closed profile (not earlier than the first campaign).
            with opening_closed_profile():
                from src.web import operational_auth

                operational_auth.verify_entry(self._entry, account_label)
                managed = prepare_existing(reg, self._entry, account_label)
        except _warm.WarmError as exc:
            self._requeue_if_closed(exc)
            raise ApiPublishError(str(exc), code=exc.code, stage="while opening the Multilogin profile") from exc
        if not managed:
            return False
        act, dry = self.act, self.dry_run
        mode = "read" if dry else f"create:{act}"

        def make(tab):
            from src.web import operational_auth

            operational_auth.verify_entry(self._entry, account_label)
            return _make_graph(tab, act, writes=not dry)

        _release_frozen_tab_cooldown(account_label)
        from src.fb_api import light_tab as _light

        try:
            with (_light.force_ads_manager("form_photo_upload") if self.needs_form_photo and not dry
                  else contextlib.nullcontext()):
                self._lease = reg.checkout(profile_id, account=account_label, act=act, mode=mode,
                                           make_graph=make, ready_timeout=READY_TIMEOUT_S)
            _note_tab_recovered(account_label)
        except _warm.WarmError as exc:
            self._requeue_if_closed(exc)
            raise ApiPublishError(str(exc), code=exc.code, stage="while opening the Multilogin profile") from exc
        except GraphStop as exc:
            self._halt(exc)
        self.progress("profile attached (warm)")
        if _work_mode_of_graph(self._lease.graph) == "ads_manager":
            if self.needs_form_photo and _light.enabled():
                self.light_fallback_reason = "form_photo_upload"
        else:
            # ACL-2593: a background upload that still reaches a light tab switches this lease first
            def leave_light(lease=self._lease):
                graph = reg.lease_to_ads_manager(lease, act, mode, make, "form_photo_upload")
                self.light_fallback_reason = "form_photo_upload"
                return graph
            self._lease.graph.leave_light = leave_light
        self._finish_open(account_label, self._lease.graph)
        return True

    def _requeue_if_closed(self, exc: Exception) -> None:
        """ACL-2283 (C, fallback): "profile closed while the action was starting" on a busy machine goes back to the queue."""
        if getattr(exc, "code", "") == "profile_closed":
            self._requeue_if_busy("profile_closed", str(exc))

    def _load_now(self) -> dict[str, Any] | None:
        """Local CPU/memory reading for the busy decision; None when it cannot be taken."""
        try:
            from src.fb_api import warm as _warm

            return _warm.registry().load_snapshot(self._session_profile_id)
        except Exception:  # noqa: BLE001 - unknown load = today's behaviour (stop)
            return None

    def _requeue_if_busy(self, code: str, message: str) -> None:
        """Raise `LoadRequeue` when a start failure belongs to a busy machine and nothing was written to Meta.

        "Busy" = any of three local samples is loaded: before the start, at the failure, and a few seconds
        AFTER the failure (the load often drops right after a failed start). Loaded = CPU at the level,
        other profiles warming up, or memory in use above the limit. All samples quiet (an idle machine)
        = a real problem: the job stops as before. There is no attempt limit; the pace is set by the
        growing backoff of the job loop, so Multilogin is never hammered.
        """
        if self.writes > 0:
            return
        samples = [self._load_before, self._load_now()]
        try:
            self.sleep(POST_FAILURE_SAMPLE_S)
        except Exception:  # noqa: BLE001
            pass
        samples.append(self._load_now())
        loaded = [x for x in samples if x and x.get("loaded")]
        if not loaded:
            return
        snap = dict(loaded[-1])
        snap["reasons"] = sorted({r for x in loaded for r in x.get("reasons", [])})
        raise LoadRequeue(message, code, snap)

    def _halt(self, stop: GraphStop) -> None:
        self.stop = stop
        _start_cooldown(self.account_label, stop)
        # ACL-3106: the stop names what it was seen on (a sanitized page address or the Graph answer).
        # A Graph signal whose code the stop text already says ("... (190/459)") is not repeated.
        signal = str(getattr(stop, "signal", "") or "")
        said = signal.startswith("Graph ") and f"({signal[len('Graph '):]})" in str(stop)
        text = f"{stop} ({signal})" if signal and not said else str(stop)
        _tm.report_stop(stop.kind, text, {"source": "publish", "code": stop.code})
        raise ApiPublishError(f"{self.account_label}: Graph API stopped ({stop.kind}): {text}",
                              code=stop.kind, stage=getattr(stop, "stage", "") or "while loading Ads Manager") from stop

    def _slot_of(self, draft: Any) -> int:
        if self.draft_slots is None:
            self.draft_slots = {}
        return self.draft_slots.setdefault(id(draft), len(self.draft_slots))

    # -- одна кампания
    def publish_draft(self, draft: Any) -> dict[str, Any]:
        from src.web import operational_auth

        operational_auth.verify_draft(draft)
        began = time.monotonic()
        name = str(getattr(draft, "name", "") or "")
        if self.stop is not None:
            # Only the stop kind is named here (no Meta text), so there is nothing raw to hide.
            if isinstance(self.stop, AuthRequired):
                # ACL-2595: the account waits for its security check; no write and no read for this campaign.
                return result_dict(Outcome(campaign_name=name), not_started=True, error=_plain.AUTH_NOT_STARTED)
            return result_dict(Outcome(campaign_name=name), not_started=True,
                               error=_stop_reason.not_started_text(self.account_label, self.stop.kind))
        if self.blocked or (self._client is not None and self._client.unreconciled is not None):
            # Ревью M4: пока прошлая неизвестная запись не сверена, новых нет.
            return result_dict(Outcome(campaign_name=name), not_started=True, error=(
                "Not started: an earlier write in this run has an unknown result "
                f"({self.blocked or 'not reconciled'}). Check Ads Manager, then publish again "
                "(a re-run does not duplicate)."))
        try:
            plan = plan_from_draft(draft)
        except PlanError as exc:
            return result_dict(Outcome(campaign_name=name), error=f"{exc}. Nothing was created.")
        host = _plain.link_host(plan.link)
        # ACL-3130: Meta already refused this link's domain as blocked content in this job: no write at all. Only a
        # campaign that sends the link counts: Instant Form ad sets send INSTANT_FORM_LINK, never the tracker link.
        if host and host in self.blocked_link_hosts and any(not s_.instant for s_ in plan.ad_sets):
            return result_dict(Outcome(campaign_name=name), not_started=True, error=(
                f"Not started: Meta refused '{self.blocked_link_hosts[host]}' as blocked content, most likely its "
                f"link domain {host}. Check it in the Sharing Debugger, change the link, then Publish again."))
        if self.reviewed is not None:
            # ACL-2353: за время очереди мог смениться шаблон формы или файл: отпечаток плана уже не тот,
            # что в ревью. Отказ по этой кампании, ни одной записи; остальные идут.
            from src.web import publish_review

            want = ((self.reviewed.get("campaigns") or {}).get(name) or {}).get("fp")
            if not want or publish_review.review_fingerprint(plan) != want:
                try:
                    from src.acl_event_log import emit
                    from src.acl_event_log.events import review_refused_payload

                    emit("review.refused", review_refused_payload("publish", [name]), account=self.account_label)
                except Exception:  # noqa: BLE001
                    pass
                return result_dict(Outcome(campaign_name=name), error=publish_review.publish_stale_text(name))
        if plan.act != self.act:
            return result_dict(Outcome(campaign_name=name),
                               error="The draft's ad account differs from the verified one. Nothing was created.")
        assert self._client is not None and self._facts is not None and self._resolver is not None
        early_notes: list[str] = []
        if not self.dry_run and any(ad.form_template for s_ in plan.ad_sets for ad in s_.ads):
            # ACL-1776: Страница плана закрепляется на сессию до первой записи формы.
            try:
                # ACL-2192: черновик без Страницы («Automatic») - выбрать её ДО закрепления:
                # pin_page принимает только числовой id, а creator выбирает Страницу позже
                # (повторный resolve_page в _prepare идемпотентен: page_id уже задан и на кабинете).
                if not plan.page_id:
                    early_notes = list(resolve_page(plan, self._facts))
                pinned = self._client.transport.pin_page(plan.page_id)
            except PlanError as exc:
                return result_dict(Outcome(campaign_name=name), error=f"{exc}. Nothing was created.")
            except GraphStop as exc:
                # Чтение Страниц профиля до закрепления тоже может упереться в стоп: как в creator.run.
                if not isinstance(exc, CallBudget):
                    self.stop = exc
                    _start_cooldown(self.account_label, exc)
                    _tm.report_stop(exc.kind, str(exc), {"source": "publish", "code": exc.code})
                stopped = _plain.classify(exc, kind=exc.kind, ctx={"stage": "while choosing the Page"})
                stopped.left = ["Stopped while choosing the Page. Nothing was created."]
                return result_dict(Outcome(campaign_name=name, failure=stopped, error=(
                    f"Graph API stopped ({exc.kind}) while choosing the Page: {exc}. Nothing was created.")))
            except ValueError as exc:
                return result_dict(Outcome(campaign_name=name),
                                   error=f"The Page of this draft cannot be used in this run ({exc}). "
                                         "Nothing was created.")
            if isinstance(pinned, dict) and not pinned.get("has_token"):
                return result_dict(Outcome(campaign_name=name), error=(
                    "Ads Manager did not give the session back after pinning the Page "
                    f"({pinned.get('kind') or 'no token'}). Nothing was created; run again."))
        slot = self._slot_of(draft)
        journal = None
        if not self.dry_run and journal_enabled():
            journal = _oj.OperationJournal()      # a resume check adds its own reads to the budget (creator)
        # ACL-2668: ни у Check plan (все интересы за один проход, #36), ни у публикации (решение 8) нет
        # своего потолка вызовов; пауза между вызовами у клиента остаётся.
        self._client.reset_budget(None)          # ACL-2668: без потолка; сбрасывает счётчик и свой стоп

        # Пробный запуск ничего не создаёт — процента сборки у него нет.
        counter = None if self.dry_run else self._counter(plan)

        def step(text: str) -> None:
            self.progress(f"{name}: {text}")
            _record("api_create_step", True, campaign=name, diag={"step": text})
            if counter is not None:   # и строка без новой единицы — «last» на странице свежий
                self._report_units(name, counter, text)

        if counter is not None:
            self._report_units(name, counter)

        spec = self._log_spec(plan, name)
        creator = CampaignCreator(self._client, self._facts, self._resolver,
                                  cancelled=self.cancelled, progress=step, sleep=self.sleep,
                                  live_progress=lambda text: self.progress(f"{name}: {text}"),
                                  journal=journal, pressed=self.ig_pressed,
                                  # one submit holds several campaigns: the key is bound to the draft position
                                  # in the submit (not to the name, which two drafts can share)
                                  request_key=(f"{self.request_id}#{slot}" if self.request_id else ""), slot=slot)
        if self.reviewed is not None:
            creator.reviewed = self.reviewed
        if self.dry_run:
            outcome = creator.plan_only(plan)
            if self._client.writes:
                raise AssertionError("dry run must not write")  # структурно невозможно
            res = dry_run_result(outcome)
            _record("api_create_dry_run", not outcome.error, campaign=name,
                    duration_s=round(time.monotonic() - began, 1),
                    diag={"calls": self._client.calls, "stop": outcome.stop_kind})
            return res
        try:
            try:
                outcome = creator.run(plan)
            finally:
                self._save_build(creator, draft)      # и после остановки: созданное уже в Meta
        except Exception as exc:
            # F2: строка пилота пишется и когда создатель упал исключением.
            kind = exc.kind if isinstance(exc, GraphStop) else (
                "cdp_timeout" if isinstance(exc, TimeoutError) else type(exc).__name__)
            _record("api_create_campaign", False, campaign=name,
                    duration_s=round(time.monotonic() - began, 1),
                    diag={"calls": self._client.calls, "writes": self._client.writes, "stop": kind,
                          "mode": _work_mode(self._client),
                          **({"fallback_reason": self.light_fallback_reason} if self.light_fallback_reason else {}),
                          **({"auto_resumed": True} if self.auto_resumed else {}),
                          **_tab_load(exc)})
            _tm.record({"event": "fb_api_create", "source": "api", "ok": False,
                        "took_s": round(time.monotonic() - began, 1), "calls": self._client.calls,
                        "writes": self._client.writes, "stop": kind, "raised": type(exc).__name__})
            self._log_stats(name, spec, began, raised=type(exc).__name__)
            if isinstance(exc, GraphStop):
                self.stop = exc
                _start_cooldown(self.account_label, exc)
            raise
        if outcome.failure is not None:
            # ACL-2811: a stop with no Meta reason of its own shows the account's latest known Meta signal.
            outcome.failure = _stop_reason.explain(outcome.failure, self.account_label)
        # ACL-2392: a deterministic rejection proven by readback ("rejected") does not block the next campaigns.
        if blocks_run(outcome, self._client):
            self.blocked = outcome.campaign_name
        blocked_host = (getattr(outcome.failure, "details", None) or {}).get("blocked_host")
        if blocked_host:
            # ACL-3130: set only by a definite blocked-content refusal (never by a transient answer).
            self.blocked_link_hosts.setdefault(str(blocked_host), outcome.campaign_name)
        if self._client.stopped is not None and not isinstance(self._client.stopped, CallBudget):
            self.stop = self._client.stopped
            _start_cooldown(self.account_label, self.stop)
            _tm.report_stop(self.stop.kind, str(self.stop), {"source": "publish", "code": self.stop.code})
        if outcome.name_receipt_done and not outcome.error:
            self._finished_receipts.append(tuple(outcome.name_receipt_done))
        res = result_dict(outcome)
        # ACL-2192: заметка «Automatic Facebook Page» выбрана раньше creator - в итог она переносится здесь.
        res["warnings"] = [n for n in early_notes if n not in res["warnings"]] + res["warnings"]
        _record("api_create_campaign", res["publishable"], campaign=name,
                duration_s=round(time.monotonic() - began, 1),
                diag={"calls": self._client.calls, "writes": self._client.writes,
                      "created": res["created"], "reused": res["reused"],
                      "mismatches": len(outcome.mismatches), "stop": outcome.stop_kind,
                      **({"operation": outcome.operation.get("id"), "operation_state": outcome.operation.get("state"),
                          "stages_confirmed": len(outcome.operation.get("partial_ids") or [])}
                         if outcome.operation else {}),
                      "copy_number": outcome.copy_number,
                      "mode": _work_mode(self._client),
                      **({"fallback_reason": self.light_fallback_reason} if self.light_fallback_reason else {}),
                      **({"auto_resumed": True} if self.auto_resumed else {}),
                      **_tab_load(self._client.stopped)})
        _tm.record({"event": "fb_api_create", "source": "api", "ok": res["publishable"],
                    "took_s": round(time.monotonic() - began, 1), "calls": self._client.calls,
                    "created": res["created"], "reused": res["reused"],
                    "mismatches": len(outcome.mismatches), "stop": outcome.stop_kind})
        self._log_stats(name, spec, began, outcome=outcome, plan=plan)
        return res

    def finish_name_records(self) -> None:
        """ACL-2250: конец задания, где ни одна кампания не остановилась и не упала: квитанции имён удаляются.

        Тогда следующая публикация того же имени - повтор, и получает следующую копию. Не удалилась квитанция -
        остаётся (безопасная сторона: следующий запуск допишет ту же кампанию). Check plan это не зовёт.
        """
        from src.fb_api import name_receipt

        done, self._finished_receipts = self._finished_receipts, []
        for act, base in done:
            try:
                name_receipt.delete(act, base)
            except name_receipt.NameReceiptError:
                pass

    def _save_build(self, creator: Any, draft: Any) -> None:
        """ACL-3532: состав кампании - в очередь записей для хаба; итог публикации от этого не зависит."""
        try:
            from src.web import build_records

            name = str(getattr(draft, "name", "") or "")
            build_records.save_published(creator, draft, account_label=self.account_label,
                                         asset=self.assets.get(name, ""), form=self.builder_forms.get(name))
        except Exception:  # noqa: BLE001 — запись не должна ронять публикацию
            pass

    def _log_spec(self, plan: Any, name: str) -> dict:
        """ACL-2347: полный план в общий журнал перед созданием; пробный запуск ничего не пишет."""
        if self.dry_run:
            return {}
        try:
            from src.acl_event_log import emit
            from src.acl_event_log.events import spec_payload

            spec = spec_payload(plan, self._facts)
            emit("publish.spec", spec, account=self.account_label, campaign=name)
            return spec
        except Exception:  # noqa: BLE001 — журнал не должен ронять публикацию
            return {}

    def _log_stats(self, name: str, spec: dict, began: float, *, outcome: Any = None,
                   plan: Any = None, raised: str | None = None) -> None:
        try:
            from src.acl_event_log import emit
            from src.acl_event_log.events import stats_payload

            try:
                from src.acl_event_log.machine_profile import load_snapshot

                load = load_snapshot()
            except Exception:  # noqa: BLE001
                load = None
            emit("publish.stats", stats_payload(
                name, spec.get("spec_hash", ""), outcome=outcome, plan=plan, began=began,
                calls=self._client.calls, writes=self._client.writes, raised=raised, load=load),
                account=self.account_label, campaign=name)
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _counter(plan: Any) -> BuildCounter | None:
        try:
            return BuildCounter(plan)
        except Exception:  # noqa: BLE001 — процент не должен ронять публикацию
            return None

    def _report_units(self, name: str, counter: BuildCounter, text: str = "") -> None:
        try:
            if text:
                counter.feed(text)
            self.units(name, counter.view())
        except Exception:  # noqa: BLE001 — процент не должен ронять публикацию
            pass

    # -- конец
    def refresh_structure(self) -> None:
        """Read the account list before releasing this already-open session.

        The job calls this only after confirmed publishing. Keep its original
        call budget and stops; a failed refresh never repeats a publish.
        """
        if (self.dry_run or self.blocked or self.stop or self.cancelled()
                or self._client is None):
            return
        from types import SimpleNamespace
        from src.analysis_agent import account_refresh, campaign_inventory

        snap = campaign_inventory.read_in_session(
            self.account_label, SimpleNamespace(client=self._client, act=self.act, profile_id=self._session_profile_id), trigger="action")
        account_refresh.queue().record_result(snap, trigger="action")

    def close(self, *, force: bool = False) -> None:
        """Закрыть свою вкладку. Профиль не трогаем."""
        _ = force
        lease, self._lease = self._lease, None
        if lease is not None:
            # Тёплая вкладка остаётся открытой для следующего действия.
            stop = self.stop if isinstance(self.stop, GraphStop) else None
            try:
                lease.release(stop)
            except Exception:
                log.exception("Could not release the warm tab for %s", self.account_label)
        tab, self._tab = self._tab, None
        if tab is not None:
            try:
                from src.fb_api.graph import keeps_tab_open

                if keeps_tab_open(self.stop) and callable(getattr(tab, "leave_open", None)):
                    tab.leave_open()      # ACL-2549: the buyer solves the checkpoint / login in this tab
                else:
                    tab.close()
            except Exception:
                log.exception("Could not close our tab for %s", self.account_label)

    def problem_kind(self) -> str:
        """ACL-2549: kind of the stop that keeps the profile window open for the buyer ("" - none).

        A token-only logout (the page stayed on Ads Manager) heals by itself and is not a keep-open problem."""
        from src.analysis_agent.account_spend import keep_open_problem

        stop = self.stop
        if isinstance(stop, _LoggedOut) and not stop.page_seen:
            return ""
        return keep_open_problem(stop)

    def finish_job(self, account_label: str, *, clean: bool, other_job_waits: bool = False,
                   problem_window_open: bool = True) -> str:
        """Вкладку закрыть; профиль — только если его подняли мы и всё чисто.

        ACL-2549: a job that ends on a checkpoint / login / policy block / frozen tab keeps the profile window
        (`kept_problem`) whatever `ACL_KEEP_PROFILES_OPEN` says, and also when the job did not start it (warm
        path). `problem_window_open` is False when the profile was closed on purpose (auto resume)."""
        self.close()
        if problem_window_open and self.problem_kind():
            _record("profile_closed_after_job", None, diag={"note": "kept_problem"})
            return "kept_problem"
        if self.dry_run:
            clean = False   # после пробного запуска окно остаётся: настоящий запуск следом
        opened = self._opened
        ours = (opened is not None and getattr(opened, "started_now", False)) or (
            opened is not None and self.inherited_profile)
        if not ours:
            _record("profile_closed_after_job", None, diag={"note": "not_started_by_job"})
            return ""
        if clean and not other_job_waits and not self.cancelled() and _keep_profiles_open():
            # ACL-2113: чистая публикация — окно остаётся для байера (его закроет простой
            # при нехватке места/памяти, либо кнопка Close profile).
            _record("profile_closed_after_job", None, diag={"note": "kept_convenience"})
            return "kept"
        if not clean or other_job_waits or self.cancelled():
            _record("profile_closed_after_job", None, diag={"note": "kept"})
            return ""
        from src.fb_api import stop_log as _stop_log
        from src.web import operational_auth, web_child

        if web_child.is_web_child():
            try:
                operational_auth.verify_entry(self._entry, account_label)
            except operational_auth.Denied:
                return ""  # Do not close a reassigned profile using an older job grant.
        try:
            _stop_profile(self._entry, account_label)
        except Exception as exc:  # noqa: BLE001
            log.warning("%s: could not close the profile the job started (%s)", account_label, exc)
            _record("profile_closed_after_job", False, diag={"error": type(exc).__name__})
            return ""
        finally:
            # ACL-1812 (ревью #813, B2): остановка записана при любой попытке.
            _stop_log.record_stop((getattr(self._entry, "profile_id", "") or "").strip())
        _record("profile_closed_after_job", True)
        return "closed"


# ───────────────────────── «Check plan (no writes)» в билдере ─────────────────────────
#
# Кнопка рядом с «Publish selected» (только при ACL_FB_BACKEND=api): те же
# черновики, предпроверка и план — НИ ОДНОЙ записи. Идёт не через задание
# публикации, а путём чтения ACL-1760 (`account_spend_api._session`): тот же
# замок профиля для чтений, место по памяти только если профиль закрыт,
# закрывается только поднятое этим чтением, вкладка и клиент — без права
# записи (помощник с WRITE=null, `GraphClient(allow_writes=False)`). Page профиля
# дополнительно требует один отдельный validate-only creative, без создания объектов.

#: ACL-2668 #36 (решение владельца 16.11): у «Check plan» нет потолка вызовов - все интересы проверяются
#: за один проход, «press Check plan again» из-за бюджета не бывает. Число - просто «без предела» для
#: счётчика клиента; паузу между вызовами (`min_interval_s`) клиент держит как раньше.
PLAN_MAX_CALLS = 10**9
#: Прежнее имя: предпроверка кабинета внутри «Check plan» идёт с тем же клиентом.
PLAN_PREFLIGHT_MAX_CALLS = PLAN_MAX_CALLS
#: Результаты поиска переживают Check plan на короткое время: публикация их не читает заново.
PLAN_SEARCH_CACHE = _tr_cap.SearchCache()

#: ACL-2117: сколько секунд Check plan держит открытым профиль, который сам поднял
#: (0 — закрывать как раньше, через `CLOSE_GRACE_S`).
PLAN_KEEP_OPEN_ENV = "ACL_PLAN_KEEP_OPEN_S"
DEFAULT_PLAN_KEEP_OPEN_S = 600.0


class _PlanReadContractError(AssertionError):
    """Нарушение режима чтения: результаты этой сессии нельзя считать проверенными."""


def plan_keep_open_s() -> float:
    try:
        value = float(str(os.environ.get(PLAN_KEEP_OPEN_ENV, "") or DEFAULT_PLAN_KEEP_OPEN_S).replace(",", "."))
    except ValueError:
        value = DEFAULT_PLAN_KEEP_OPEN_S
    return max(0.0, min(3600.0, value))


from src.fb_api.graph import PageUnresponsive as _PageUnresponsive  # noqa: E402


def _tab_load(stop: BaseException | None) -> dict[str, Any]:
    """ACL-2299: CPU %, memory %, page_count (before/after the tab clean-up) and the patient wait of a tab stop."""
    load = getattr(stop, "tab_load", None)
    return dict(load) if isinstance(load, dict) else {}


def _work_mode_of_graph(graph: Any) -> str:
    return "light" if getattr(graph, "light", False) is True else "ads_manager"


def _stored_automatic_page(account_label: str) -> str:
    """ACL-2596: the Page "Automatic" will pick (the first of the account's Page list, as `resolve_page` does),
    read only from the list stored on this computer. "" - unknown (no fresh stored list): the caller stays safe."""
    if not account_label:
        return ""
    from src.web import account_pages as _ap

    hit = _ap.cached_pages(account_label)
    rows = (hit or {}).get("pages") or []
    first = rows[0] if rows and isinstance(rows[0], dict) else {}
    pid = str(first.get("id") or "").strip()
    return pid if pid.isdigit() else ""


def drafts_need_form_photo(drafts: list[Any], template_loader: Any = None, auto_page: Any = None) -> bool:
    """ACL-2593: True when publishing `drafts` has to upload at least one form-background picture.

    Mirrors the creator: a template with a picture file on this computer (`cover_local_sha256`) needs an upload
    unless its photo id for the draft's Page is already stored (`form_cover_store.cached_photo`) or the template
    carries its own `cover_photo_id` of that Page. A draft without a Page yet ("Automatic") is judged by the Page
    `auto_page()` names (ACL-2596, local data only); when that is unknown it cannot prove reuse and counts as
    needing the upload. A form that turns out to exist already costs only the heavier tab.
    """
    from src.fb_api import form_cover_store as _store
    from src.fb_api import form_templates as _ft

    load = template_loader or _ft.get
    auto: list[str] = []                      # the Automatic Page, looked up at most once and only when needed
    for draft in drafts:
        if getattr(draft, "errors", None):
            continue
        page = str(getattr(draft, "page_id", "") or "").strip()
        resolved = False
        for ad_set in getattr(draft, "ad_sets", None) or []:
            for ad in getattr(ad_set, "ads", None) or []:
                tid = str(getattr(ad, "lead_form_template", "") or "").strip()
                if not tid or str(getattr(ad, "lead_form_id", "") or "").strip():
                    continue
                tpl = load(tid)
                if not tpl:
                    continue
                sha = str(tpl.get("cover_local_sha256") or "")
                if not sha or not _store.exists(tid, sha):
                    continue                  # no picture (or it is on another computer: made without it)
                if not page and not resolved:
                    resolved = True
                    if not auto:
                        auto.append(str(auto_page() or "").strip() if callable(auto_page) else "")
                    page = auto[0]
                if tpl.get("cover_photo_id") and page and str(tpl.get("cover_page_id") or "") == page:
                    continue
                if page and _store.cached_photo(page, sha):
                    continue
                return True
    return False


def _work_mode(client: Any) -> str:
    """ACL-2523: which work tab served the run - `light` (on by default; ACL_LIGHT_WORK_TAB=0 turns it off) or `ads_manager`."""
    transport = getattr(client, "transport", None)
    return "light" if getattr(transport, "light", False) is True else "ads_manager"


def _plan_in_read_session(account_label: str, drafts: list[Any], *,
                          results: list[dict[str, Any]] | None = None,
                          session_info: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    from src.analysis_agent import account_spend_api as _api

    # ACL-1990: готовые вердикты принадлежат вызывающему коду и переживают
    # отказ следующей кампании, выхода из сессии и освобождения замка.
    if results is None:
        results = []
    from src.fb_api.connection import user_started_action
    from src.fb_api.warm import read_patience

    # ACL-2272: Check plan is pressed by the person: an allowed path that may start a closed profile
    # (and keeps it `plan_keep_open_s()` for the Publish that usually follows).
    # ACL-2299 (C): nothing is written here, so a silent tab is waited for / the read asked again, not failed.
    from src.analysis_agent import account_spend as _as

    # ACL-2847: Check plan reaches an already open profile: its tabs are read once from the local debugging port
    # (no Graph call, no navigation), so a profile on the login page is held and refused below at once.
    try:
        from src.web import warm_api as _warm_api_

        _warm_api_.note_tab_lock(account_label, action=_blocks_action())
    except Exception:  # noqa: BLE001 - a failed look is only "not detected"
        log.debug("tab look before Check plan failed", exc_info=True)

    # ACL-2790: Check plan стоит в очереди на аккаунте — профиль после чтения не закрывается.
    with _as.action_queued(account_label), user_started_action(), read_patience(), \
            _api._session(account_label) as sess:
        client = sess.client
        if client.allow_writes:
            raise _PlanReadContractError("the read session must not be able to write")
        client.reset_budget(PLAN_PREFLIGHT_MAX_CALLS)
        pub = ApiPublisher(dry_run=True)
        pub.act, pub.account_label, pub._client = sess.act, account_label, client
        try:
            pub._facts = preflight_account(client, sess.act)
        except PlanError as exc:
            raise ApiPublishError(f"{account_label}: {exc}", code="account", stage="while checking the ad account") from exc
        _fill_pixel_cache(account_label, pub._facts)
        pub._resolver = TargetingResolver(client, search_cache=PLAN_SEARCH_CACHE, cache_scope=account_label,
                                          act=sess.act)
        try:
            for draft in drafts:
                if draft.errors:
                    out = Outcome(campaign_name=str(draft.name), warnings=list(draft.warnings or []))
                    out.error, out.stop_kind = "; ".join(draft.errors), "plan"
                    results.append(dry_run_result(out))
                    continue
                results.append(pub.publish_draft(draft))
        finally:
            # ACL-2267: что взято из долгого кэша фактов и что выброшено (только числа, без терминов).
            _record_facts(pub._resolver)
        if client.writes:
            raise _PlanReadContractError("Check plan must not write")
        if session_info is not None:   # ACL-2266: итог сессии для кэша вердиктов и телеметрии
            session_info.update(stopped=client.stopped is not None, graph_calls=client.calls)
        # ACL-2117: проверенный план обычно сразу публикуют. Окно, которое подняла проверка,
        # держим `plan_keep_open_s()` — Publish подхватит его без второго старта (и без
        # остановки → переоткрытия во время сохранения профиля MLX). Не взяли — закроется по сроку
        # (keep-open выключен) или уступит место по простою (keep-open включён).
        # Только после чистого прохода: остановка Meta/логаут/потолок вызовов окно не держат.
        if (client.stopped is None and any(not d.errors for d in drafts)
                and plan_keep_open_s() > 0):
            sess.keep_next, sess.keep_grace_s = True, plan_keep_open_s()
            # Keep-open включён (по умолчанию после ACL-2113): окно — «удобное» kept-окно, им
            # управляет вытеснение по простою; таймер `plan_keep_open_s()` — только при выключенном.
            sess.keep_convenience = _keep_profiles_open()
    return results


def _fill_pixel_cache(account_label: str, facts: Any) -> None:
    """ACL-2850: the pixel list was just read in this session; an empty/expired cache takes it (no extra call)."""
    from src.web.account_pixels import fill_from_facts

    fill_from_facts(account_label, facts)


def _record_facts(resolver: Any) -> None:
    try:
        stats = resolver.facts_stats()
    except Exception:  # noqa: BLE001 — телеметрия не меняет ответ проверки
        return
    _record("api_plan_facts", True, diag={"facts": stats})


class _PlanFlight:
    """Идущая проверка: ответ (или отказ) лидера получают все, кто пришёл с тем же запросом."""

    def __init__(self) -> None:
        self.done = threading.Event()
        self.result: dict[str, Any] | None = None
        self.error: BaseException | None = None
        self.waiters = 0


_PLAN_FLIGHTS: dict[tuple[str, str, str, bool], _PlanFlight] = {}
_PLAN_FLIGHTS_LOCK = threading.Lock()


def _plan_flight_waiters() -> int:
    """Сколько запросов сейчас ждут чужую идущую проверку (для тестов и диагностики)."""
    with _PLAN_FLIGHTS_LOCK:
        return sum(f.waiters for f in _PLAN_FLIGHTS.values())


def _plan_flight_key(slots: list[dict[str, Any]], account_label: str, country: str,
                     force: bool = False) -> tuple[str, str, str, bool]:
    import json

    try:
        body = json.dumps(slots, sort_keys=True, ensure_ascii=False, default=repr)
    except (TypeError, ValueError):
        body = repr(slots)
    # ACL-2266: «Re-check all» не сливается с обычной проверкой.
    from src.web.plan_cache import scoped_digest
    return (str(account_label or "").strip().casefold(), str(country or "").strip().casefold(), scoped_digest(body),
            bool(force))


def check_plan(slots: list[dict[str, Any]], *, account_label: str, country: str,
               force: bool = False) -> dict[str, Any]:
    """Черновики билдера → план каждой кампании. Ничего не создаёт.

    ACL-2003: тот же аккаунт, страна и черновики, пока предыдущая такая проверка ещё идёт, не
    открывают профиль второй раз: запрос ждёт её и получает копию её ответа. Закончилась —
    запись снимается. ACL-2266: готовые чистые вердикты неизменённых кампаний помнит `plan_cache`
    (единственный кэш вердиктов), `force` его не читает и не сливается с обычной проверкой.
    """
    import copy

    # `confirm_reopen` is deliberately not part of the key: it only decides how a hand-opened profile is
    # taken over, and a waiter that needs the confirmation gets `open_by_hand` back and resends it
    # after this flight has ended (no flight is running then).
    key = _plan_flight_key(slots, account_label, country, force)
    with _PLAN_FLIGHTS_LOCK:
        flight = _PLAN_FLIGHTS.get(key)
        leader = flight is None
        if leader:
            flight = _PLAN_FLIGHTS[key] = _PlanFlight()
        else:
            flight.waiters += 1
    if leader:
        try:
            flight.result = _check_plan_logged(slots, account_label=account_label, country=country,
                                               force=force)
            return flight.result
        except BaseException as exc:  # noqa: BLE001 — ждущие получают тот же отказ
            flight.error = exc
            raise
        finally:
            with _PLAN_FLIGHTS_LOCK:
                _PLAN_FLIGHTS.pop(key, None)
            flight.done.set()
    flight.done.wait()
    with _PLAN_FLIGHTS_LOCK:
        flight.waiters -= 1
    log.info("Check plan for %s merged into the check already running", account_label)
    if flight.error is not None:
        raise flight.error
    return copy.deepcopy(flight.result)


def _check_plan_logged(slots: list[dict[str, Any]], *, account_label: str, country: str,
                       force: bool = False) -> dict[str, Any]:
    """`_check_plan_once` + событие `plan.checked` в общий журнал (ACL-2347), и на ранних выходах."""
    began = time.monotonic()
    from src.fb_api import account_blocks as _blocks

    with _blocks.problem_action("check_plan"):
        result = _check_plan_once(slots, account_label=account_label, country=country, force=force)
    try:
        from src.acl_event_log import emit
        from src.acl_event_log.clean import plan_hash
        from src.acl_event_log.events import check_payload

        emit("plan.checked", check_payload(
            result, plan_hash_value=plan_hash(country, slots), duration_s=time.monotonic() - began),
            account=account_label)
    except Exception:  # noqa: BLE001 — журнал не должен менять ответ проверки
        pass
    return result


def _stamp_review_fp(rows: list[dict[str, Any]], drafts: list[Any]) -> list[dict[str, Any]]:
    """ACL-2353: каждой строке проверки - отпечаток кампании (`review_fp`), по которому окно ревью решает,
    годится ли вердикт: другой отпечаток (поменяли текст в библиотеке) - проверять заново. Копии строк."""
    from src.web import publish_review

    try:
        fps = publish_review.fingerprints(drafts)
    except Exception:  # noqa: BLE001 - без отпечатка строка просто не переиспользуется
        return rows
    out = []
    for row in rows:
        fp = fps.get(str((row or {}).get("campaign_name") or ""))
        out.append({**row, "review_fp": fp} if fp and isinstance(row, dict) else row)
    return out


def _check_plan_once(slots: list[dict[str, Any]], *, account_label: str, country: str,
                     force: bool = False) -> dict[str, Any]:
    """Одна проверка: профиль → чтение → ответ."""
    identity = _account_map_conflict(account_label)   # ACL-3075: before any profile or Meta read
    if identity[0] == "error":
        return _conflict_answer(account_label, identity[1])
    from src.analysis_agent import account_spend as _as
    from src.analysis_agent import account_spend_api as _api

    started = time.monotonic()
    from src.web import plan_cache as _pc

    try:
        drafts = build_drafts(slots, account_label=account_label, country=country)
    except Exception as exc:  # noqa: BLE001
        return {"account": account_label, "results": [], "dry_run": True, "error_kind": "plan",
                "error": f"Failed to build campaign drafts: {_tm.scrub(str(exc))}"}
    if not drafts:
        return {"account": account_label, "results": [], "dry_run": True, "error_kind": "plan",
                "error": "No campaigns to check."}
    build_s = round(time.monotonic() - started, 2)
    # ACL-2266: неизменённые кампании берём из кэша вердиктов; профиль и Meta нужны только для остальных.
    part = _pc.Partition(drafts, account_label, country, force=force)
    todo = part.todo
    if not todo:
        merged = _with_identity(_stamp_review_fp(part.merge([]), drafts), identity)
        _record("api_plan_check", True,
                diag={"campaigns": len(drafts), "results": len(merged), "cached": len(part.hits), "read": 0,
                      "forced": bool(force), "graph_calls": 0, "build_s": build_s, "read_s": 0.0},
                duration_s=round(time.monotonic() - started, 1))
        return {"account": account_label, "results": merged, "dry_run": True, "error": "",
                "error_kind": "", "account_audit": None, "connection_code": "", "cache": part.info(0)}
    run = _as.serialized_browser(key=_as._profile_key, reading=True)(_plan_in_read_session)
    read_started = time.monotonic()
    session_info: dict[str, Any] = {}
    results: list[dict[str, Any]] = []
    account_audit: dict[str, Any] | None = None
    error_kind = ""
    except_kind = ""
    connection_code = ""
    contract_violation = False
    stop_seen: BaseException | None = None
    try:
        try:
            results = run(account_label, todo, results=results, session_info=session_info)
        except _PageUnresponsive as first:
            # ACL-2299 (C): a read changes nothing, so after the wait ONE replacement tab (ACL-2262 lifts the
            # frozen-tab pause once per episode) is tried before Check plan gives up.
            stop_seen = first
            results.clear()
            results = run(account_label, todo, results=results, session_info=session_info)
            stop_seen = None
        error = ""
    except Exception as exc:  # noqa: BLE001 — отказ профиля/страницы: текстом
        stop_seen = exc
        checked_count = len(results)
        error = str(exc) if isinstance(exc, ApiPublishError) else _api._failure(account_label, exc)[0]
        except_kind = type(exc).__name__
        connection_code = str(getattr(exc,"code","") or "") if isinstance(exc,_api.ApiReadError) else ""
        if isinstance(exc, _PlanReadContractError):
            # Нарушенный запрет записи — не временный отказ чтения. Нельзя
            # отдавать прежние «ok» из такой сессии или разрешать Publish.
            results.clear()
            checked_count = 0
            contract_violation = True
            error_kind = "plan"
        elif isinstance(exc, ApiPublishError) and exc.code == "account":
            # ACL-1819: кабинет недоступен/не активен — это вердикт правила account_active.
            account_audit = {"rule": "account_active", "status": "error", "detail": error, "ads": []}
            error_kind = "account"
            _pc.invalidate_account(account_label, "account_error")   # ACL-2266: кабинет не годен — зелёных строк в кэше нет
        else:
            # Только отказ ДО первой проверки не блокирует. После частичного
            # ответа неизвестные кампании блокируются; готовые строки не стираются.
            error_kind = "plan" if checked_count else "not_checked"
        # Ошибки уже построенного локального черновика известны даже тогда,
        # когда профиль не открылся. Они не становятся разрешением на Publish.
        for draft in todo[checked_count:]:
            if draft.errors:
                out = Outcome(campaign_name=str(draft.name), warnings=list(draft.warnings or []))
                out.error, out.stop_kind = "; ".join(draft.errors), "plan"
                results.append(dry_run_result(out))
    # ACL-2266: чистые строки (и завершённый префикс при частичном сбое) — в кэш; нарушенный запрет записи
    # или остановка Graph не кэшируют ничего.
    fresh_n = len(results)
    part.store(results, skip=contract_violation or bool(session_info.get("stopped")))
    results = _with_identity(_stamp_review_fp(part.merge(results), drafts), identity)
    _record("api_plan_check", not error,
            diag={"campaigns": len(drafts), "results": len(results), "cached": len(part.hits), "read": fresh_n,
                  "forced": bool(force), "graph_calls": session_info.get("graph_calls"), "build_s": build_s,
                  "read_s": round(time.monotonic() - read_started, 1),
                  **({"rejected": dict(part.rejected)} if part.rejected else {}),
                  **({"error_kind": error_kind, "raised": except_kind} if error_kind else {}),
                  **({"code": connection_code, "reason": error[:200]} if connection_code else {}),   # ACL-2400
                  **_tab_load(stop_seen)},
            duration_s=round(time.monotonic() - started, 1))
    return {"account": account_label, "results": results, "dry_run": True, "error": error,
            "error_kind": error_kind, "account_audit": account_audit, "connection_code": connection_code,
            "cache": part.info(fresh_n)}


def cached_plan(slots: list[dict[str, Any]], *, account_label: str, country: str) -> dict[str, Any]:
    """ACL-2266: только готовые вердикты из кэша (для значков после перезагрузки страницы).

    Строит черновики локально и отдаёт попадания; не зовёт `check_plan`, не трогает профиль и Meta.
    """
    from src.web import plan_cache as _pc

    empty = {"account": account_label, "results": [], "dry_run": True, "error": "", "error_kind": "",
             "account_audit": None}
    identity = _account_map_conflict(account_label)
    if identity[0] == "error":
        return _conflict_answer(account_label, identity[1])
    if not _pc.enabled():
        return empty
    try:
        drafts = build_drafts(slots, account_label=account_label, country=country)
    except Exception:  # noqa: BLE001 - значки не восстановятся; проверка скажет причину сама
        return empty
    if not _pc.unique_names(drafts):
        return empty
    act = _pc.act_of(account_label)
    rows = []
    for draft, digest in zip(drafts, _pc.digest_all(drafts)):
        if _pc.start_due(draft):
            continue      # ACL-3044: «ok» до старта после него неверен - значок посчитает Check plan
        row = _pc.peek(account_label, country, act, digest)
        if row is not None:
            rows.append(row)
    return {**empty, "results": _with_identity(rows, identity)}

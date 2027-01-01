"""Background publish job store and runner.

Keeps an in-memory dict of running/completed publish jobs.
Each job runs in a daemon thread so the web server stays responsive.
Progress is streamed by appending to job["results"] as campaigns complete.

The campaign-manager dashboard creates PAUSED campaigns exclusively through Graph API.
The historical RPA implementation is retained for non-creation research; no current
campaign creation entry point dispatches to it. The old direct Marketing API
backend remains disabled.
"""
from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from collections.abc import Callable
from typing import Any

from config import signed_in
from config.paths import get_draft_status_path
from src.fb_ads_rpa import job_cancel
from src.fb_ads_rpa.creative_compress import observe_preparation
from src.fb_ads_rpa.config import use_rpa_publish
from src.fb_ads_rpa.draft import RpaPublishResult
from src.fb_ads_rpa.rpa_publisher import RpaPublisher, profile_key_for
from src.fb_ads_rpa.operations import publish_lease
from src.fb_ads_rpa.profile_lease import ProfileLeaseError
from src.web.keep_awake import keep_display_awake
from src.web.profile_slots import KEPT_CONVENIENCE, KEPT_PROBLEM, KEPT_REVIEW, ProfileSlots, remote_slots_from_env
from src.web import draft_status
from src.fb_api import telemetry as _tm
from src.analysis_agent.account_refresh_state import target_activity

# ── In-memory job store ────────────────────────────────────────────────
_jobs: dict[str, dict[str, Any]] = {}
# Kept separately from public job snapshots and persistent history. Older jobs lack a named grant.
_job_grants: dict[str, Any] = {}
#: ACL-3603: who started the job (Desktop, signed in). Never in a snapshot.
_job_people: dict[str, str] = {}
_jobs_lock = threading.Lock()
_update_reserved = False
# Serialises publishing PER PROFILE — see _run_job. Two accounts on two
# profiles run at once; two jobs on one profile still queue (acl-1210).
_publish_serial = publish_lease
from src.fb_ads_rpa.profile_lease import leak_watch as _leak_watch  # noqa: E402  ACL-1862 G4
_active_publishers: dict[str, RpaPublisher] = {}
# Сколько профилей публикуют разом — по свободной памяти машины (ACL-1321).
# Задания сверх решения ждут в «queued» в порядке отправки; см. profile_slots.
# ACL-2113: окна, оставленные «для удобства», уступают место простоем (`_evict_kept_window`).
# ACL-3098: в ребёнке веб-режима (ACL_SLOT_COORDINATOR_URL) место выдаёт машинный координатор шлюза.
def _make_slots(remote: "Any" = None) -> ProfileSlots:
    """Очередь профилей этого процесса (фабрика — чтобы тесты проверяли настоящую проводку)."""
    return ProfileSlots(
        evictor=lambda job_id, label, profile, idle_s=0.0: _evict_kept_window(job_id, label, profile, idle_s),
        remote=remote,
        canceller=lambda job_id, why="ceiling": stop_job_and_close_profile(job_id, why),
        on_gone=lambda job_id, why="taken": _mark_taken(job_id))


_slots = _make_slots(remote_slots_from_env())
# ACL-1399: ключ отправки со страницы → задание. Publish, чей ответ потерялся
# (сервер был занят, «Failed to fetch»), страница повторяет с тем же ключом —
# и получает то же задание, а не второе на тот же аккаунт.
_request_jobs: dict[str, str] = {}
_request_locks: dict[str, threading.Lock] = {}
_guard_locks: dict[str, list[Any]] = {}  # ACL-2562: key -> [lock, users]
_request_lock = threading.Lock()
_REQUEST_KEYS_MAX = 500

# ── ACL-1614: Stop зависшего задания ───────────────────────────────────────
#: Сколько секунд поток задания может не отзываться на Stop, прежде чем задание
#: объявляется остановленным, место отдаётся очереди, а поток бросается.
CANCEL_DEADLINE_S = 60.0
#: Сколько секунд задание без новой строки телеметрии считается зависшим.
STEP_STUCK_S = 300.0
#: Как часто сторож смотрит на тишину задания.
_STUCK_POLL_S = 15.0
#: Конец потока задания: Event на задание. Сторож срока ждёт его.
_job_ended: dict[str, threading.Event] = {}


def _env_seconds(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, "").strip())
    except ValueError:
        return default
    return value if value > 0 else default


def _cancel_deadline_s() -> float:
    return _env_seconds("ACL_CANCEL_DEADLINE_S", CANCEL_DEADLINE_S)


def _step_stuck_s() -> float:
    return _env_seconds("ACL_STEP_STUCK_S", STEP_STUCK_S)


#: Задание в этих статусах держит аккаунт: второе на него не заводим (ACL-1603).
_LIVE_STATUSES = frozenset({"pending", "queued", "running", "cancelling"})


class DuplicateJobError(ValueError):
    """У аккаунта уже есть идущее или ждущее задание (ACL-1603)."""

    def __init__(self, account_label: str, job_id: str = "") -> None:
        super().__init__(f"{str(account_label).strip()} is already in the queue")
        self.account_label = account_label
        self.job_id = job_id


def _norm_account(label: Any) -> str:
    return str(label or "").strip().lower()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_mine(job_id: str) -> bool:
    """ACL-3603: the job was started by the person signed in now (every job in Web, where a workspace is one person's)."""
    with _jobs_lock:
        return _job_people.get(job_id, signed_in.current()) == signed_in.current()


def _person_of(job_id: str):
    """The files and the Hub key of the person who started the job, whoever is signed in now."""
    with _jobs_lock:
        person = _job_people.get(job_id)
    return contextlib.nullcontext() if person is None else signed_in.person_scope(person)


def _as_its_person(fn):
    @functools.wraps(fn)
    def wrapper(job_id: str, *args: Any, **kwargs: Any) -> Any:
        with _person_of(job_id):
            return fn(job_id, *args, **kwargs)

    return wrapper


@_as_its_person
def _record_history(job_id: str) -> None:
    """ACL-2292: append the ended job to publish_history.jsonl; never breaks the run."""
    try:
        from src.web import publish_history

        snap = get_job(job_id)
        if snap is not None:
            with _jobs_lock:
                grant = _job_grants.get(job_id)
            publish_history.record_job(snap, grant=grant)
    except Exception:
        logging.getLogger(__name__).warning("ACL-2292: publish history was not written", exc_info=True)


_FINISH_LOGGED: set[str] = set()


def _log_event(event_type: str, job_id: str, payload: dict[str, Any], *,
               account: str | None = None, campaign: str | None = None) -> None:
    """ACL-2347: событие в общий журнал; сбой журнала никогда не меняет ход задания."""
    try:
        from src.acl_event_log import emit

        emit(event_type, payload, job_id=job_id, account=account, campaign=campaign)
    except Exception:
        pass


def _log_job_finished(job_id: str) -> None:
    """`job.finished` ровно один раз на задание (его зовут три места завершения)."""
    try:
        with _jobs_lock:
            job = _jobs.get(job_id)
            if job is None or job_id in _FINISH_LOGGED:
                return
            if len(_FINISH_LOGGED) > 2000:
                _FINISH_LOGGED.clear()
            _FINISH_LOGGED.add(job_id)
            created, started, finished = job.get("created_at"), job.get("started_at"), job.get("finished_at")
            payload = {
                "status": job.get("status"), "cancelled": job.get("status") == "cancelled",
                "created_at": created, "started_at": started, "finished_at": finished,
                "duration_s": None,
            }
            account = job.get("account_label")
        try:
            begin = datetime.fromisoformat(started or created)
            payload["duration_s"] = round((datetime.fromisoformat(finished) - begin).total_seconds(), 1)
        except Exception:
            pass
        _log_event("job.finished", job_id, payload, account=account)
        try:
            from src.acl_event_log import wake_shipper

            wake_shipper()   # отправку делает фоновый поток, задание её не ждёт
        except Exception:
            pass
    except Exception:
        pass


def _abandoned(job_id: str) -> bool:
    """Задание брошено по сроку Stop: его поток больше ничего не пишет (ACL-1614).

    Звать под `_jobs_lock`.
    """
    job = _jobs.get(job_id)
    return job is None or bool(job.get("abandoned"))


def _append_creative_notice(job_id: str, note: str) -> None:
    with _jobs_lock:
        if _abandoned(job_id):
            return
        notices = _jobs[job_id].setdefault("creative_notices", [])
        if note not in notices:
            notices.append(note)


def _job_result_from_rpa(result: RpaPublishResult) -> dict[str, Any]:
    d = result.to_job_dict()
    d["ts"] = _now_iso()
    return d


def create_job(
    account_label: str,
    country: str,
    slots: list[dict[str, Any]],
    *,
    via_multilogin: bool = True,
    activate: bool = False,
    dry_run: bool = False,
    hand_off: bool = False,
    total: int | None = None,
    campaign_names: list[str] | None = None,
    reviewed: bool = False,
    review_refused: list[dict[str, Any]] | None = None,
    request_id: str = "",
    operational_grant=None,
) -> str:
    """Create a new publish job, store it, return its job_id."""
    if activate:
        raise ValueError("ACM is draft-only: live activation is disabled")
    from src.web import operational_auth, web_child
    if not web_child.is_web_child() and not use_rpa_publish():
        raise RuntimeError(
            "The legacy Meta API backend is disabled in the campaign-manager dashboard"
        )
    require_graph_creation()
    if web_child.is_web_child():
        from src.web import builder_access
        operational_grant = operational_grant or builder_access.account(account_label)
        operational_auth.revalidate(operational_grant, label=account_label)
    # Campaign-manager jobs always leave the verified draft open for a human.
    hand_off = True
    job_id = str(uuid.uuid4())
    with _jobs_lock:
        if _update_reserved:
            raise RuntimeError("ACM is restarting for an update. Wait until it returns before starting a campaign.")
        # ACL-1603: 05.10 второй «Publish all» поставил десять заданий на
        # аккаунты, у которых задания уже были. Проверка и вставка — под одним
        # замком, иначе два запроса разом прошли бы оба.
        for other in _jobs.values():
            if (other.get("status") in _LIVE_STATUSES
                    and _norm_account(other.get("account_label")) == _norm_account(account_label)):
                raise DuplicateJobError(account_label, str(other.get("job_id") or ""))
        if operational_grant is not None:
            _job_grants[job_id] = operational_grant
        if (person := signed_in.current()) or signed_in.tag():       # signed out is somebody too: not the next person
            _job_people[job_id] = person
        _jobs[job_id] = {
            "job_id": job_id,
            "plan_revision": hashlib.sha256(json.dumps(
                {"country": country, "slots": slots, "campaign_names": campaign_names},
                sort_keys=True, ensure_ascii=False, default=str,
            ).encode("utf-8")).hexdigest(),
            "account_label": account_label,
            "country": country,
            "via_multilogin": via_multilogin,
            "activate": activate,
            "dry_run": dry_run,
            "hand_off": hand_off,
            #: ACL-1856: the page's submit key; the durable operation journal binds it to the plan revision.
            "request_id": request_id,
            "backend": "api",
            "fb_backend": "api",
            # ACL-2353: задание создано из ревью (замороженные черновики); без ревью - False.
            "reviewed": bool(reviewed),
            # ACL-2562: campaigns refused by the review at the first request (name, code); a resend with the
            # same request key returns them unchanged.
            "review_refused": [dict(r) for r in (review_refused or [])],
            "status": "pending",
            "created_at": _now_iso(),
            "started_at": None,
            "finished_at": None,
            "results": [],
            "creative_notices": [],
            "errors": [],
            "total": total if total is not None else len(slots),
            # Имена кампаний в порядке сборки: по ним ящик билдера находит
            # строку кампании и ставит на неё точку состояния (ACL-1315).
            "campaign_names": list(campaign_names or []),
            "done_count": 0,
            "cancel_requested": False,
        }
        snapshot = _status_snapshot_locked(_jobs[job_id])
    # Reserve the account before I/O; a duplicate cannot invalidate it. Admit
    # only after durable invalidation, without holding up cancellation of other jobs.
    error = _persist_job(snapshot, state="running", begin=True)
    if error:
        with _jobs_lock:
            _jobs.pop(job_id)
            _job_grants.pop(job_id, None)
            _job_people.pop(job_id, None)
        raise RuntimeError(error)
    try:
        from src.acl_event_log.clean import plan_hash
        from src.acl_event_log.events import slots_brief

        _log_event("job.created", job_id, {
            "plan_revision": snapshot.get("plan_revision"), "plan_hash": plan_hash(country, slots),
            "total": total if total is not None else len(slots), "country": country,
            "dry_run": dry_run, "fb_backend": _fb_backend(), "reviewed": bool(reviewed),
            "campaign_names": list(campaign_names or []), "slots_brief": slots_brief(slots),
        }, account=account_label)
    except Exception:
        pass
    return job_id


@_as_its_person
def stop_job_and_close_profile(job_id: str, why: str = "ceiling", *, wait_s: float | None = None,
                               poll_s: float = 1.0,
                               run: "Callable[[Callable[[], None]], None] | None" = None) -> None:
    """ACL-3199 N1: место задания координатор не принял обратно — задание останавливается, а когда его
    поток вышел, профиль закрывается (обычная отмена окно оставляет). Закрытие — в своём потоке.

    `why == "profile_busy"`: тот же профиль уже ведёт другой сотрудник — окно не закрываем, иначе
    оборвали бы его работу; только останавливаем своё задание."""
    stopped = cancel_job(job_id)
    if not stopped.get("ok"):
        logging.getLogger(__name__).error(
            "Slot of %s was refused but it could not be stopped (%s); it runs outside the machine slot count",
            job_id, stopped.get("error"))
        return
    if why == "profile_busy":
        return
    deadline = time.monotonic() + (CANCEL_DEADLINE_S + 30.0 if wait_s is None else wait_s)

    def close_when_done() -> None:
        while time.monotonic() < deadline:
            with _jobs_lock:
                job = _jobs.get(job_id)
                active = job is not None and job.get("status") in _ACTIVE_STATUSES
            if not active:
                break
            time.sleep(poll_s)
        res = close_profile(job_id)
        if not res.get("ok"):
            logging.getLogger(__name__).error(
                "Could not close the profile of job %s after its slot was refused: %s", job_id,
                      res.get("code") or res.get("error"))

    (run or (lambda fn: threading.Thread(target=fn, daemon=True, name=f"slot-refused-{job_id[:8]}").start()))(
        close_when_done)


def cancel_job(job_id: str) -> dict[str, Any]:
    """Request cancellation of a running/pending job.

    Only signals (ACL-1614): the job thread notices the flag in its waits,
    unwinds and disconnects CDP itself; the Multilogin window stays open for
    the FB login check. A thread that does not react within the deadline is
    abandoned (`_abandon_job`).
    """
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is None:
            return {"ok": False, "error": "Job not found"}
        if job["status"] in ("done", "cancelled"):
            return {"ok": False, "error": f"Job already {job['status']}"}
        job["cancel_requested"] = True
        # Surface immediate feedback in the poll UI before the worker finishes.
        if job["status"] in ("pending", "queued", "running"):
            job["status"] = "cancelling"
        publisher = _active_publishers.get(job_id)
        # ACL-1614: срок на выход потока — один сторож на задание.
        watch = not job.get("cancel_watch")
        job["cancel_watch"] = True

    # Задание, ждущее места в очереди профилей, узнаёт об отмене сразу, а не
    # по таймеру. Вне замка заданий: очередь берёт его из-под своего.
    _slots.wake()

    if watch:
        threading.Thread(target=_enforce_cancel_deadline, args=(job_id,), daemon=True,
                         name=f"cancel-deadline-{job_id[:8]}").start()

    if publisher is not None:
        # ACL-1399: не в потоке вызывающего. Отмена рвёт CDP-соединение
        # задания: трогает его sync-Playwright из чужого потока и в конце
        # сбрасывает у ТЕКУЩЕГО потока отметку «идущий цикл asyncio»
        # (browser._reset_asyncio_running_loop). Вызванная из обработчика
        # запроса, она ломала сам цикл сервера — 29.09 12:54:59 лог полон
        # «loop … is not the running loop», и дешборд перестал отвечать.
        # Свой короткий поток: ответ «останавливаю» уходит сразу, что бы ни
        # делала отмена и сколько бы она ни ждала браузер. С ACL-1614 отмена
        # публикатора только ставит флаг и сама ничего не закрывает.
        threading.Thread(
            target=_cancel_publisher, args=(publisher,), daemon=True,
            name=f"cancel-{job_id[:8]}",
        ).start()

    return {"ok": True, "job_id": job_id}


def _cancel_publisher(publisher: RpaPublisher) -> None:
    try:
        publisher.cancel()
    except Exception:
        pass


@_as_its_person
def _enforce_cancel_deadline(job_id: str) -> None:
    """Ждать конца потока задания до срока; не дождались — бросить его."""
    ended = _job_ended.get(job_id)
    if ended is None or ended.wait(_cancel_deadline_s()):
        return
    _abandon_job(job_id)


def _claim_slot(job_id: str) -> bool:
    """Право решить судьбу места задания — одному: потоку или сроку Stop.

    Без этого брошенный поток, проснувшись, отпустил бы (или занял «как
    оставленное окно») место, которое очередь уже отдала другому.
    """
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is None or job.get("slot_settled"):
            return False
        job["slot_settled"] = True
        return True


def _abandon_job(job_id: str) -> bool:
    """Поток не ответил на Stop за срок: задание - `cancelled`, место свободно.

    Окно Multilogin остаётся открытым, профиль не трогаем. Поток остаётся
    демоном: соединение под ним никто не закрывает, поэтому он просто ждёт свой
    вызов CDP и не крутится. Проснувшись, ничего не пишет (`abandoned`).
    """
    step = ""
    _rt = None
    try:
        from src.fb_ads_rpa import run_telemetry as _rt

        seen = _rt.last_activity(job_id)
        step = seen[1] if seen else ""
    except Exception:
        pass
    step = step.replace("_", " ") if step else "an unknown step"
    # Ключ профиля — до замка заданий (читает карту аккаунтов) и ложится на
    # задание вместе с отметкой «брошено», чтобы ожидающие его видели сразу.
    with _jobs_lock:
        label0 = (_jobs.get(job_id) or {}).get("account_label", "")
    try:
        key = profile_key_for(label0)
    except Exception:
        key = None
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is None or job.get("abandoned") or job.get("status") in ("done", "cancelled"):
            return False
        job["profile_key"] = key
        job["abandoned"] = True
        job["status"] = "cancelled"
        job["finished_at"] = _now_iso()
        job["stuck_step"] = step
        job["errors"].append(
            f"Stopped by the user — the robot was stuck in {step}; "
            "the Multilogin window was left open")
        job.pop("queue", None)
        account_label = job.get("account_label", "")
        _active_publishers.pop(job_id, None)
        snapshot = _status_snapshot_locked(job)
    if _rt is not None:
        _rt.abandon_job(job_id)
    if _claim_slot(job_id):
        _slots.release(job_id)
    _slots.wake()
    _persist_job(snapshot, state="stopped")
    _record_history(job_id)
    _log_job_finished(job_id)
    # Замок профиля НЕ трогаем (решение по ревью PR #622, вариант (b)): зависший
    # поток, возможно, ещё держит браузер, и два робота на одном браузере
    # недопустимы. Задания того же профиля ждут, пока поток не выйдет сам
    # (`_wait_for_stopped_robot`); другие профили идут, место свободно.
    return True


def _stopped_robot_on(profile: str, job_id: str) -> bool:
    """На этом профиле есть брошенное, но ещё не вышедшее задание (ACL-1614)."""
    with _jobs_lock:
        # Ключ профиля записан на задание при отказе от него: карту аккаунтов с
        # диска каждые 0,25 с не читаем.
        others = [(jid, j.get("profile_key")) for jid, j in _jobs.items()
                  if jid != job_id and j.get("abandoned")]
    return any(key == profile and jid in _job_ended for jid, key in others)


def _wait_for_stopped_robot(job_id: str, profile: str) -> bool:
    """Ждать, пока брошенный робот этого профиля отпустит его. False — нас отменили.

    Показывает причину ожидания на задании. Замок профиля всё равно берётся
    потом обычным `with`: здесь только видимость и отмена.
    """
    shown = False
    while _stopped_robot_on(profile, job_id):
        if _is_cancelled(job_id):
            return False
        if not shown:
            shown = True
            with _jobs_lock:
                job = _jobs.get(job_id)
                if job is not None and not job.get("abandoned"):
                    view = _queue_view({"reason": "profile"})
                    view["hold"] = "stopped_robot"
                    job["queue"] = view
        time.sleep(0.25)
    if shown:
        with _jobs_lock:
            job = _jobs.get(job_id)
            if job is not None:
                job.pop("queue", None)
    return True


def _wait_for_profile_sync(job_id: str, account_label: str) -> bool:
    """ACL-2117: ждать конца паузы после остановки профиля ДО места в очереди. False — отменили.

    Ждать внутри `open_profile` значило бы держать место по памяти и замок профиля
    до 3 минут. Здесь, как у `_wait_for_stopped_robot`, ждём снаружи; причина видна
    на задании, Stop снимает ожидание. Профиль уже открыт (или закрывается) — не ждём:
    там решает `open_profile`. Только путь Graph API: у RPA своя остановка.
    """
    if _fb_backend() != "api":
        return True
    try:
        from src.analysis_agent import account_spend as _as
        from src.fb_api import profile as _fb_profile
        from src.fb_api import stop_log as _stop_log

        profile_id = (getattr(_as._entry_for(account_label), "profile_id", "") or "").strip()
        if not profile_id or _fb_profile.probe_local(profile_id)[0] != "none":
            return True
        if not _stop_log.refusal(profile_id):
            return True
    except Exception:  # noqa: BLE001 — не смогли узнать: ждать будет open_profile
        return True

    def _note(text: str) -> None:
        with _jobs_lock:
            job = _jobs.get(job_id)
            if job is None or job.get("abandoned"):
                return
            if text:
                view = _queue_view({"reason": "profile"})
                view["hold"] = "profile_sync"
                view["note"] = text
                job["queue"] = view
            else:
                job.pop("queue", None)

    why = _stop_log.wait_or_refusal(profile_id, on_wait=_note, cancelled=lambda: _is_cancelled(job_id))
    _note("")
    return why != _stop_log.CANCELLED_TEXT


def slots_snapshot() -> dict[str, Any]:
    """Сколько профилей разом разрешено сейчас, что идёт и что ждёт (ACL-1321)."""
    snap = _slots.snapshot()
    # ACL-1603: по аккаунту — идёт / ждёт памяти / ждёт места / ждёт профиль.
    with _jobs_lock:
        snap["accounts"] = [
            {"account": j.get("account_label"), "job_id": j.get("job_id"),
             "state": _account_state(j)}
            for j in _jobs.values() if j.get("status") in _LIVE_STATUSES
        ]
    return snap


def _account_state(job: dict[str, Any]) -> str:
    """running / waiting_memory / waiting_slot / waiting_profile — для дешборда."""
    if job.get("status") in ("running", "cancelling"):
        return "running"
    queue = job.get("queue") or {}
    return str(queue.get("state") or "waiting_slot")


def active_job_count() -> int:
    """Jobs still working. An ACL update restarts the server, and a restart in
    the middle of a run leaves a half-built campaign in Ads Manager with nobody
    watching — so the update button asks this first."""
    with _jobs_lock:
        return sum(
            1 for job in _jobs.values()
            if job.get("status") in {"pending", "queued", "running", "cancelling"}
        )


def publishing_busy() -> bool:
    """A publish job is live, or a job runs or waits in the profile queue.

    ACL-2260: the report must not start a rebuild of its own while this is true.
    ACL-2668: a profile window kept open after a publish or Check plan does not count:
    it neither defers the scheduled account reads nor the report rebuild.
    Cheap and non-blocking: two short locks, no snapshot of the queue decision.
    """
    return active_job_count() > 0 or _slots.working()


def profile_slots_held() -> bool:
    """A publish job is live, or a profile window (running or kept open) holds a queue entry.

    For work that needs the Multilogin connections themselves (log out, repair): a kept
    window is an open profile on that connection.
    """
    return active_job_count() > 0 or _slots.occupied()


def _slot_of(account_label: str) -> str:
    """Multilogin slot ("A"/"B") of an account from the account map; "" when unknown."""
    try:
        from src.fb_api import mlx_session

        return mlx_session.instance_of(account_label) if account_label else ""
    except Exception:  # noqa: BLE001
        return ""


def slot_work(instance: str) -> tuple[list[str], list[str]]:
    """Work on one Multilogin slot: (running work, accounts with a kept window).

    Running work is a publish or Check plan job that is not finished, as
    "<account> (publish)". A window kept open after work holds no one: Log out
    closes it itself (`close_kept_window`). The other slot's work is not counted.
    """
    want = str(instance or "").strip().upper()
    with _jobs_lock:
        jobs = [(str(j.get("account_label") or ""), bool(j.get("dry_run")))
                for j in _jobs.values() if j.get("status") in _ACTIVE_STATUSES]
    busy = [f"{label} ({'Check with Meta' if dry else 'publish'})"
            for label, dry in jobs if _slot_of(label) == want]
    kept = [label for label in _slots.kept_labels() if _slot_of(label) == want]
    return busy, kept


def profile_in_use(profile: str, since: str = "") -> bool:
    """Строит ли робот кампании в этом профиле Multilogin (ACL-1379).

    Занятым считается задание в любом незавершённом статусе — и ждущее в
    очереди тоже: оно придёт в этот же браузер. С `since` (время ISO, как у
    `_now_iso`) занятым считается и задание, закончившееся после этого
    момента: выключение, прождавшее замок профиля всю публикацию, не должно
    потом нажимать так, будто её не было.

    Профиль сравнивается тем же правилом, что берёт замок (`profile_key_for`).
    """
    want = str(profile or "").strip()
    if not want:
        return False
    with _jobs_lock:
        jobs = [dict(job) for job in _jobs.values()]
    for job in jobs:
        active = job.get("status") in {"pending", "queued", "running", "cancelling"}
        recent = bool(since) and str(job.get("finished_at") or "") >= since
        if (active or recent) and profile_key_for(str(job.get("account_label") or "")) == want:
            return True
    return False


def reserve_update() -> bool:
    """Atomically refuse active jobs and block new jobs until restart."""
    global _update_reserved
    with _jobs_lock:
        if _update_reserved or any(job.get("status") in {"pending", "queued", "running", "cancelling"}
                                   for job in _jobs.values()):
            return False
        _update_reserved = True
        return True


def release_update() -> None:
    global _update_reserved
    with _jobs_lock:
        _update_reserved = False


def _is_cancelled(job_id: str) -> bool:
    with _jobs_lock:
        job = _jobs.get(job_id)
        return bool(job and job.get("cancel_requested"))


def _teach_of(job_id: str, account_label: Any) -> dict[str, Any]:
    """Teach state of one job for the poll answer (ACL-1142)."""
    try:
        from src.fb_ads_rpa import pacing

        state = pacing.get_teach_state(job_id)
    except Exception:
        state = {"waiting": False, "step": ""}
    return {
        "waiting": bool(state.get("waiting")),
        "step": str(state.get("step") or ""),
        "account_label": str(account_label or ""),
    }


def has_live_job(job_id: str) -> bool:
    with _jobs_lock:
        return job_id in _jobs


def authorize_job(job_id: str, account_label: str = ""):
    from src.web import operational_auth, web_child
    if not web_child.is_web_child():
        return None
    with _jobs_lock:
        job = _jobs.get(job_id)
        grant = _job_grants.get(job_id)
        label = str((job or {}).get("account_label") or "")
    if not label or grant is None:
        raise operational_auth.Denied(404, "No current named authorization for this job.")
    if account_label and operational_auth.account_key(account_label) != operational_auth.account_key(label):
        raise operational_auth.Denied(403, "The saved request belongs to another account.")
    operational_auth.revalidate(grant, label=label, projection=False)
    return grant


def get_job(job_id: str) -> dict[str, Any] | None:
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is None:
            return None
        # Deep-copy mutable lists so callers see a stable snapshot
        snap = dict(job)
        snap["results"] = list(job["results"])
        snap["errors"] = list(job["errors"])
        snap["error_details"] = list(job.get("error_details") or [])
        snap["creative_notices"] = list(job.get("creative_notices", []))
        snap["campaign_names"] = list(job.get("campaign_names", []))
        snap["review_refused"] = [dict(r) for r in (job.get("review_refused") or [])]
        if isinstance(job.get("queue"), dict):
            snap["queue"] = dict(job["queue"])
        # ACL-1142: ждёт ли ЭТО задание клика человека (teach) и чей аккаунт.
        snap["teach"] = _teach_of(job_id, snap.get("account_label"))
        expected = int(snap.get("total") or 0)
        if snap.get("fb_backend") == "api":
            snap["campaign_progress"] = _verified_campaign_progress(snap)
        snap["publishable"] = (
            snap.get("status") == "done"
            and expected > 0
            and int(snap.get("done_count") or 0) == expected
            and len(snap["results"]) == expected
            and not snap["errors"]
            and all(_result_is_publishable(result) for result in snap["results"])
        )
        return snap


def _runs_the_loop_here() -> bool:
    """True when this thread is the one running the asyncio loop it is marked with."""
    try:
        import asyncio.events as _ae

        loop = _ae._get_running_loop()
    except Exception:
        return False
    return (loop is not None and loop.is_running()
            and getattr(loop, "_thread_id", None) == threading.get_ident())


def _clear_inherited_asyncio_loop() -> None:
    """Clear asyncio running-loop marks before sync Playwright in a worker thread.

    Also stop any leaked sync Playwright driver from a prior failed CDP attach
    in this thread (that leaves get_running_loop() returning a running loop and
    triggers 'Playwright Sync API inside the asyncio loop' on the next start).

    ACL-1380: never on the thread that actually runs the loop. Clearing the
    mark there is exactly how the server died on 14.09/22.09/29.09: every next
    task step fails with «loop … is not the running loop» and /health stops
    answering while the process stays alive. An inherited mark in a worker
    points to the server's loop running on ANOTHER thread — that one is ours
    to clear.
    """
    if _runs_the_loop_here():
        logging.getLogger(__name__).error("ACL-1380: refused to clear the asyncio loop mark on the "
                   "thread that runs it (%s)", threading.current_thread().name)
        return
    try:
        from src.fb_ads_rpa.browser import _reset_asyncio_running_loop, _stop_thread_playwright

        _stop_thread_playwright()
        _reset_asyncio_running_loop()
    except Exception:
        try:
            import asyncio
            import asyncio.events as _ae

            _rl = getattr(_ae, "_running_loop", None)
            if _rl is not None and hasattr(_rl, "set"):
                _rl.set(None)
            elif _rl is not None and hasattr(_rl, "loop_pid"):
                _rl.loop_pid = (None, None)
            setter = getattr(_ae, "_set_running_loop", None)
            if callable(setter):
                setter(None)
        except Exception:
            pass


@contextlib.contextmanager
def _watch_screen_lock(job_id: str):
    """Remember a local session lock observed while this job is working.

    Sample every fifteen seconds; unknown/unavailable probes are not evidence
    of a lock. No network or live browser operations are used here.
    """
    stop = threading.Event()

    def look() -> None:
        try:
            from src.fb_ads_rpa.run_telemetry import screen_locked
        except Exception:
            return
        while not stop.is_set():
            try:
                if screen_locked() is True:
                    with _jobs_lock:
                        job = _jobs.get(job_id)
                        if (not stop.is_set() and job is not None
                                and job.get("status") in {"running", "cancelling"}):
                            job["screen_was_locked"] = True
                    return          # узнали — больше смотреть незачем
            except Exception:
                return
            stop.wait(15.0)

    try:
        watcher = threading.Thread(target=look, daemon=True, name=f"screenlock-{job_id[:8]}")
        watcher.start()
    except Exception:
        # Monitoring is optional; inability to create its thread must not
        # strand a running job before RPA starts.
        stop.set()
    try:
        yield
    finally:
        # Serialize exit with the write above. A delayed OS probe must never
        # add a warning after the job or this monitoring scope has finished.
        with _jobs_lock:
            stop.set()


@_as_its_person
def _run_job(job_id: str, slots: list[dict[str, Any]], **kwargs: Any) -> None:
    """Runs in a daemon thread. Updates _jobs[job_id] as it progresses.

    ACL-1614: обёртка отмечает конец потока (по нему сторож срока Stop понимает,
    что бросать нечего) и ловит `JobCancelled`, долетевший до самого верха.
    """
    from src.web import operational_auth
    ended = _job_ended.setdefault(job_id, threading.Event())
    try:
        # ACL-2790: Publish стоит в очереди на аккаунте с отправки — профиль после чтения не закрывается.
        from src.analysis_agent import account_spend as _as

        with operational_auth.job_grant(kwargs.pop("operational_grant", None)), _as.action_queued(str(kwargs.get("account_label") or "")):
            _run_job_inner(job_id, slots, **kwargs)
    except job_cancel.JobCancelled:
        with _jobs_lock:
            live = not _abandoned(job_id)
            if live:
                _jobs[job_id]["errors"].append("Stopped by the user")
        if live:
            _finish(job_id, cancelled=True)
    except operational_auth.Denied as exc:
        _fatal(job_id, str(exc))
    except ProfileLeaseError as exc:
        _fatal(job_id, str(exc), exc)
    finally:
        job_cancel.unbind()
        ended.set()
        _job_ended.pop(job_id, None)


def _run_job_inner(
    job_id: str,
    slots: list[dict[str, Any]],
    *,
    account_label: str,
    country: str,
    via_multilogin: bool,
    activate: bool,
    dry_run: bool = False,
    hand_off: bool = False,
    frozen_drafts: list[Any] | None = None,
    review: dict[str, Any] | None = None,
    builder_forms: dict[str, dict] | None = None,
) -> None:
    # Must be first: clear any asyncio event loop inherited from the parent
    # async handler (Python 3.14+ ContextVar propagation via threading.Thread).
    _clear_inherited_asyncio_loop()
    from src.web import operational_auth
    if activate:
        raise operational_auth.Denied(403, "ACM is draft-only: live activation is disabled.")
    require_graph_creation()
    operational_auth.revalidate_job(account_label)

    # An old queue entry must never be reinterpreted as authorization for a new Graph write.
    with _jobs_lock:
        backend = _jobs[job_id].get("fb_backend")
    if backend != "api":
        raise operational_auth.Denied(409, "Legacy or unknown campaign job; reconcile its result before creating a new draft.")

    # One publish at a time PER PROFILE. Until 2026-09-16 this was one at a
    # time per process (2026-07-31: "parallel profiles are a later,
    # deliberate step"); the owner took that step in acl-1210. Two accounts
    # on two profiles run at once, each in its own thread with its own
    # Playwright; two jobs on the same profile still queue here in "queued"
    # until the first finishes — never two drivers on one browser. The lease
    # is held for the WHOLE run, not just the status flip.
    #
    # ACL-1321: и не больше профилей разом, чем тянет память машины. Место
    # даёт `_slots` (в порядке отправки; задание на занятый профиль ждёт свой
    # профиль, не держа места), замок профиля берётся уже с местом.
    with _jobs_lock:
        job = _jobs[job_id]
        if job.get("status") == "pending":
            job["status"] = "queued"
        job["queued_at"] = _now_iso()
        first_campaign = next(iter(job.get("campaign_names") or []), "")
        queued_snapshot = _status_snapshot_locked(job) if job_id in _job_grants else None
    if queued_snapshot is not None:
        _record_operational_job(queued_snapshot)
    # Каждая строка телеметрии этого потока несёт номер задания — по нему
    # точка сборки берёт только свои строки (ACL-1315). С начала ожидания:
    # строка очереди тоже его.
    try:
        from src.fb_ads_rpa import run_telemetry as _rt

        _rt.set_current_job(job_id)
    except Exception:
        _rt = None

    def _show_wait(verdict: dict[str, Any]) -> None:
        with _jobs_lock:
            job = _jobs.get(job_id)
            if job is not None and not job.get("abandoned"):
                job["queue"] = _queue_view(verdict)
        # ACL-1424: каждое решение «ждать» — в телеметрию (свободно, замер, итог).
        _record_slot_decision(_rt, first_campaign, account_label, verdict)

    profile = profile_key_for(account_label)
    # ACL-1614: профиль с брошенным, ещё не вышедшим роботом ждём ДО места в
    # очереди: зависший профиль не должен занимать место и стопорить остальные
    # аккаунты (ревью PR #622, R2-B1). Ожидание видно на задании и снимается Stop.
    while True:
        if not _wait_for_stopped_robot(job_id, profile) or not _wait_for_profile_sync(job_id, account_label):
            with _jobs_lock:
                _jobs[job_id].pop("queue", None)
            _finish(job_id, cancelled=True)
            return
        grant = _slots.acquire(
            job_id,
            profile,
            cancelled=lambda: _is_cancelled(job_id),
            on_wait=_show_wait,
        )
        if grant is None:
            with _jobs_lock:
                _jobs[job_id].pop("queue", None)
            _finish(job_id, cancelled=True)
            return
        # Робота бросили, пока мы стояли в очереди за местом: место отдаём
        # обратно и ждём его выхода снаружи очереди.
        if _stopped_robot_on(profile, job_id):
            _slots.release(job_id)
            continue
        break
    try:
        operational_auth.revalidate_job(account_label)
        with _jobs_lock:
            _jobs[job_id].pop("queue", None)
            _jobs[job_id]["slot_wait_s"] = grant["waited_s"]
            # ACL-1642: пропущено вперёд головы очереди, ждавшей память.
            # Ставим каждый раз: повторная выдача места (ACL-1614) может быть уже не «вперёд».
            _jobs[job_id]["started_ahead"] = bool(grant["decision"].get("started_ahead"))
            # ACL-2113: задание взяло уже открытое окно (без перезапуска); окно «на
            # проверку» остаётся таким и после этого задания.
            if grant.get("reused_kept"):
                _jobs[job_id]["reused_kept"] = str(grant["reused_kept"])
        for closed in grant.get("closed_for_room") or []:
            _append_creative_notice(job_id, room_notice(closed.get("label") or "a kept window"))
        # Сколько задание ждало места и почему его пустили — в телеметрию.
        if _rt is not None:
            try:
                _rt.record("job_phase", True, campaign=first_campaign, note="slot_queue",
                           duration_s=float(grant["waited_s"]),
                           diag={"account": account_label,
                                 # ACL-1642: был ли профиль уже открыт и пошло ли вперёд очереди.
                                 "profile_open": bool(grant["decision"].get("profile_open")),
                                 "started_ahead": bool(grant["decision"].get("started_ahead")),
                                 "decision": _decision_for_telemetry(grant["decision"]),
                                 "first_hold": (_decision_for_telemetry(grant["first_hold"])
                                                if grant["first_hold"] else None)})
            except Exception:
                pass
        with _publish_serial(profile, cancelled=lambda: _is_cancelled(job_id)), _leak_watch(profile, "publish"), target_activity(
                profile, cancelled=lambda: _is_cancelled(job_id)):
            if _is_cancelled(job_id):
                _finish(job_id, cancelled=True)
                return
            with _jobs_lock:
                if _abandoned(job_id):
                    return
                _jobs[job_id]["status"] = "running"
                _jobs[job_id]["started_at"] = _now_iso()
                running_snapshot = _status_snapshot_locked(_jobs[job_id]) if job_id in _job_grants else None
            operational_auth.revalidate_job(account_label)
            if running_snapshot is not None:
                _record_operational_job(running_snapshot)
            _start_stuck_watch(job_id, account_label)

            require_graph_creation()
            # Заблокированный экран останавливает сборку: система уходит на
            # защищённый рабочий стол, браузер перестаёт получать время, и
            # креатив, который грузится 74 секунды, грузился 42 минуты. Пока
            # работа идёт, просим не гасить экран; просьба снимается сама,
            # чем бы работа ни кончилась. Держится она вокруг ВСЕЙ работы, а
            # не вокруг шага: прерывать нельзя всю. Очередь в это время ждёт
            # снаружи — держать экран ради ожидания незачем.
            with keep_display_awake(account_label), _watch_screen_lock(job_id):
                # ACL-1761: Graph API only; everything is created PAUSED.
                from src.fb_api import warm as _warm

                with _warm.job_wait(lambda: _is_cancelled(job_id),
                                    lambda view: _show_resource_wait(job_id, account_label, view)):
                    from src.fb_api import account_blocks as _blocks

                    with _blocks.problem_action("publish"):
                        _run_api(job_id, slots, account_label=account_label, country=country,
                                 dry_run=dry_run, frozen_drafts=frozen_drafts, review=review,
                                 **({"builder_forms": builder_forms} if builder_forms else {}))
                return
    finally:
        # ACL-1603: окно профиля, оставленное открытым на проверку, продолжает
        # держать место, пока его не закроют (`close_profile`, кнопка Close
        # profile, мягкая остановка): иначе очередь пускала бы третий и
        # четвёртый Mimic поверх двух забытых окон.
        # ACL-1614: решает место либо этот поток, либо срок Stop (`_abandon_job`),
        # но не оба: брошенный поток, проснувшись, места не трогает.
        if _claim_slot(job_id):
            with _jobs_lock:
                job = _jobs.get(job_id) or {}
                # ACL-1784: API-задание само решило, что смотреть нечего (`review_window`
                # False) — место отпускаем, даже если профиль остался открытым.
                left_open = (not bool(job.get("profile_closed"))
                             and job.get("review_window") is not False)
            if left_open and _job_ran_in_browser(job_id):
                # ACL-2549: окно с проблемой аккаунта места не занимает (ACL-2686) — и после
                # окна на проверке тоже: проблема одного аккаунта не задерживает других.
                kind = (KEPT_PROBLEM if job.get("kept_kind") == KEPT_PROBLEM
                        else KEPT_CONVENIENCE if job.get("kept_kind") == KEPT_CONVENIENCE
                        and job.get("reused_kept") != KEPT_REVIEW else KEPT_REVIEW)
                _slots.keep(job_id, account_label, kind)
            else:
                _slots.release(job_id)


def _load_sleep(seconds: float) -> None:
    time.sleep(seconds)


def _publish_pending(job_id: str, publisher: Any, account_label: str, pending: list[Any]) -> None:
    """Campaigns one by one; `pending` keeps the ones not finished (the caller marks them if the job ends early).

    ACL-2299 (B2): a tab that stayed silent past the patient wait on a busy machine, with nothing written for
    the current campaign, gets the ACL-2262 replacement tab once; if that one freezes too, the job goes back
    to the queue (yellow, the same wait and backoff as ACL-2283) and starts again with the campaigns that are
    left - no attempt limit while the machine is busy, Stop cancels. After a write nothing is replaced or
    resent: the stop stays (the reconcile / "Publish again" path of the caller).

    ACL-2316: the tab also waits the short `ACL_READ_IDLE_WAIT_S` (75 s) on a machine that is not busy; the
    same one replacement follows, but if it freezes too on a non-busy machine the stop and the ACL-2262 pause
    stand (no requeue).
    """
    replaced = False
    resumed = False         # ACL-2345: one automatic resume per job
    requeues = 0
    clean = True            # ACL-2250: no campaign of the job stopped or failed
    from src.web import operational_auth
    while pending:
        operational_auth.revalidate_job(account_label)
        if _is_cancelled(job_id):
            raise job_cancel.JobCancelled()
        draft = pending[0]
        before = int(getattr(publisher, "writes", 0) or 0)
        stop_before = getattr(publisher, "stop", None)
        try:
            res = publisher.publish_draft(draft)
        except BaseException as exc:
            # ACL-2345: a tab stop raised out of the campaign gets the one automatic resume too.
            if (not resumed and getattr(publisher, "stop", None) is exc
                    and not isinstance(exc, job_cancel.JobCancelled)
                    and _auto_resume(job_id, publisher, account_label, None, before, pending)):
                resumed = True
                replaced = False
                continue
            pending.pop(0)          # it may have written: never reported as "not started"
            raise
        frozen = getattr(publisher, "frozen_before_write", None)
        now_stop = getattr(publisher, "stop", None)
        # only a stop that came up DURING this campaign counts (an older one just makes it "not started")
        if frozen is None or now_stop is stop_before or not frozen(before):
            if now_stop is not None and now_stop is not stop_before and not resumed and _auto_resume(
                    job_id, publisher, account_label, res, before, pending):
                resumed = True      # ACL-2345: the same campaign runs again; what exists is reused
                replaced = False
                continue
            clean = clean and _result_clean(res)
            _append_result(job_id, res)
            pending.pop(0)
            replaced = False
            continue
        if not replaced:
            replaced = True
            load = publisher.drop_frozen_tab()
            _record_tab_requeue(job_id, account_label, "replace_tab", load, 0)
            _open_with_load_requeue(job_id, publisher, account_label)      # ACL-2262: a fresh tab
            continue
        from src.web import publish_api

        if not publish_api._tab_load(getattr(publisher, "stop", None)).get("busy"):
            # ACL-2316: the replacement tab froze too on a machine that is NOT busy: no queue wait. The stop
            # stands and the ACL-2262 full pause applies; the campaigns left are shown as "not started".
            if not resumed and _auto_resume(job_id, publisher, account_label, res, before, pending):
                resumed = True      # ACL-2345
                replaced = False
                continue
            clean = clean and _result_clean(res)
            _append_result(job_id, res)
            pending.pop(0)
            replaced = False
            continue
        requeues += 1
        load = publisher.drop_frozen_tab(clear_pause=True)
        snap = {"reasons": ["tab_silent_busy"], "cpu_pct": load.get("cpu_pct"),
                "used_pct": load.get("memory_pct")}
        rq = publish_api.LoadRequeue("the Ads Manager tab did not answer; the job waits for the machine",
                                     "page_unresponsive", snap)
        _record_tab_requeue(job_id, account_label, "requeue", load, requeues)
        if not _wait_out_machine_load(job_id, account_label, publisher, rq, requeues):
            raise job_cancel.JobCancelled()
        replaced = False
        _open_with_load_requeue(job_id, publisher, account_label)
    finish = getattr(publisher, "finish_name_records", None)
    if clean and finish is not None:
        finish()            # ACL-2250: the whole job ended without a stop or failure: its name records are done


def _result_clean(res: dict[str, Any]) -> bool:
    """ACL-2250: a campaign result that does not keep the job's name records alive (readback mismatches count as done)."""
    return not res.get("error") and not res.get("not_started")


AUTO_RESUME_WAIT_ENV = "ACL_AUTO_RESUME_WAIT_S"
AUTO_RESUME_WAIT_S = 600.0
AUTO_RESUME_TEXT = "Paused: the computer is short of memory, will continue by itself"


def _auto_resume_wait_s() -> float:
    return _env_seconds(AUTO_RESUME_WAIT_ENV, AUTO_RESUME_WAIT_S)


def _memory_admits() -> tuple[bool, float | None]:
    """ACL-2345: would the memory admission check (`ACL_MEMORY_MAX_USED_PCT`) start a profile now? Local reading only."""
    from src.web import profile_slots as _ps

    memory = _ps.read_memory()
    if memory is None:
        return True, None
    keep = _ps.keep_free_mb(memory.total_mb, _ps.load_settings())
    return memory.available_mb >= keep, round(_ps.used_pct(memory), 1)


def _auto_resume(job_id: str, publisher: Any, account_label: str, res: dict[str, Any] | None, before: int,
                 pending: list[Any] | None = None) -> bool:
    """ACL-2345: a publish that stopped on a dead tab (`page_unresponsive` / `page_failed`) closes its profile, waits
    until memory admits a new one and runs the same campaign again - once per job. True - the caller runs it again.

    Never for an unknown write, a login / checkpoint / account-level stop, a readback mismatch or an owner Stop (the
    publisher decides, `auto_resume_refusal`). Nothing is resent: the rerun reuses what exists. A refusal or a wait
    that ran out leaves the stop exactly as it was, so the job ends with its normal stop text.
    """
    from src.web import operational_auth
    operational_auth.revalidate_job(account_label)
    refusal_of = getattr(publisher, "auto_resume_refusal", None)
    if refusal_of is None:
        return False
    stop = getattr(publisher, "stop", None)
    kind = str(getattr(stop, "kind", "") or "")
    load = dict(getattr(stop, "tab_load", None) or {})
    try:
        refusal = str(refusal_of(before, res) or "")
    except Exception:  # noqa: BLE001
        refusal = "check_failed"
    if not refusal and _is_cancelled(job_id):
        refusal = "owner_stop"
    began = time.monotonic()
    diag: dict[str, Any] = {"account": account_label, "stop": kind, "waited_s": 0.0,
                            "memory_pct": load.get("memory_pct"), "cpu_pct": load.get("cpu_pct"),
                            "resumed": False, "refused_reason": refusal or None}

    def _row() -> None:
        try:
            from src.fb_ads_rpa import run_telemetry as _rt

            diag["waited_s"] = round(time.monotonic() - began, 1)
            with _jobs_lock:
                campaign = next(iter((_jobs.get(job_id) or {}).get("campaign_names") or []), "")
            _rt.record("job_phase", True, campaign=campaign, note="auto_resume", diag=dict(diag))
        except Exception:  # noqa: BLE001
            pass

    if refusal:
        _row()
        return False
    with _jobs_lock:
        job = _jobs.get(job_id)
        refused = job is None or bool(job.get("auto_resumed"))
        if not refused:
            job["auto_resumed"] = True      # claimed before anything is closed: a second stop never resumes
    if refused:
        diag["refused_reason"] = "already_resumed"
        _row()
        return False
    ok = False
    try:
        publisher.close()                    # our tab; the stop stays on the publisher until the rerun starts
        closed = _stop_idle_profile(account_label, profile_key_for(account_label), strict=True,
                                    busy_msg="A run is using this profile.")
        if not closed.get("ok"):
            diag["refused_reason"] = "close_failed"
            return False
        with _jobs_lock:
            if job_id in _jobs:
                _jobs[job_id]["profile_closed"] = True
        limit = _auto_resume_wait_s()
        while True:
            if _is_cancelled(job_id) or publisher.cancelled():
                diag["refused_reason"] = "owner_stop"
                return False
            admits, used = _memory_admits()
            if used is not None:
                diag["memory_pct"] = used
            if admits:
                break
            if time.monotonic() - began >= limit:
                diag["refused_reason"] = "wait_timeout"
                return False
            _show_resource_wait(job_id, account_label, {"hold": "auto_resume", "used_pct": used,
                                                         "max_used_pct": None})
            _load_sleep(2.0)
        ok = True
    finally:
        _show_resource_wait(job_id, account_label, None)
        if not ok:
            _row()
    publisher.drop_frozen_tab(clear_pause=True)     # stop cleared; the next `open` brings a fresh profile and tab
    publisher.auto_resumed = True
    with _jobs_lock:
        if job_id in _jobs:
            _jobs[job_id]["profile_closed"] = False
    diag["resumed"] = True
    diag["refused_reason"] = None
    _row()
    try:
        _open_with_load_requeue(job_id, publisher, account_label)
    except BaseException:
        # The reopen failed (or Stop came): the first attempt may have written. Report what it did instead of
        # letting `_mark_not_started` say "Nothing was created", then let the failure go on.
        diag["resumed"] = False
        diag["refused_reason"] = "reopen_failed"
        _row()
        if res is not None:
            _append_result(job_id, res)
        if pending:
            pending.pop(0)
        raise
    return True


def _record_tab_requeue(job_id: str, account_label: str, note: str, load: dict[str, Any], attempt: int) -> None:
    try:
        from src.fb_ads_rpa import run_telemetry as _rt

        _rt.record("job_phase", True, note=f"tab_{note}", diag={
            "account": account_label, "attempt": attempt, "cpu_pct": load.get("cpu_pct"),
            "memory_pct": load.get("memory_pct"), "page_count_after": load.get("page_count_after")})
    except Exception:  # noqa: BLE001
        pass


def _mark_not_started(job_id: str, pending: list[Any], *, cancelled: bool) -> None:
    """ACL-2299 (B2): campaigns the job never began (it stopped earlier) are listed as "not started", not failed."""
    if cancelled or not pending:
        return
    from src.web import publish_api

    with _jobs_lock:
        job = _jobs.get(job_id) or {}
        have = {str(r.get("campaign_name") or "") for r in (job.get("results") or [])}
    for draft in list(pending):
        name = str(getattr(draft, "name", "") or "")
        if name in have:
            continue
        _append_result(job_id, publish_api.result_dict(
            publish_api.Outcome(campaign_name=name), not_started=True,
            error="Not started: the job stopped before this campaign. Nothing was created for it."))
    pending.clear()


def _open_with_load_requeue(job_id: str, publisher: Any, account_label: str) -> None:
    """ACL-2283: open the profile; a start that failed because the machine is loaded is tried again.

    A page that does not answer on the first start, or a profile that closed while the action was
    starting, on a loaded machine (`publish_api.LoadRequeue`) puts the job back in the queue - yellow,
    waiting, with the live CPU / memory numbers. It starts again when the load drops, as long as it
    takes: there is no attempt limit; Stop cancels it. Nothing was sent to Meta (`publisher.writes == 0`
    is checked before every wait); any other failure, and every failure on an idle machine, stops as
    before. The wait uses only local CPU and memory readings; no account is polled.
    """
    from src.web import publish_api

    attempt = 0
    from src.web import operational_auth
    while True:
        operational_auth.revalidate_job(account_label)
        try:
            publisher.open(account_label)
            return
        except publish_api.LoadRequeue as rq:
            if int(getattr(publisher, "writes", 0) or 0) > 0:
                raise
            attempt += 1
            try:
                publisher.close()           # drop the half-open tab; the profile itself is not touched
            except Exception:  # noqa: BLE001
                pass
            if not _wait_out_machine_load(job_id, account_label, publisher, rq, attempt):
                raise job_cancel.JobCancelled()


def _wait_out_machine_load(job_id: str, account_label: str, publisher: Any, rq: Any, attempt: int) -> bool:
    """Wait (queued, cancellable) until the load that failed the start has cleared; False - Stop pressed."""
    from src.fb_api import warm as _warm

    try:
        from src.fb_ads_rpa import run_telemetry as _rt
    except Exception:  # noqa: BLE001
        _rt = None
    reg = _warm.registry()
    pid = str(getattr(publisher, "_session_profile_id", "") or "")
    snap = dict(rq.snapshot)
    if _rt is not None:
        try:
            with _jobs_lock:
                campaign = next(iter((_jobs.get(job_id) or {}).get("campaign_names") or []), "")
            _rt.record("job_phase", True, campaign=campaign, note="load_requeue",
                       diag={"account": account_label, "code": rq.code, "attempt": attempt,
                             "reasons": list(snap.get("reasons") or []), "cpu_pct": snap.get("cpu_pct"),
                             "available_mb": snap.get("available_mb"), "need_mb": snap.get("need_mb")})
        except Exception:  # noqa: BLE001
            pass
    began = time.monotonic()
    # ACL-2283 (C): the pause before the next start grows 15, 30, 60 ... s up to 5 min, so a profile that keeps
    # closing right after it starts is never restarted in a tight loop (the owner's restart cooldown is 0).
    backoff = min(_warm.LOAD_BACKOFF_CAP_S, _warm.LOAD_BACKOFF_FIRST_S * (2 ** max(0, attempt - 1)))
    try:
        while True:
            if _is_cancelled(job_id):
                return False
            snap = reg.load_snapshot(pid)
            pause = float(reg.restart_wait_s(pid)) if pid else 0.0
            waited = time.monotonic() - began
            # ACL-2676: the CPU reading no longer holds a restart; only warming profiles and memory do.
            held = [r for r in (snap.get("reasons") or []) if r != "cpu_high"]
            if waited >= backoff and pause <= 0 and (
                    not held or waited >= max(backoff, _warm.LOAD_BACKOFF_CAP_S)):
                return True
            _show_resource_wait(job_id, account_label, {
                "hold": "machine_busy", "cpu_pct": snap.get("cpu_pct"), "cpu_level": snap.get("cpu_level"),
                "available_mb": snap.get("available_mb"), "used_pct": snap.get("used_pct"),
                "running": snap.get("running"), "restart_wait_s": round(max(pause, backoff - waited)),
                "attempt": attempt + 1})
            _load_sleep(2.0)
    finally:
        _show_resource_wait(job_id, account_label, None)


def _show_resource_wait(job_id: str, account_label: str, view: dict[str, Any] | None) -> None:
    """ACL-2278: a running job waits for memory or the account gate - show it queued, with live numbers.

    `view` None - the wait is over: the job is running again. Local data only; no account is touched.
    """
    closable: list[str] = []
    # The silence watcher measures idle time from the last telemetry row: a wait is activity, not
    # silence. Every look keeps the job "alive"; the end of the wait writes a row with its length.
    try:
        from src.fb_ads_rpa import run_telemetry as _rt

        _rt.beat()
    except Exception:  # noqa: BLE001
        _rt = None
    if view is not None:
        own = str(account_label or "").strip().lower()
        closable = [a for a in _slots.kept_labels() if a.strip().lower() != own]
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is None or job.get("abandoned"):
            return
        if view is None:
            since = job.pop("resource_wait", None)
            spans = job.pop("resource_holds", [])
            if since:
                hold = str((job.pop("queue", None) or {}).get("hold") or "")
                if job.get("status") == "queued":
                    job["status"] = "running"
                waited = round(time.monotonic() - float(since), 1) if since is not True else 0.0
                campaign = next(iter(job.get("campaign_names") or []), "")
                # Причина могла смениться за ожидание: сколько секунд длилась каждая.
                ends = [at for _why, at in spans[1:]] + [time.monotonic()]
                holds = [{"why": why, "s": round(end - at, 1)} for (why, at), end in zip(spans, ends)]
                ended = True
            else:
                ended = False
            if ended and _rt is not None:
                try:
                    _rt.record("job_phase", True, campaign=campaign, note="resource_wait",
                               duration_s=waited,
                               diag={"account": account_label, "hold": hold, "holds": holds})
                except Exception:  # noqa: BLE001
                    pass
            return
        queue = _queue_view({"reason": view.get("hold"), **{k: v for k, v in view.items() if k != "hold"}})
        queue["closable_accounts"] = closable
        job["queue"] = queue
        started = not job.get("resource_wait")
        job["resource_wait"] = job.get("resource_wait") or time.monotonic()
        why = str(view.get("why") or view.get("hold") or "")
        spans = job.setdefault("resource_holds", [])
        if not spans or spans[-1][0] != why:
            spans.append([why, time.monotonic()])
        if job.get("status") == "running":
            job["status"] = "queued"
        if started and _rt is not None:
            # Начало пишется сразу: ожидание, оборванное сбоем, иначе не оставило бы следа.
            try:
                _rt.record("job_phase", True, campaign=next(iter(job.get("campaign_names") or []), ""),
                           note="resource_hold_start",
                           diag={"account": account_label, "hold": view.get("hold"), "why": why,
                                 "used_pct": view.get("used_pct"), "available_mb": view.get("available_mb"),
                                 "running": view.get("running")})
            except Exception:  # noqa: BLE001
                pass


def _job_ran_in_browser(job_id: str) -> bool:
    """Задание дошло до браузера (статус «running» был) — окно профиля могло остаться."""
    with _jobs_lock:
        return bool((_jobs.get(job_id) or {}).get("started_at"))


def _queue_view(verdict: dict[str, Any]) -> dict[str, Any]:
    """Что о месте в очереди видит дешборд (ACL-1321, ACL-1424)."""
    hold = verdict.get("reason")
    return {
        # ACL-1603: состояние для дешборда — память, место или профиль.
        "state": ("waiting_profile" if hold == "profile"
                  else "waiting_account" if hold == "account_busy"
                  else "waiting_load" if hold == "machine_busy"
                  else "waiting_memory" if (hold in ("memory_low", "below_reserve", "auto_resume")
                                            or verdict.get("behind_memory"))
                  else "waiting_review" if hold == "review_windows"
                  else "waiting_idle" if hold == "idle_windows"
                  else "waiting_slot"),
        # «profile» — ждёт свой профиль; иначе — свободное место.
        "reason": "profile" if verdict.get("reason") == "profile" else "slot",
        # Почему нет места: memory_low / ceiling / order / override_full …
        "hold": verdict.get("reason"),
        "ahead": int(verdict.get("ahead") or 0),
        "limit": verdict.get("limit"),
        "cap": verdict.get("cap"),
        "kept": verdict.get("kept"),
        "kept_accounts": list(verdict.get("kept_accounts") or []),
        "convenience_accounts": list(verdict.get("convenience_accounts") or []),
        "idle_close_s": verdict.get("idle_close_s"),
        "need_mb": verdict.get("need_mb"),
        "reserve_mb": verdict.get("reserve_mb"),
        # ACL-2255: the rule is the share of memory in use: now / the most at which a profile may start.
        "used_pct": verdict.get("used_pct"),
        "max_used_pct": verdict.get("max_used_pct"),
        "running": verdict.get("running"),
        "available_mb": verdict.get("available_mb"),
        "profile_mb": verdict.get("profile_mb"),
        "profile_mb_source": verdict.get("profile_mb_source"),
        "profile_open": bool(verdict.get("profile_open")),
        # ACL-1642: стоит за головой, которая ждёт память.
        "behind_memory": bool(verdict.get("behind_memory")),
        # ACL-2278: finished/kept windows of other accounts that can be closed to free memory.
        "closable_accounts": list(verdict.get("closable_accounts") or []),
        # ACL-2283: machine busy after a failed start - live CPU share and the pause left before the next start.
        "cpu_pct": verdict.get("cpu_pct"),
        "cpu_level": verdict.get("cpu_level"),
        "used_pct": verdict.get("used_pct"),
        "restart_wait_s": verdict.get("restart_wait_s"),
        "attempt": verdict.get("attempt"),
    }


def _decision_for_telemetry(verdict: dict[str, Any] | None) -> dict[str, Any]:
    """Решение очереди без словарей: ключи словаря `scrub_diag` не чистит, а
    там мог бы оказаться id профиля Multilogin (ревью #425). Числа, строки и
    списки чисел проходят, вложенные словари — нет."""
    return {k: v for k, v in dict(verdict or {}).items() if not isinstance(v, dict)}


def _record_slot_decision(rt: Any, campaign: str, account: str, verdict: dict[str, Any]) -> None:
    """Строка телеметрии на решение очереди — для подбора чисел потом."""
    if rt is None:
        return
    try:
        rt.record("job_phase", True, campaign=campaign, note="slot_decision",
                  diag={"account": account, "decision": _decision_for_telemetry(verdict),
                        # ACL-2293: сколько ждали потолок, а сколько память - различить по этим полям.
                        "ceiling_reached": verdict.get("reason") == "ceiling",
                        "effective_limit": verdict.get("limit")})
    except Exception:
        pass


def apply_account_signal(account: str, status: str, text: str) -> int:
    """ACL-2811: Meta's reason for `account` was stored after its publish stopped: the stopped rows of that account's
    latest finished job show it (same text as at stop time). Other accounts are untouched; a clean status changes
    nothing; no read, no timer. Returns the number of changed rows."""
    from types import SimpleNamespace

    from src.fb_api import stop_reason

    if not reason_failure_known(status, text):
        return 0
    with _jobs_lock:
        mine = [j for j in _jobs.values() if _norm_account(j.get("account_label")) == _norm_account(account)]
        done = [j for j in mine if j.get("status") == "done"]
        if not done or any(j.get("status") in _LIVE_STATUSES for j in mine):
            return 0
        job = max(done, key=lambda j: str(j.get("finished_at") or ""))
        changed = 0
        new_line = ""
        for res in job["results"]:
            old = res.get("failure") if isinstance(res, dict) else None
            if res.get("success") is True:
                continue
            if isinstance(old, dict) and old.get("key") in stop_reason.OVERRIDABLE:
                base = SimpleNamespace(details=old.get("details") or {}, left=old.get("left") or [],
                                       stage=old.get("stage") or "")
                new = stop_reason.reason_failure({"status": status, "status_text": text}, base)
                before = res.get("error")
                res["failure"], res["error"] = new.as_dict(), new.text()
                res["blocking_failures"] = [("not finished: " + new.text()) if str(b).startswith("not finished: ") else b
                                            for b in res.get("blocking_failures") or []]
                new_line = new.line()
                changed += before != res["error"]
            elif res.get("not_started") and str(res.get("error") or "").startswith(
                    "Not started: Graph API stopped earlier"):
                new = stop_reason.reason_failure({"status": status, "status_text": text})
                res["error"] = f"Not started: {new.line()}. Nothing was created for it."
                changed += 1
        rows = job.setdefault("error_details", [])
        rows.extend([None] * (len(job["errors"]) - len(rows)))
        for i, det in enumerate(rows):
            if isinstance(det, dict) and det.get("failure_key") in stop_reason.OVERRIDABLE:
                new = stop_reason.reason_failure({"status": status, "status_text": text}, SimpleNamespace(
                    details=det, left=[], stage=""))
                if job["errors"][i] == new.text():
                    continue   # already rewritten for this reason: nothing to persist
                job["errors"][i] = new.text()
                rows[i] = dict(new.details, failure_key=new.key)
                changed += 1
        if not changed:
            return 0
        snapshot = _status_snapshot_locked(job)
    _persist_job(snapshot)
    return changed


def reason_failure_known(status: str, text: str) -> bool:
    from src.fb_api import stop_reason

    return stop_reason.reason_failure({"status": status, "status_text": text}) is not None


try:    # ACL-2811: the stored account status is the one place every Meta read ends in
    from src.analysis_agent import account_spend as _status_store

    _status_store.add_status_listener(apply_account_signal)
except Exception:  # noqa: BLE001
    pass


def _append_result(job_id: str, res: dict[str, Any]) -> None:
    with _jobs_lock:
        if _abandoned(job_id):
            return   # ACL-1614: брошенный поток в закрытое задание не пишет
        _jobs[job_id]["results"].append(res)
        _jobs[job_id]["done_count"] += 1
        snapshot = _status_snapshot_locked(_jobs[job_id])
        api_job = _jobs[job_id].get("fb_backend") == "api"
        account = _jobs[job_id].get("account_label")
    _persist_job(snapshot, state="running")
    if api_job:
        try:
            from src.acl_event_log.events import result_payload

            _log_event("publish.result", job_id, result_payload(res), account=account,
                       campaign=res.get("campaign_name"))
        except Exception:
            pass
        if res.get("success") is not True:
            # Хаб телеметрии: сбой кампании уходит владельцу сразу, а не в следующем цикле отправки.
            try:
                from src.acl_event_log import wake_shipper

                wake_shipper()
            except Exception:
                pass


def _mlx_text(job_id: str, msg: str) -> str:
    """ACL-1826: потеря общей сессии Multilogin / вход в прокси — одной понятной фразой."""
    try:
        from src.fb_api import mlx_session

        with _jobs_lock:
            account = (_jobs.get(job_id) or {}).get("account_label", "")
        text, _code = mlx_session.humanize(msg, "", account)
        return text or msg
    except Exception:
        return msg


def _plain_error(job_id: str, msg: str, exc: BaseException | None) -> tuple[str, dict | None]:
    """ACL-2392: (text for the panel, details for the log). Only a caught exception is translated.

    Other messages are our own plain strings ("Stopped by the user", "No campaigns to publish.").
    """
    text = _mlx_text(job_id, msg)
    if exc is None:
        return text, None
    try:
        from src.fb_api import plain_errors, stop_reason
        from src.fb_api.creator import PlanError
        from src.fb_api.graph import GraphError, GraphStop

        cause = exc.__cause__
        if getattr(exc, "key", "") or not isinstance(cause, (GraphError, GraphStop, PlanError)):
            cause = exc
        stage = getattr(exc, "stage", "") or getattr(cause, "stage", "")
        failure = plain_errors.classify(cause, ctx={"stage": stage} if stage else None)
        with _jobs_lock:
            account = (_jobs.get(job_id) or {}).get("account_label", "")
        # ACL-2811: no Meta reason of its own -> the account's latest known Meta signal (no new read, no waiting).
        failure = stop_reason.explain(failure, account)
        failure.details.setdefault("failure_key", failure.key)   # ACL-2811: a later Meta signal may re-explain it
        if text != msg:  # Multilogin session / proxy text is already plain
            return text, failure.details
        return failure.text(), failure.details
    except Exception:  # noqa: BLE001 - never lose the error because the translation failed
        return text, None


def _append_error_locked(job: dict, text: str, details: dict | None) -> None:
    errors = job["errors"]
    rows = job.setdefault("error_details", [])
    rows.extend([None] * (len(errors) - len(rows)))  # keep the index of `errors`
    errors.append(text)
    rows.append(details)


@_as_its_person
def _fatal(job_id: str, msg: str, exc: BaseException | None = None) -> None:
    msg, details = _plain_error(job_id, msg, exc)
    if details is not None:
        _tm.record({"event": "job_error", "job": job_id, "details": details})
    with _jobs_lock:
        if _abandoned(job_id):
            return
        _append_error_locked(_jobs[job_id], msg, details)
        _jobs[job_id]["status"] = "done"
        _jobs[job_id]["finished_at"] = _now_iso()
        snapshot = _status_snapshot_locked(_jobs[job_id])
    _persist_job(snapshot)
    _record_history(job_id)
    _log_job_finished(job_id)


def _result_is_publishable(result: dict[str, Any]) -> bool:
    """Fail closed when a producer omitted the explicit publishability verdict."""
    return (
        result.get("success") is True
        and result.get("publishable") is True
        and not (result.get("blocking_failures") or [])
    )


def _graph_campaign_outcome(result: dict[str, Any]) -> str:
    if result.get("not_started") or result.get("dry_run"):
        return "pending"
    readback = result.get("readback") or {}
    paused = any(isinstance(check, dict) and check.get("object") == "campaign" and check.get("field") == "status"
                 and check.get("expected") == "PAUSED" and check.get("actual") == "PAUSED"
                 and check.get("ok") is True for check in (readback.get("checks") or []))
    if (result.get("backend") == "api" and result.get("campaign_id") and result.get("status") == "PAUSED"
            and _result_is_publishable(result) and readback.get("ok") is True
            and not readback.get("mismatches") and paused):
        if (result.get("created") or {}).get("campaign") == 1:
            return "created"
        if (result.get("reused") or {}).get("campaign") == 1:
            return "reused"
    if result.get("campaign_id") or result.get("created"):
        return "partial"
    return "failed"


def _verified_campaign_progress(job: dict) -> dict[str, int]:
    """Count actual verified Graph results, once per requested campaign and provider identity."""
    total = max(0, int(job.get("total") or 0))
    counts = {"total": total, "attempted": 0, "created": 0, "reused": 0, "failed": 0,
              "partial": 0, "pending": total}
    priority = {"pending": 0, "failed": 1, "partial": 2, "reused": 3, "created": 4}
    candidates = []
    planned = set(job.get("campaign_names") or [])
    for result in job.get("results") or []:
        name = str(result.get("campaign_name") or "")
        identity = str(result.get("campaign_id") or "")
        if planned and name not in planned:
            continue
        candidates.append((name, identity, _graph_campaign_outcome(result)))
    names, identities = set(), set()
    # A verified result supersedes a failed/partial earlier receipt for the same campaign.
    for name, identity, kind in sorted(candidates, key=lambda row: priority[row[2]], reverse=True):
        if kind == "pending" or not (name or identity):
            continue
        if counts["attempted"] >= total:
            break
        if (name and name in names) or (identity and identity in identities):
            continue
        if name:
            names.add(name)
        if identity:
            identities.add(identity)
        counts[kind] += 1
        counts["attempted"] += 1
    counts["pending"] = total - counts["attempted"]
    return counts


def _summarize_results(
    results: list[dict],
    errors: list[str] | None = None,
    *,
    expected_total: int | None = None,
) -> dict[str, Any]:
    """Build the one persistent verdict the dashboard may display after restart."""
    errors = [str(e) for e in (errors or []) if str(e).strip()]
    publishable = [r for r in results if _result_is_publishable(r)]
    blocked = [r for r in results if r.get("success") is True and not _result_is_publishable(r)]
    failed = [r for r in results if r.get("success") is not True]
    expected_matches = expected_total is None or (
        expected_total > 0 and len(results) == expected_total
    )
    ready = (
        bool(results)
        and expected_matches
        and len(publishable) == len(results)
        and not errors
    )
    blocking_failures = [
        str(failure)
        for result in blocked
        for failure in (result.get("blocking_failures") or [])
    ]
    return {
        "state": "ready" if ready else "blocked",
        "ts": _now_iso(),
        "count": len(results),
        "publishable_count": len(publishable),
        "blocked_count": len(blocked),
        "failed_count": len(failed),
        "expected_count": expected_total,
        "campaign_names": [str(r.get("campaign_name") or "?") for r in results],
        # ACL-1902: имя в Meta, если оно отличается от имени из билдера (имена выше - из билдера).
        "published_as": {str(r.get("campaign_name") or "?"): str(r["published_as"])
                         for r in results if r.get("published_as")},
        "blocking_failures": blocking_failures,
        "errors": errors,
    }


def _write_draft_status(
    account_label: str,
    results: list[dict],
    errors: list[str] | None = None,
    *,
    expected_total: int | None = None,
    job_id: str = "",
    plan_revision: str = "",
    status_revision: int = 0,
    state: str = "",
    begin: bool = False,
) -> str | None:
    """Persist a verdict; return a visible error instead of silently losing it."""
    if not account_label:
        return
    verdict = _summarize_results(results, errors, expected_total=expected_total)
    if job_id:
        verdict.update(job_id=job_id, plan_revision=plan_revision, status_revision=status_revision)
    if state:
        verdict["state"] = state
    return draft_status.save(get_draft_status_path(), account_label, verdict, begin=begin)


def _status_snapshot_locked(job: dict) -> dict:
    """Number updates under _jobs_lock; storage I/O happens outside that lock."""
    job["status_revision"] = job.get("status_revision", 0) + 1
    snapshot = {**job, "results": list(job["results"]), "errors": list(job["errors"])}
    if job.get("job_id") in _job_grants:
        snapshot["operational_source_at"] = _now_iso()
    return snapshot


def _record_operational_job(job: dict) -> None:
    with _jobs_lock:
        grant = _job_grants.get(job["job_id"])
    if grant is not None:
        try:
            from src.web import operational_state
            operational_state.publish_job(grant, job)
        except Exception:
            logging.getLogger(__name__).warning("Operational job observation failed")


def _persist_job(job: dict, *, state: str = "", begin: bool = False) -> str | None:
    """The store fences reordered snapshots, including late abandoned workers."""
    with _person_of(job["job_id"]):
        error = _write_draft_status(
            job.get("account_label", ""), list(job.get("results", [])), list(job.get("errors", [])),
            expected_total=int(job.get("total") or 0), job_id=job["job_id"],
            plan_revision=job.get("plan_revision", ""), status_revision=job["status_revision"],
            state=state, begin=begin,
        )
    if error:
        with _jobs_lock:
            current = _jobs.get(job["job_id"])
            if (current and current.get("status_revision") == job["status_revision"]
                    and error not in current["errors"]):
                current["errors"].append(error)
    else:
        _record_operational_job(job)
    return error


def load_draft_status() -> dict:
    """Read for the report; unfinished jobs absent from this process are unknown."""
    with _jobs_lock:
        active = {jid for jid, job in _jobs.items() if job.get("status") in _LIVE_STATUSES}
    return draft_status.load(get_draft_status_path(), active_jobs=active)


def _drop_plan_verdicts(account_label: Any) -> None:
    """ACL-2266: после задания (любой исход) кампания уже существует, Page и кабинет могли сдвинуться."""
    try:
        from src.web import plan_cache

        plan_cache.invalidate_account(str(account_label or ""), "publish_job")
    except Exception:  # noqa: BLE001 - кэш не должен менять итог задания
        pass


@_as_its_person
def _finish(job_id: str, *, cancelled: bool = False) -> None:
    with _jobs_lock:
        if _abandoned(job_id):
            _active_publishers.pop(job_id, None)
            _drop_plan_verdicts(_jobs[job_id].get("account_label"))
            return   # ACL-1614: задание уже закрыто сроком Stop
        cancelled = cancelled or bool(_jobs[job_id].get("cancel_requested"))
        _jobs[job_id]["status"] = "cancelled" if cancelled else "done"
        _jobs[job_id]["finished_at"] = _now_iso()
        _active_publishers.pop(job_id, None)
        snapshot = _status_snapshot_locked(_jobs[job_id])
    _persist_job(snapshot, state="stopped" if cancelled else "")
    _record_history(job_id)
    _log_job_finished(job_id)
    _drop_plan_verdicts(snapshot.get("account_label"))


def _run_rpa(
    job_id: str,
    slots: list[dict[str, Any]],
    *,
    account_label: str,
    country: str,
    activate: bool,
    dry_run: bool = False,
    hand_off: bool = False,
) -> None:
    from src.web import operational_auth, web_child
    if web_child.is_web_child():
        raise operational_auth.Denied(403, "RPA campaign creation is disabled in Web mode.")
    publisher = RpaPublisher(dry_run=dry_run, hand_off=hand_off)
    with _jobs_lock:
        _active_publishers[job_id] = publisher
    # ACL-1614: Stop слышен потоку задания в каждом ожидании (job_cancel.check).
    job_cancel.bind(getattr(publisher, "cancel_event", None), job_id)
    # Stop мог прийти до регистрации публикатора: `cancel_job` его не нашёл.
    if _is_cancelled(job_id):
        publisher.cancel()
    try:
        drafts = publisher.build_drafts(
            slots,
            account_label=account_label,
            country=country,
            activate=activate,
            preview_mode=False,
        )
    except job_cancel.JobCancelled:
        job_cancel.unbind()
        _add_error(job_id, "Stopped by the user")
        publisher.close(force=False)
        _finish(job_id, cancelled=True)
        return
    except Exception as e:
        _fatal(job_id, f"Failed to build campaign drafts: {e}")
        # Финальное ревью PR #314 (d): исключение сборки черновиков кончает
        # задание так же, как исключение публикации, — и тоже едет в Sentry
        # со стеком (раньше — только строка в задании).
        try:
            from src import acl_sentry

            with _jobs_lock:
                quiet = _abandoned(job_id)
            if not quiet:
                acl_sentry.report_job_exception(e, job=job_id, account=account_label, phase="build_drafts")
        except Exception:
            pass
        with _jobs_lock:
            _active_publishers.pop(job_id, None)
        return

    with _jobs_lock:
        if not _abandoned(job_id):
            _jobs[job_id]["total"] = len(drafts)
            _jobs[job_id]["campaign_names"] = [str(getattr(d, "name", "") or "") for d in drafts]

    if not drafts:
        _fatal(job_id, "No campaigns to publish.")
        with _jobs_lock:
            _active_publishers.pop(job_id, None)
        return

    # ACL-1781: кампания, которую Meta отклонит по своим правилам, не идёт в
    # Ads Manager — причина (English) показывается в карточке кампании.
    try:
        from src.web import publish_preflight as _pf

        meta_errors = _pf.meta_rules_errors(slots, account_label=account_label, country=country, drafts=drafts)
    except Exception:
        # Проверка правил Meta не должна ронять публикацию, но и молчать о
        # своём сбое нельзя: причина остаётся в логе.
        logging.getLogger(__name__).exception("Meta rules check could not run; campaigns are not blocked by it")
        meta_errors = {}
    for draft in drafts:
        for msg in meta_errors.get(getattr(draft, "name", ""), []):
            if msg not in draft.errors:
                draft.errors.append(msg)

    ready: list[Any] = []
    for draft in drafts:
        if _is_cancelled(job_id):
            break
        if draft.errors:
            _append_result(
                job_id,
                _job_result_from_rpa(
                    RpaPublishResult(
                        campaign_name=draft.name,
                        success=False,
                        error="; ".join(draft.errors),
                    )
                ),
            )
        else:
            ready.append(draft)

    if _is_cancelled(job_id):
        _add_error(job_id, "Stopped by the user")
        # Never stop Multilogin — user needs the window to verify FB login.
        publisher.close(force=False)
        _finish(job_id, cancelled=True)
        return

    if not ready:
        _finish(job_id)
        return

    cancelled = False
    from src.web import operational_auth
    try:
        for draft in ready:
            operational_auth.revalidate_job(account_label)
            if _is_cancelled(job_id):
                cancelled = True
                break
            with observe_preparation(lambda note: _append_creative_notice(job_id, note)):
                result = publisher.publish_draft(draft)
            _append_result(job_id, _job_result_from_rpa(result))
    except job_cancel.JobCancelled:
        # ACL-1614: Stop услышан внутри шага — обычный выход, как между кампаниями.
        cancelled = True
        _add_error(job_id, "Stopped by the user")
    except Exception as e:
        if _is_cancelled(job_id):
            cancelled = True
            _add_error(job_id, "Stopped by the user")
        else:
            _add_error(job_id, f"RPA error: {e}")
            # ACL-1318: исключение, которым кончилась кампания, — в Sentry, со
            # стеком и через тот же вычиститель; отправка работу не роняет.
            try:
                from src import acl_sentry

                with _jobs_lock:
                    quiet = _abandoned(job_id)
                if not quiet:
                    acl_sentry.report_job_exception(e, job=job_id, account=account_label, phase="publish")
            except Exception:
                pass
    finally:
        # Дальше уборка (закрытие соединения из ЭТОГО потока): проверки отмены
        # в ней больше не нужны и не должны её прерывать.
        job_cancel.unbind()
        # Disconnect CDP; the Multilogin window stays open for review unless
        # every campaign came out clean (ACL-1444, `_let_go_of_profile`).
        _let_go_of_profile(job_id, publisher, account_label,
                           clean=not (cancelled or _is_cancelled(job_id)) and _job_is_clean(job_id))
        _finish(job_id, cancelled=cancelled or _is_cancelled(job_id))


def _fb_backend() -> str:
    """Read the configured backend; an obsolete RPA selection never permits creation."""
    from src.web import publish_api

    return publish_api.backend()


def has_legacy_campaign_job(job_id: str = "") -> bool:
    """Prevent recovery controls from releasing historical RPA campaign work."""
    with _jobs_lock:
        if job_id:
            job = _jobs.get(job_id)
            return bool(job and job.get("fb_backend") != "api")
        return any(job.get("status") in _LIVE_STATUSES and job.get("fb_backend") != "api"
                   for job in _jobs.values())


def require_graph_creation() -> None:
    from src.web import operational_auth, web_child

    if _fb_backend() != "api":
        raise operational_auth.Denied(403 if web_child.is_web_child() else 409,
            "Campaign creation requires the PAUSED Graph API backend (ACL_FB_BACKEND=api). "
            "RPA creation is retired. Nothing was created by this request.")


def _run_api(job_id: str, slots: list[dict[str, Any]], *, account_label: str, country: str,
             dry_run: bool = False, frozen_drafts: list[Any] | None = None,
             review: dict[str, Any] | None = None, builder_forms: dict[str, dict] | None = None) -> None:
    """ACL-1761: те же черновики, но кампании создаёт Graph API, всё PAUSED.

    Место по памяти и замок профиля уже взяты (`_run_job_inner`). Итоги — в том
    же виде, что у робота; профиль отпускается тем же `_let_go_of_profile`.
    """
    from src.web import operational_auth
    require_graph_creation()
    operational_auth.revalidate_job(account_label)
    from src.web import publish_api

    def progress(text: str) -> None:
        with _jobs_lock:
            job = _jobs.get(job_id)
            if job is not None and not job.get("abandoned"):
                job["progress"] = str(text)[:200]

    def units(name: str, view: dict) -> None:
        # ACL-1992: процент сборки — по созданным объектам; новый словарь на
        # каждую запись, опрос читает копию без замка на разбор.
        with _jobs_lock:
            job = _jobs.get(job_id)
            if job is not None and not job.get("abandoned"):
                job["units"] = {**(job.get("units") or {}), str(name): dict(view)}

    # Ревью M3: dry_run — предпроверка и план без единой записи (клиент без права записи).
    with _jobs_lock:
        _job0 = _jobs.get(job_id) or {}
        _started = {"slot_wait_s": _job0.get("slot_wait_s"), "started_ahead": _job0.get("started_ahead")}
    _log_event("job.started", job_id, _started, account=account_label)
    publisher = publish_api.ApiPublisher(progress=progress, dry_run=dry_run)
    # ACL-2353: что показали в ревью (Page, пиксель, отпечаток) - `publish_draft` сверяет перед записью.
    publisher.reviewed = review
    publisher.units = units
    # ACL-3532: актив и карточка билдера каждой кампании - для записи о публикации.
    publisher.assets = {str(s.get("name") or ""): str(s.get("asset") or "") for s in slots}
    publisher.builder_forms = dict(builder_forms or {})
    with _jobs_lock:
        publisher.request_id = str((_jobs.get(job_id) or {}).get("request_id") or "")
        # ACL-2113: окно, оставленное прошлым заданием, — наше: закрывать/держать его
        # решаем так же, как окно, поднятое этим заданием.
        publisher.inherited_profile = bool((_jobs.get(job_id) or {}).get("reused_kept"))
    with _jobs_lock:
        _active_publishers[job_id] = publisher  # type: ignore[assignment]
    job_cancel.bind(publisher.cancel_event)
    if _is_cancelled(job_id):
        publisher.cancel()
    try:
        # ACL-2353: из ревью черновики уже построены и сверены с отпечатками - берём ИХ, а не строим заново:
        # правка библиотеки или книги за время очереди ничего не меняет в этом задании.
        drafts = (list(frozen_drafts) if frozen_drafts is not None
                  else publisher.build_drafts(slots, account_label=account_label, country=country))
    except Exception as e:
        job_cancel.unbind()
        _fatal(job_id, f"Failed to build campaign drafts: {e}")
        with _jobs_lock:
            _active_publishers.pop(job_id, None)
        return

    with _jobs_lock:
        if not _abandoned(job_id):
            _jobs[job_id]["total"] = len(drafts)
            _jobs[job_id]["campaign_names"] = [str(getattr(d, "name", "") or "") for d in drafts]
    if not drafts:
        job_cancel.unbind()
        _fatal(job_id, "No campaigns to publish.")
        with _jobs_lock:
            _active_publishers.pop(job_id, None)
        return

    # ACL-1856: the position of each draft in the submit (a stable part of its operation identity).
    publisher.draft_slots = {id(d): i for i, d in enumerate(drafts)}
    ready: list[Any] = []
    for draft in drafts:
        if draft.errors:
            _append_result(job_id, publish_api.result_dict(
                publish_api.Outcome(campaign_name=draft.name),
                error="; ".join(draft.errors) + ". Nothing was created."))
        else:
            ready.append(draft)

    cancelled = False
    pending: list[Any] = list(ready)
    try:
        if ready and not _is_cancelled(job_id):
            plan_photo = getattr(publisher, "plan_form_photo", None)
            if callable(plan_photo):
                plan_photo(ready, account_label=account_label)              # ACL-2593: the work tab mode is decided before the lease starts
            _open_with_load_requeue(job_id, publisher, account_label)
            _publish_pending(job_id, publisher, account_label, pending)
    except job_cancel.JobCancelled:
        cancelled = True
        _add_error(job_id, "Stopped by the user")
    except Exception as e:
        if _is_cancelled(job_id):
            cancelled = True
            _add_error(job_id, "Stopped by the user")
        else:
            _add_error(job_id, f"Graph API publish error: {e}", e)
            try:
                from src import acl_sentry

                acl_sentry.report_job_exception(e, job=job_id, account=account_label, phase="api_publish")
            except Exception:
                pass
    finally:
        job_cancel.unbind()
        cancelled = cancelled or _is_cancelled(job_id)
        _mark_not_started(job_id, pending, cancelled=cancelled)
        clean = not cancelled and _job_is_clean(job_id)
        # ACL-1784: окно на проверку нужно, только если запись была и сверка её
        # не подтвердила. Ничего не записали (план, предпроверка, стоп до первой
        # записи) — смотреть нечего: профиль закрываем как после чистого.
        try:
            wrote = int(publisher.writes) > 0
        except Exception:
            wrote = True
        settled = clean or not wrote
        other = settled and _profile_has_other_job(job_id, account_label)
        if clean and wrote and not dry_run:
            refresh = getattr(publisher, "refresh_structure", None)
            if refresh is not None:
                try:
                    refresh()
                except Exception:
                    # Publishing is already confirmed. Never turn a failed
                    # local refresh into a retry of a successful write.
                    logging.getLogger(__name__).warning("Post-publish account list refresh failed")
        # ACL-2549: the profile closed on purpose by the automatic resume (ACL-2345) has no window to keep;
        # read it before `finish_job`. An abandoned job (ACL-1614) never touches the job dict.
        with _jobs_lock:
            window_open = not bool((_jobs.get(job_id) or {}).get("profile_closed"))
        try:
            extra = {} if window_open else {"problem_window_open": False}
            outcome = publisher.finish_job(account_label, clean=settled, other_job_waits=other, **extra)
        except Exception:
            outcome = ""
            publisher.close()
        problem = _profile_problem(publisher, account_label) if outcome == "kept_problem" else None
        if outcome == "closed":
            with _jobs_lock:
                if not _abandoned(job_id):
                    _jobs[job_id]["profile_closed"] = True
            _append_creative_notice(job_id, publish_api.PROFILE_CLOSED_NOTICE)
        # Профиль, который поднял сам job, остался открытым (Stop, ACL_KEEP_PROFILES_OPEN,
        # пробный запуск, сбой остановки): место не отпускаем, иначе очередь поднимет
        # второй профиль поверх открытого окна (ACL-1603).
        try:
            started = bool(publisher.started_profile)
        except Exception:
            started = True
        still_open = outcome != "closed" and started
        # ACL-2113: окно, оставленное намеренно после чистой публикации, — «для удобства»
        # (уступает место простоем); всё остальное оставленное — на проверку.
        convenience = bool(clean and getattr(publisher, "stop", None) is None
                           and outcome == "kept" and still_open)
        with _jobs_lock:
            if not _abandoned(job_id):
                _jobs[job_id]["review_window"] = (not settled) or still_open
                _jobs[job_id]["kept_kind"] = KEPT_CONVENIENCE if convenience else KEPT_REVIEW
                if problem is not None:
                    # ACL-2549 + ACL-2686: окно с проблемой места не держит. Тёплый путь (профиль
                    # поднял не этот job, ничего не записано) отпускает место, как и раньше.
                    _jobs[job_id]["kept_kind"] = KEPT_PROBLEM
                    _jobs[job_id]["profile_problem"] = problem
        if problem is not None:
            _append_creative_notice(job_id, problem["reason"])
        elif outcome != "closed":
            _append_creative_notice(
                job_id, _api_review_window_notice(wrote=wrote, clean=clean, still_open=still_open,
                                                  convenience=convenience))
        _finish(job_id, cancelled=cancelled)


def _profile_problem(publisher: Any, account_label: str) -> dict[str, str] | None:
    """ACL-2549: `{kind, reason, next}` of the stop that kept the profile window open (texts of ACL-2091 A)."""
    from src.fb_api import account_blocks

    stop = getattr(publisher, "stop", None)
    try:
        kind = str(publisher.problem_kind() or "")
    except Exception:  # noqa: BLE001
        kind = ""
    if not kind:
        return None
    reason, step = account_blocks.describe(kind, account_label, "Publish", getattr(stop, "code", None),
                                           signal=str(getattr(stop, "signal", "") or ""))
    return {"kind": kind, "reason": reason, "next": step}


#: ACL-1784: почему окно профиля после API-задания оставлено (или нет) — в панель задания.
API_NO_WRITE_NOTICE = ("Nothing was written to Meta, so the profile is not kept open "
                       "for review and its slot is free.")
API_CLEAN_NOTICE = ("All campaigns were created and verified by readback, so the profile "
                    "is not kept open for review and its slot is free.")
API_REVIEW_NOTICE = ("Kept the profile open for review: Meta received writes that the readback "
                     "did not fully confirm. Check the campaigns, then close the profile.")


API_STILL_OPEN_NOTICE = ("The profile this job started is still open, so its slot stays taken. "
                         "Close the profile to free the slot.")


API_KEPT_NOTICE = ("Kept the profile open so you can check the campaigns. It closes by itself "
                   "when its slot or memory is needed and it has been idle for a while.")


def room_notice(label: str) -> str:
    """Строка в панели задания, которому закрыли чужое простаивающее окно (ACL-2113)."""
    return f"Closed {label} to make room"


def _api_review_window_notice(*, wrote: bool, clean: bool, still_open: bool = False,
                              convenience: bool = False) -> str:
    if convenience:
        return API_KEPT_NOTICE
    if still_open and (clean or not wrote):
        return API_STILL_OPEN_NOTICE
    if not wrote:
        return API_NO_WRITE_NOTICE
    return API_CLEAN_NOTICE if clean else API_REVIEW_NOTICE


def _add_error(job_id: str, msg: str, exc: BaseException | None = None) -> None:
    """Ошибка в задание; брошенное по сроку Stop молчит (ACL-1614)."""
    msg, details = _plain_error(job_id, msg, exc)
    if details is not None:
        _tm.record({"event": "job_error", "job": job_id, "details": details})
    with _jobs_lock:
        if not _abandoned(job_id):
            _append_error_locked(_jobs[job_id], msg, details)


# ── ACL-1614: сигнал «робот молчит» ─────────────────────────────────────────

def _step_stuck_tick(job_id: str, state: dict[str, Any], account_label: str) -> bool:
    """Одна проверка тишины идущего задания; True — сигнал отправлен.

    Тишина — от последней строки телеметрии задания (до первой — от начала
    работы). Сигнал один на задание: `state["fired"]`. Часы — `run_telemetry.clock`.
    """
    if state.get("fired"):
        return False
    from src.fb_ads_rpa import run_telemetry as _rt

    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is None or job.get("abandoned") or job.get("status") != "running":
            return False
        names = list(job.get("campaign_names") or [])
        done = int(job.get("done_count") or 0)
    seen = _rt.last_activity(job_id)
    last_t, step = seen if seen else (state["since"], "")
    last_t = max(last_t, state["since"])
    idle = _rt.clock() - last_t
    if idle < _step_stuck_s():
        return False
    state["fired"] = True
    campaign = names[done] if done < len(names) else ""
    step = step or "job_start"
    diag: dict[str, Any] = {"last_step": step, "idle_s": round(idle, 1)}
    # Поток ждёт внешнюю операцию (загрузку видео): это ожидание, а не зависшая вкладка.
    waiting = _rt.waiting_on(job_id)
    if waiting:
        diag.update(waiting_on=waiting[0], waiting_s=round(_rt.clock() - waiting[1], 1))
    # ACL-1702: стек потока задания — какой именно вызов держит его.
    job_thread = state.get("job_thread")
    if job_thread is not None:
        try:
            from src.fb_ads_rpa import tab_watchdog

            path = tab_watchdog.dump_stack(job_thread, run_id=_rt.last_run_id(job_id), step=step,
                                           reason="step_stuck", idle_s=idle)
            if path is not None:
                diag["stack_file"] = path.name
        except Exception:
            pass
    try:
        _rt.record("step_stuck", None, run_id=_rt.last_run_id(job_id), campaign=campaign, diag=diag)
    except Exception:
        pass
    try:
        from src.fb_ads_rpa import sentry_signal

        sentry_signal.report_step_stuck(waiting[0] if waiting else step, idle, job=job_id,
                                        account=account_label, campaign=campaign)
    except Exception:
        pass
    return True


def _unblock_tick(job_id: str, state: dict[str, Any], account_label: str) -> dict[str, Any] | None:
    """ACL-1702: поток задания стоит в одном вызове Playwright дольше порога —
    разблокировать его вкладку через своё соединение CDP (`tab_watchdog`).

    Только для идущего задания. Итог — строка `tab_unblocked` (шаг, способ,
    сколько стояли) и одно событие Sentry; отказ из-за человека у браузера —
    строка `tab_unblock_skipped`, одна на причину.
    """
    from src.fb_ads_rpa import run_telemetry as _rt
    from src.fb_ads_rpa import tab_watchdog

    watch = state.get("watch")
    if watch is None:
        return None
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is None or job.get("abandoned") or job.get("status") not in ("running", "cancelling"):
            return None
        names = list(job.get("campaign_names") or [])
        done = int(job.get("done_count") or 0)
    seen = _rt.last_activity(job_id)
    last_t, step = seen if seen else (state["since"], "")
    last_t = max(last_t, state["since"])
    now = _rt.clock()
    idle = now - last_t
    step = step or "job_start"
    result = tab_watchdog.unblock_tick(watch, idle_s=idle, step=step, now=now)
    if result is None:
        return None
    campaign = names[done] if done < len(names) else ""
    run_id = _rt.last_run_id(job_id)
    if "skipped" in result:
        why = str(result["skipped"])
        if why not in state.setdefault("skips", set()):
            state["skips"].add(why)
            try:
                _rt.record("tab_unblock_skipped", None, run_id=run_id, campaign=campaign, note=why,
                           diag={"last_step": step, "idle_s": round(idle, 1)})
            except Exception:
                pass
        return result
    stack = tab_watchdog.dump_stack(watch.job, run_id=run_id, step=step, reason="tab_unblock",
                                    idle_s=idle)
    diag = {"last_step": step, "stuck_s": round(idle, 1), "method": result.get("method") or "",
            "tried": result.get("tried") or [], "why": result.get("why") or "",
            "api": result.get("api") or "", "where": result.get("where") or "",
            "seconds": result.get("seconds"), "url": result.get("url") or ""}
    if stack is not None:
        diag["stack_file"] = stack.name
    try:
        _rt.record("tab_unblocked", bool(result.get("ok")), run_id=run_id, campaign=campaign,
                   note=result.get("method") or result.get("why") or "failed", diag=diag)
    except Exception:
        pass
    try:
        from src.fb_ads_rpa import sentry_signal

        sentry_signal.report_tab_unblocked(step, result.get("method") or "", idle,
                                           ok=bool(result.get("ok")), job=job_id,
                                           account=account_label, campaign=campaign,
                                           api=diag["api"], where=diag["where"], tried=diag["tried"])
    except Exception:
        pass
    return result


def _watch_poll_s() -> float:
    from src.fb_ads_rpa import tab_watchdog

    return max(0.05, min(_STUCK_POLL_S, _step_stuck_s() / 2, tab_watchdog.unblock_after_s() / 4))


def _start_stuck_watch(job_id: str, account_label: str) -> None:
    """Сторож тишины: свой поток на задание.

    Зовёт ПОТОК ЗАДАНИЯ: здесь запоминается он сам (id и главный greenlet) —
    по нему сторож снимает стек (ACL-1702). В браузер сторож ходит только
    своим соединением CDP и только для разблокировки (`_unblock_tick`).
    """
    try:
        from src.fb_ads_rpa import run_telemetry as _rt
        from src.fb_ads_rpa import tab_watchdog

        ended = _job_ended.get(job_id)
        if ended is None:
            return
        # Ревью PR #704 (C2): поток задания регистрируем, только когда сторож
        # точно запускается, — его `forget_thread` в конце и снимает запись.
        job_thread = tab_watchdog.this_thread()
        state: dict[str, Any] = {"fired": False, "since": _rt.clock(), "job_thread": job_thread,
                                 "watch": tab_watchdog.Watch(job=job_thread)}

        def watch() -> None:
            _rt.set_current_job(job_id)    # строка сигнала несёт номер задания
            try:
                while not ended.wait(_watch_poll_s()):
                    _step_stuck_tick(job_id, state, account_label)
                    try:
                        _unblock_tick(job_id, state, account_label)
                    except Exception:
                        pass
            finally:
                tab_watchdog.forget_thread(job_thread.tid)

        threading.Thread(target=watch, daemon=True, name=f"stuck-watch-{job_id[:8]}").start()
    except Exception:
        pass    # сигнал необязателен: сбой сторожа работу не роняет


def _job_is_clean(job_id: str) -> bool:
    """Все кампании задания годны к публикации и ошибок нет (ACL-1444).

    Тот же вердикт, что зелёный `publishable` у `get_job`, но до `_finish`:
    ни одной ошибки задания, итог есть у каждой кампании, каждый годен.
    """
    with _jobs_lock:
        job = _jobs.get(job_id) or {}
        results = list(job.get("results") or [])
        errors = list(job.get("errors") or [])
        expected = int(job.get("total") or 0)
    return (bool(results) and not errors and (expected <= 0 or len(results) == expected)
            and all(_result_is_publishable(r) for r in results))


def _let_go_of_profile(job_id: str, publisher: Any, account_label: str, *, clean: bool) -> None:
    """Отпустить браузер в конце задания; чистое — закрывает профиль (ACL-1444).

    Решает `RpaPublisher.finish_job` (выключатель, сохранён ли черновик,
    профиль ли это робота). Закрыл — строка в панели задания и отметка
    `profile_closed` (кнопка «Close profile» прячется). Другое задание уже
    ждёт этот профиль — не закрываем (`other_job_waits`).
    Публикатор без `finish_job` или его сбой — как раньше: только `close`.
    """
    finish = getattr(publisher, "finish_job", None)
    outcome = ""
    if callable(finish):
        try:
            outcome = finish(account_label, clean=clean,
                             other_job_waits=clean and _profile_has_other_job(job_id, account_label))
        except Exception:
            outcome = ""
            publisher.close(force=False)
    else:
        publisher.close(force=False)
    if clean and outcome == "kept_switch":
        # ACL-2113: чистое задание, окно оставлено намеренно — «для удобства».
        with _jobs_lock:
            if not _abandoned(job_id):
                _jobs[job_id]["kept_kind"] = KEPT_CONVENIENCE
        _append_creative_notice(job_id, API_KEPT_NOTICE)
    if outcome == "closed":
        from src.fb_ads_rpa.rpa_publisher import PROFILE_CLOSED_NOTICE

        with _jobs_lock:
            if _abandoned(job_id):
                return
            _jobs[job_id]["profile_closed"] = True
        _append_creative_notice(job_id, PROFILE_CLOSED_NOTICE)
        # Очередь будит `_slots.release` в `_run_job` сразу после этого.


def _same_profile(label: str, profile: str) -> bool:
    """Тот ли профиль у активного задания; не разрешившийся ярлык чужого задания — не наш профиль."""
    try:
        return profile_key_for(label) == profile
    except ProfileLeaseError:
        return False


def _profile_has_other_job(job_id: str, account_label: str) -> bool:
    """На профиль этого задания уже стоит другое активное задание (ревью PR #446, F6)."""
    with _jobs_lock:
        others = [(str(j.get("account_label") or ""), j.get("status"))
                  for jid, j in _jobs.items() if jid != job_id]
    try:
        profile = profile_key_for(account_label)
        return any(status in _ACTIVE_STATUSES and profile_key_for(label) == profile
                   for label, status in others)
    except Exception:
        return True


_ACTIVE_STATUSES = frozenset({"pending", "queued", "running", "cancelling"})


def release_kept(account_label: str) -> dict[str, Any]:
    """Снять место с оставленного окна аккаунта, не закрывая окно (ACL-1603)."""
    count = _slots.release_kept(account_label)
    if count:
        return {"ok": True, "released": count}
    return {"ok": False, "released": 0,
            "error": f"{str(account_label).strip()} has no review window holding a slot"}


def close_kept_window(account_label: str) -> dict[str, Any]:
    """«Close window» in a waiting job's message (ACL-2278): softly close a finished/kept window.

    Same stop as `close_profile` (Multilogin API, never kill), refused while any run uses the profile.
    A window the queue does not know as kept is not closed from here.
    """
    from src.meta_campaign_agent.ad_account_map import same_name_row

    label = str(account_label or "").strip()
    # ACL-3657: the same comparison as take and return; what follows uses the spelling the window is kept under.
    kept = same_name_row(_slots.kept_labels(), label) if label else ""          # the exact name first, never a guess
    if kept.strip().lower() != label.lower():       # only the spaces differ: the stops below compare them exactly
        label = kept.strip() or label
    if not kept:
        return {"ok": False, "code": "not_found", "error": f"{label or 'This account'} has no finished window to close"}
    with _jobs_lock:
        others = [(str(j.get("account_label") or ""), j.get("status")) for j in _jobs.values()]
        grant = next((_job_grants.get(jid) for jid, j in reversed(list(_jobs.items()))
                      if str(j.get("account_label") or "").strip().lower() == label.lower()), None)
    busy_msg = "A run is using this profile - wait until it finishes, then close it."
    try:
        profile = _job_profile_key(label, grant)
        if any(status in _ACTIVE_STATUSES and _same_profile(other, profile) for other, status in others):
            return {"ok": False, "code": "busy", "error": busy_msg}
        res = _stop_idle_profile(label, profile, busy_msg=busy_msg)
    except ProfileLeaseError as exc:
        return {"ok": False, "code": "failed", "error": str(exc)}
    if not res["ok"]:
        return res
    with _jobs_lock:
        for j in _jobs.values():
            if str(j.get("account_label") or "").strip().lower() == label.lower():
                j["profile_closed"] = True
    _slots.release_kept(label)
    _slots.wake()
    return {"ok": True, "message": "Closed the window"}


@_as_its_person
def close_profile(job_id: str) -> dict[str, Any]:
    """Кнопка «Close profile» на панели задания (ACL-1444).

    Закрывает профиль аккаунта этого задания мягко, через MLX API, без
    kill. Отказ (`busy`), пока на этом профиле идёт любое задание или его
    держит чтение: замок профиля берётся без ожидания и держится всю
    остановку, так что новая публикация того же профиля в это время ждёт.
    Коды: `not_found`, `busy`, `failed`; текст ошибки — для человека.
    """
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is None:
            return {"ok": False, "code": "not_found", "error": "Job not found"}
        account_label = str(job.get("account_label") or "")
        others = [(str(j.get("account_label") or ""), j.get("status")) for j in _jobs.values()]
        grant = _job_grants.get(job_id)
    busy_msg = "A run is using this profile — wait until it finishes, then close it."
    try:
        profile = _job_profile_key(account_label, grant)
        if any(status in _ACTIVE_STATUSES and _same_profile(label, profile)
               for label, status in others):
            return {"ok": False, "code": "busy", "error": busy_msg}
        res = _stop_idle_profile(account_label, profile, busy_msg=busy_msg)
    except ProfileLeaseError as exc:
        return {"ok": False, "code": "failed", "error": str(exc)}
    if not res["ok"]:
        return res
    with _jobs_lock:
        if job_id in _jobs:
            _jobs[job_id]["profile_closed"] = True
    # ACL-1603: закрытое окно больше не держит место в очереди профилей.
    _slots.release(job_id)
    _slots.wake()
    return {"ok": True, "job_id": job_id, "message": "Closed the profile"}


def _stop_idle_profile(account_label: str, profile: str, *, busy_msg: str,
                       strict: bool = False) -> dict[str, Any]:
    """Мягко остановить профиль под замком профиля (без ожидания замка).

    Общее для кнопки «Close profile» и для автозакрытия простаивающих окон
    (ACL-2113). `close_account_profile` возвращается, когда процесс профиля ушёл
    (правила остановки ACL-2095). Коды отказа: `busy`, `failed`. `strict` (автозакрытие):
    процесс, не ушедший за срок ожидания, — отказ (`still_running`), окно считается открытым.
    """
    from src.fb_ads_rpa import rpa_publisher as _rp

    from src.web.buyer_holds import ProfileHeld

    lease = _publish_serial(profile)
    try:
        got = lease.acquire(blocking=False)
    except ProfileHeld:
        # ACL-3173: the account is with a buyer — its profile was closed on the server by the take.
        return {"ok": True, "held": True}
    if not got:
        return {"ok": False, "code": "busy", "error": busy_msg}
    try:
        try:
            stopped = _rp.close_account_profile(account_label)
            if strict and stopped == "still_running":
                return {"ok": False, "code": "still_running",
                        "error": "The profile process is still running after the stop."}
        except Exception as exc:
            import logging

            from src.fb_ads_rpa.run_telemetry import scrub

            logging.getLogger(__name__).warning("Close profile for %s failed: %s",
                                                account_label, scrub(str(exc))[:200])
            return {"ok": False, "code": "failed",
                    "error": "Multilogin could not close the profile. Close its window in Multilogin."}
        finally:
            # ACL-1812 (ревью #813, B1-ter): остановка записана при любой попытке — следующий
            # запуск ждёт паузу (ACL-1811). Кнопка есть на обоих бэкендах.
            from src.fb_api import stop_log as _stop_log

            _stop_log.record_stop(profile)
    finally:
        lease.release()
    return {"ok": True}


#: Что записано о последних автозакрытых окнах (ACL-2113) — для показа и разбора.
_closed_for_room: list[dict[str, Any]] = []


def touch_kept(account_label: str) -> None:
    """Окно аккаунта только что использовали (чтение): срок простоя — с нуля (ACL-2113)."""
    try:
        _slots.touch(account_label)
    except Exception:
        pass


@_as_its_person
def _evict_kept_window(kept_job_id: str, account_label: str, profile: str,
                       idle_s: float = 0.0) -> bool:
    """Закрыть простаивающее «удобное» окно ради нового задания (ACL-2113).

    Зовёт очередь БЕЗ своего замка. Окно закрывается через MLX stop с ожиданием
    выхода процесса. Отказ (`busy`: читает кто-то, идёт задание) — окно не
    простаивает, оставляем. Причина записывается в телеметрию и в панель
    задания, которому окно принадлежало.
    """
    label = str(account_label or "").strip()
    if not label:
        return False
    res = _stop_idle_profile(label, profile, busy_msg="The window is in use", strict=True)
    ok = bool(res.get("ok"))
    try:
        from src.fb_ads_rpa import run_telemetry as _rt

        _rt.record("kept_window_auto_close", ok, note="idle_lru",
                   diag={"account": label, "idle_s": round(float(idle_s), 1),
                         "code": res.get("code", "")})
    except Exception:
        pass
    if not ok:
        return False
    with _jobs_lock:
        if kept_job_id in _jobs:
            _jobs[kept_job_id]["profile_closed"] = True
    _append_creative_notice(
        kept_job_id, "Closed to make room for the next job — it had been idle with nothing left to check")
    _closed_for_room.append({"account": label, "at": _now_iso()})
    del _closed_for_room[:-20]
    return True


def known_request_job(request_id: str) -> str:
    """ACL-2353: id of the live job already started under this request key, else ''.

    A resend (ACL-1399) must be answered with that job BEFORE any review check: the first request was
    accepted against the review, and a later library or file change must not turn the resend into a refusal.
    """
    key = (request_id or "").strip()[:100]
    if not key:
        return ""
    with _request_lock:
        known = _request_jobs.get(key)
    if known is None:
        return ""
    with _jobs_lock:
        return known if known in _jobs else ""


def job_review_refused(job_id: str) -> list[dict[str, Any]]:
    """ACL-2562: the refused rows (name, code) the first request of this job was answered with."""
    with _jobs_lock:
        job = _jobs.get(job_id) or {}
        return [dict(r) for r in (job.get("review_refused") or [])]


@contextlib.contextmanager
def request_guard(request_id: str):
    """ACL-2562: serialise everything done under one request key (lookup, review check, job start, log).

    Two near-simultaneous first sends with one key then run one after the other: the second finds the job
    of the first in `known_request_job` and does not build, check or log `review.confirmed` again. A
    separate lock from the one inside `start_job`; keys do not wait for each other. No key: no lock.
    """
    key = (request_id or "").strip()[:100]
    if not key:
        yield
        return
    with _request_lock:
        entry = _guard_locks.setdefault(key, [threading.Lock(), 0])
        entry[1] += 1
    try:
        with entry[0]:
            yield
    finally:
        with _request_lock:
            entry[1] -= 1
            if entry[1] <= 0 and _guard_locks.get(key) is entry:
                _guard_locks.pop(key, None)


def start_job(
    account_label: str,
    country: str,
    slots: list[dict[str, Any]],
    *,
    via_multilogin: bool = True,
    activate: bool = False,
    dry_run: bool = False,
    hand_off: bool = False,
    request_id: str = "",
    reviewed: dict[str, Any] | None = None,
    frozen_drafts: list[Any] | None = None,
    review_refused: list[dict[str, Any]] | None = None,
    builder_forms: dict[str, dict] | None = None,
) -> str:
    """Create a job and launch it in a background daemon thread. Returns job_id.

    `reviewed` / `frozen_drafts` (ACL-2353): снимок ревью и уже построенные черновики. Без них - как раньше.

    `request_id` — ключ отправки со страницы (ACL-1399): повтор с тем же
    ключом возвращает уже созданное задание, второго не будет.
    """
    if activate:
        raise ValueError("ACM is draft-only: live activation is disabled")
    require_graph_creation()
    request_id = (request_id or "").strip()[:100]
    if not request_id:
        return _start_job(account_label, country, slots, via_multilogin=via_multilogin,
                          activate=activate, dry_run=dry_run, hand_off=hand_off,
                          reviewed=reviewed, frozen_drafts=frozen_drafts,
                          review_refused=review_refused, request_id="", builder_forms=builder_forms)
    # Под замком этого ключа целиком: исходный запрос и его повтор могут
    # прийти почти разом (первый ещё собирает черновики), и проверить-потом-
    # создать раздельно значило бы два задания. Замок — на ключ, а не общий:
    # «Publish all» шлёт аккаунты разом, и они не должны ждать друг друга.
    with _request_lock:
        key_lock = _request_locks.setdefault(request_id, threading.Lock())
    try:
        with key_lock:
            with _request_lock:
                known = _request_jobs.get(request_id)
            if known is not None:
                with _jobs_lock:
                    previous = _jobs.get(known)
                if previous is not None:
                    authorize_job(known, account_label)
                    return known
            job_id = _start_job(account_label, country, slots, via_multilogin=via_multilogin,
                                activate=activate, dry_run=dry_run, hand_off=hand_off,
                                reviewed=reviewed, frozen_drafts=frozen_drafts,
                                review_refused=review_refused, request_id=request_id, builder_forms=builder_forms)
            with _request_lock:
                while len(_request_jobs) >= _REQUEST_KEYS_MAX:
                    _request_jobs.pop(next(iter(_request_jobs)))
                _request_jobs[request_id] = job_id
            return job_id
    finally:
        # Замок ключа нужен только на время запуска (ревью PR #408, R7): и
        # после удачи, и после отказа он больше не держится. Повтор, пришедший
        # позже, найдёт задание в _request_jobs; ждущий этот же замок держит
        # на него ссылку и дождётся.
        with _request_lock:
            if _request_locks.get(request_id) is key_lock and not key_lock.locked():
                _request_locks.pop(request_id, None)


def _job_profile_key(account_label: str, grant: Any) -> str:
    """ACL-3635: `profile_key_for` as the work of `grant`: a team account is never answered by a similar own name."""
    from src.web import operational_auth

    if not operational_auth.is_team(grant):
        return profile_key_for(account_label)
    with operational_auth.job_grant(grant):
        return profile_key_for(account_label)


def _refuse_held_account(account_label: str) -> None:
    """ACL-3173: a publish of an account that is with a buyer is refused before any job exists."""
    from src.web import buyer_holds

    try:
        profile = profile_key_for(account_label)
    except ProfileLeaseError:
        return                               # an unresolved label is refused later, as before
    buyer_holds.check(profile, "publish start")


def _start_job(
    account_label: str,
    country: str,
    slots: list[dict[str, Any]],
    *,
    via_multilogin: bool,
    activate: bool,
    dry_run: bool,
    hand_off: bool,
    reviewed: dict[str, Any] | None = None,
    frozen_drafts: list[Any] | None = None,
    review_refused: list[dict[str, Any]] | None = None,
    request_id: str = "",
    builder_forms: dict[str, dict] | None = None,
) -> str:
    if activate:
        raise ValueError("ACM is draft-only: live activation is disabled")
    from src.web import operational_auth, web_child
    if not web_child.is_web_child() and not use_rpa_publish():
        raise RuntimeError(
            "The legacy Meta API backend is disabled in the campaign-manager dashboard"
        )
    require_graph_creation()
    from src.web import builder_access
    operational_grant = builder_access.account(account_label)
    if operational_auth.is_team(operational_grant):
        try:
            _job_profile_key(account_label, operational_grant)
        except ProfileLeaseError:
            # ACL-3635: a publish needs the account's own row in the map, a similar name is another account
            raise operational_auth.Denied(409, "The account binding is not current in this workspace. Synchronize accounts first.") from None
    hand_off = True
    _refuse_held_account(account_label)
    from src.fb_ads_rpa.build_draft import slots_to_campaign_drafts

    # ACL-2353: из ревью число и имена кампаний берутся из замороженных черновиков (часть уже могла быть отказана).
    drafts = list(frozen_drafts) if frozen_drafts is not None else slots_to_campaign_drafts(
        slots,
        account_label=account_label,
        country=country,
        activate=False,
    )
    job_id = create_job(
        account_label, country, slots,
        via_multilogin=via_multilogin,
        activate=activate,
        dry_run=dry_run,
        hand_off=hand_off,
        total=len(drafts),
        campaign_names=[str(getattr(d, "name", "") or "") for d in drafts],
        reviewed=reviewed is not None,
        review_refused=review_refused,
        request_id=request_id,
        **({"operational_grant": operational_grant} if operational_grant is not None else {}),
    )
    # Event конца потока заводится здесь, прямо перед потоком: у задания, чей
    # поток не стартовал, он не остаётся навсегда.
    _job_ended[job_id] = threading.Event()
    t = threading.Thread(
        target=_run_job,
        args=(job_id, slots),
        kwargs={
            "account_label": account_label,
            "country": country,
            "via_multilogin": via_multilogin,
            "activate": activate,
            "dry_run": dry_run,
            "hand_off": hand_off,
            "frozen_drafts": list(frozen_drafts) if frozen_drafts is not None else None,
            "review": reviewed,
            **({"builder_forms": builder_forms} if builder_forms else {}),
            **({"operational_grant": operational_grant} if operational_grant is not None else {}),
        },
        daemon=True,
        name=f"publish-{job_id[:8]}",
    )
    try:
        t.start()
    except BaseException:
        _job_ended.pop(job_id, None)
        _fatal(job_id, "Build worker could not start; no campaigns were sent.")
        raise
    return job_id


# ── ACL-3173: «Открыть у себя» / «Вернуть на сервер» (an account taken to the buyer's own PC) ──

TAKEN_NOTICE = "Closed on the server — taken to the buyer's own PC."
TAKE_BUSY = "A run is using this account — wait until it finishes or stop it, then try again."
TAKE_WINDOW_OPEN = "This profile may be open on the server. If you take it to your laptop, the buyer's window closes."
TAKE_QUEUE_DOWN = "The server queue is not answering, try again in a minute."
TAKE_NOT_MINE = "Only the account's buyer or an admin can do this."
TAKE_STOP_FAILED = ("Multilogin could not close the profile on the server. Nothing was changed — "
                    "try again, or tell the admin.")
TAKE_STILL_RUNNING = ("The profile is still running on the server. Nothing was changed — "
                      "try again, or tell the admin.")
TAKE_SLOT_RELEASE_FAILED = "The profile was closed, but the server did not confirm releasing its slot. Try again."
TAKE_SAVE_FAILED = "The profile was closed on the server, but the hold could not be saved. Try again."
TAKE_MULTI_NODE = "Taking an account to your PC is not available yet with two servers. Tell the admin."
TAKE_DOLPHIN = "Taking an account to your PC works with Multilogin profiles only."
RETURN_NOT_YOURS = "Only the buyer who took this account, or an admin, can return it."


def _mark_taken(job_id: str) -> None:
    """A kept window of this job was closed because the account went to the buyer's own PC."""
    with _jobs_lock:
        if job_id not in _jobs or _abandoned(job_id):
            return
        _jobs[job_id]["profile_closed"] = True
    _append_creative_notice(job_id, TAKEN_NOTICE)       # the notice is added once (take or the coordinator's "gone")


def _take_entry(account_label: str) -> Any:
    """The map entry; ACL-3635: for a team lead's work on a member's account, its Hub assignment and nothing similar."""
    from src.fb_ads_rpa.rpa_publisher import _resolve_account
    from src.web import operational_auth

    try:
        return operational_auth.entry_for(account_label, _resolve_account(account_label))
    except Exception:
        return None


def _coordinator() -> Any:
    """The machine slot coordinator client of this child (None outside web mode)."""
    return getattr(_slots, "_remote", None)


def _running_profile(profile_id: str) -> tuple[bool | None, str]:
    """Is the profile in the list of open ones (None: the list could not be read), and its name, "" when not told."""
    from src.fb_ads_rpa.mlx_profiles import open_profiles_detailed

    try:
        for profile in open_profiles_detailed():
            if str(profile.get("profile_id") or "").casefold() == profile_id.casefold():
                return True, str(profile.get("name") or "").strip()
    except Exception:
        log_take.warning("Could not read the running Multilogin profile name", exc_info=True)
        return None, ""
    return False, ""


def _buyer_window_open(entry: Any, warm: int, listed: bool | None, coordinator: Any) -> bool:
    """ACL-3635: the profile has a window on the server that this person did not open (or it is not known who did)."""
    from src.fb_api import warm as _warm

    profile_id = str(entry.profile_id or "").strip()
    mine = getattr(coordinator, "own_windows", lambda pid: 0)(profile_id)
    if warm:
        return warm > mine
    here = _warm.registry().session(profile_id)
    if mine or (here is not None and here.dashboard_started):
        return False
    # "Not in the list" is no proof: the list is also empty when Multilogin did not answer.
    return listed is not False or not _profile_gone_on_server(entry)


def _profile_gone_on_server(entry: Any) -> bool:
    """ACL-3173 M1: Multilogin itself says the profile is stopped (any other answer = not proven)."""
    from src.fb_api import warm as _warm

    try:
        return _warm._default_lock_state(str(entry.profile_id), str(entry.multilogin_instance or "A")) == "stopped"
    except Exception:
        log_take.exception("Could not ask Multilogin whether the profile stopped")
        return False


import logging as _logging  # noqa: E402

log_take = _logging.getLogger(__name__ + ".take")


def _kept_job_of(account_label: str, profile: str, job_id: str = "") -> str:
    """A finished job of this account whose window is still kept open here (its problem travels)."""
    with _jobs_lock:
        candidates = [(jid, j) for jid, j in _jobs.items()
                      if (not job_id or jid == job_id) and j.get("kept_kind") and not j.get("profile_closed")
                      and j.get("status") not in _ACTIVE_STATUSES]
    for jid, j in reversed(candidates):
        if _same_profile(str(j.get("account_label") or ""), profile):
            return jid
    return ""


def _problem_of(job_id: str) -> dict | None:
    """What the buyer needs to finish by hand: the kept problem plus the job's last step and counts."""
    if not job_id:
        return None
    with _jobs_lock:
        job = dict(_jobs.get(job_id) or {})
        if job:
            job["results"] = list(job.get("results") or [])
    if not job:
        return None
    problem = dict(job.get("profile_problem") or {})
    out: dict[str, Any] = {"kind": str(job.get("kept_kind") or ""), "job_id": job_id}
    for key in ("kind", "reason", "next"):
        if problem.get(key):
            out["problem_" + key] = str(problem[key])
    step = job.get("step") or job.get("progress")
    if step:
        out["step"] = step
    if job.get("fb_backend") == "api":
        progress = _verified_campaign_progress(job)
        out.update(progress, done=progress["created"])
    else:
        for key in ("done", "total", "failed"):
            if job.get(key) not in (None, ""):
                out[key] = job[key]
    return out


def take_over(account_label: str, *, email: str, role: str = "", job_id: str = "",
              trusted_device_owner: str = "", close_window: bool = False) -> tuple[int, dict]:
    """«Открыть у себя»: stop the profile on the server, then hold it for this buyer (ACL-3173 D3/B3).

    Order, all under the profile lease taken without waiting: checks → strict stop (MLX says
    "closed" AND the launcher says "stopped") → drop the coordinator's warm windows → write the hold →
    close the kept job here → audit. A hold never exists for a profile that may still run here.
    """
    from src.fb_ads_rpa import browser as _rpa_browser, rpa_publisher as _rp
    from src.fb_ads_rpa.profile_lease import physical_profile_key, profile_lock
    from src.fb_api import stop_log as _stop_log
    from src.web import buyer_holds, operational_auth, profile_ownership

    coordinated = profile_ownership.enabled()
    grant = operational_auth.current_grant()
    if coordinated and (not trusted_device_owner or grant is None):
        return 409, {"ok": False, "code": "device_required", "error": "An authenticated buyer device is required."}

    label, email = str(account_label or "").strip(), str(email or "").strip().lower()
    if not email or (coordinated and (grant.actor != email or grant.owner != email)):
        return 403, {"ok": False, "code": "forbidden", "error": TAKE_NOT_MINE}
    if os.environ.get("ACL_MULTI_NODE", "").strip() == "1":
        return 409, {"ok": False, "code": "multi_node", "error": TAKE_MULTI_NODE}
    entry, team = _take_entry(label), not coordinated and operational_auth.is_team(grant)     # coordinated: the owner only
    pid = str(getattr(entry, "profile_id", "") or "").strip() if entry is not None else ""
    if not pid:
        # M2: only accounts in the caller's own (Hub-assigned) map, admins included.
        return 403, {"ok": False, "code": "forbidden", "error": TAKE_NOT_MINE}
    try:
        profile = physical_profile_key(pid) if team else profile_key_for(label)
    except ProfileLeaseError:
        return 403, {"ok": False, "code": "forbidden", "error": TAKE_NOT_MINE}
    if profile.startswith("dolphin:"):
        return 409, {"ok": False, "code": "unsupported", "error": TAKE_DOLPHIN}
    if team:
        try:
            operational_auth.verify_entry(entry, label)      # before anything is stopped or said about a hold
        except operational_auth.Denied as exc:
            return exc.status, {"ok": False, "code": "forbidden", "error": str(exc)}
    profile_view = {"account": label, "profile_id": pid, "folder_id": str(entry.folder_id or ""),
                    "workspace": str(entry.multilogin_instance or "")}
    lease = profile_lock(profile)
    with buyer_holds.bypass():
        if not lease.acquire(blocking=False):
            return 409, {"ok": False, "code": "busy", "error": TAKE_BUSY}
    try:
        existing = buyer_holds.get(profile)
        if existing is not None:
            if coordinated:
                return 409, {"ok": False, "code": "reconcile", "error": "Reconcile the existing profile hold first."}
            if not existing.damaged and existing.by_email == email:
                return 200, {"ok": True, "held": True, "hold": existing.public(), "profile": profile_view}
            if existing.damaged:
                return 409, {"ok": False, "code": "held", "error": existing.message()}
            return 409, {"ok": False, "code": "held",
                         "error": f"Already with buyer {existing.name} until {existing.until()}."}
        with _jobs_lock:
            others = [(str(j.get("account_label") or ""), j.get("status")) for j in _jobs.values()]
        if any(status in _ACTIVE_STATUSES and _same_profile(other, profile) for other, status in others):
            return 409, {"ok": False, "code": "busy", "error": TAKE_BUSY}
        coordinator = _coordinator()
        status = coordinator.profile_status(pid) if coordinator is not None else None
        if not isinstance(status, dict) or not all(isinstance(status.get(k), int) for k in ("running", "waiting")):
            # Fail closed: without the queue's answer nothing proves no other job will start it.
            return 503, {"ok": False, "code": "queue_down", "error": TAKE_QUEUE_DOWN}
        if int(status.get("running") or 0) or int(status.get("waiting") or 0):
            waiting = int(status.get("waiting") or 0)
            text = TAKE_BUSY + (f" ({waiting} waiting)" if waiting else "")
            return 409, {"ok": False, "code": "busy", "error": text}
        listed, profile_name = _running_profile(pid)
        if team and not close_window and _buyer_window_open(entry, int(status.get("warm") or 0), listed, coordinator):
            return 409, {"ok": False, "code": "window_open", "error": TAKE_WINDOW_OPEN}
        closing_epoch = None
        if coordinated:
            try:
                operational_auth.verify_entry(entry, label)
                closing_epoch = profile_ownership.begin_handoff(grant, trusted_device_owner)
            except operational_auth.Denied as exc:
                return exc.status, {"ok": False, "code": "ownership", "error": str(exc)}
        if profile_name:
            profile_view["name"] = profile_name
        try:
            # a member's account is not in the lead's map, where close_account_profile looks
            stopped = _rpa_browser.stop_profile_on_request(entry, label) if team else _rp.close_account_profile(label)
        except Exception as exc:
            from src.fb_ads_rpa.run_telemetry import scrub

            log_take.warning("Take-over stop of %s failed: %s", label, scrub(str(exc))[:200])
            return 502, {"ok": False, "code": "stop_failed", "error": TAKE_STOP_FAILED}
        finally:
            try:
                _stop_log.record_stop(profile)
            except Exception:
                log_take.exception("Could not record the stop of %s", label)
        if stopped != "closed" or not _profile_gone_on_server(entry):
            return 502, {"ok": False, "code": "stop_failed", "error": TAKE_STILL_RUNNING}
        kept = _kept_job_of(label, profile, job_id)
        hold = buyer_holds.new_hold(profile_key=profile, account=label, email=email, role=str(role or ""),
                                    node_id=os.environ.get("ACL_NODE_ID", ""), problem=_problem_of(kept),
                                    job_id=kept, profile=profile_view)
        try:
            released = coordinator.drop_profile(pid, "taken")
        except Exception:
            log_take.exception("Could not release the slot before taking %s", label)
            released = False
        if not released:
            return 503, {"ok": False, "code": "queue_down", "error": TAKE_SLOT_RELEASE_FAILED}
        try:
            buyer_holds.put(hold)
        except Exception:
            log_take.exception("Could not save the buyer hold of %s", label)
            return 500, {"ok": False, "code": "save_failed", "error": TAKE_SAVE_FAILED}
        with _jobs_lock:
            kept_here = [(jid, str(j.get("account_label") or "")) for jid, j in _jobs.items()
                         if j.get("kept_kind") and not j.get("profile_closed")]
        for jid in {kept} | {jid for jid, other in kept_here if _same_profile(other, profile)}:
            if jid:
                _slots.release(jid)
                _mark_taken(jid)
        buyer_holds.audit("take", hold=hold, role=str(role or ""), job_id=kept)
        out = {"ok": True, "held": True, "hold": hold.public(), "profile": profile_view}
        if coordinated:
            try:
                out["ownership_epoch"] = profile_ownership.confirm_server_close(grant, closing_epoch,
                                                                                  trusted_device_owner)
            except operational_auth.Denied as exc:
                return exc.status, {"ok": False, "code": "reconcile", "error": str(exc)}
        return 200, out
    finally:
        lease.release()


def return_hold(profile_key: str, *, email: str, role: str = "", any_holder: bool = False) -> tuple[int, dict]:
    """«Вернуть на сервер» (ACL-3173 D4). Nothing is reopened: the next job opens the profile normally.

    `any_holder` — the admin's return-any; otherwise only the buyer who took it (Q1) or role admin.
    """
    from src.fb_ads_rpa.profile_lease import profile_lock
    from src.web import buyer_holds, profile_ownership

    if profile_ownership.enabled():
        return 409, {"ok": False, "code": "device_required",
                     "error": "Return requires confirmed closure from the authenticated recipient device."}

    email = str(email or "").strip().lower()
    hold = buyer_holds.get(profile_key)
    if hold is None:
        return 200, {"ok": True, "held": False}
    is_admin = str(role or "").strip().lower() == "admin"
    if not (any_holder and is_admin) and not is_admin and (hold.damaged or hold.by_email != email):
        return 403, {"ok": False, "code": "forbidden", "error": RETURN_NOT_YOURS}
    lease = profile_lock(profile_key)
    with buyer_holds.bypass():
        if not lease.acquire(blocking=False):
            return 409, {"ok": False, "code": "busy", "error": TAKE_BUSY}
    try:
        again = buyer_holds.get(profile_key)
        if again is None:
            return 200, {"ok": True, "held": False}
        if not is_admin and (again.damaged or again.by_email != email):
            return 403, {"ok": False, "code": "forbidden", "error": RETURN_NOT_YOURS}
        buyer_holds.delete(profile_key)
        buyer_holds.audit("return", hold=again, returned_by=email, role=str(role or ""))
        return 200, {"ok": True, "held": False}
    finally:
        lease.release()


def account_profile_key(account_label: str) -> str:
    """The physical profile key of an account in this child's map ("" when it is not there)."""
    from src.fb_ads_rpa.profile_lease import physical_profile_key

    entry = _take_entry(account_label)
    pid = str(getattr(entry, "profile_id", "") or "").strip() if entry is not None else ""
    try:
        return physical_profile_key(pid) if pid else ""
    except ProfileLeaseError:
        return ""

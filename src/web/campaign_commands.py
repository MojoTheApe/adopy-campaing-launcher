"""Эндпоинты команд над кампаниями: превью, исполнение, статус (ACL-1800).

Только при `ACL_FB_BACKEND=api`; при `rpa` — чёткий отказ. Сессию (профиль →
вкладка → клиент Graph) даёт тот же `account_spend_api._session`, что и чтениям:
охлаждения (190/368/checkpoint), очередь мест по памяти и правило «чужой
профиль не останавливаем» — оттуда. Браузер для превью и для записи берётся
тем же замком профиля, что у чтений и публикации.

Логика — в `src/fb_api/commands.py`; здесь только проводка и коды ответов.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Any

from src.fb_api import bulk_edit as _bulk  # noqa: F401 - registers the bulk-edit runner (ACL-2457)
from src.fb_api import commands as _cmd
from src.fb_api.graph import GraphError, GraphStop

BACKEND_ENV = "ACL_FB_BACKEND"
RPA_REFUSAL = ("Campaign commands need the Graph API backend (ACL_FB_BACKEND=api). "
               "This machine uses the RPA backend, so nothing was changed.")


def api_enabled() -> bool:
    from src.web import publish_api

    return publish_api.api_enabled()


def _failure(account: str, exc: BaseException) -> str:
    from src.analysis_agent import account_spend_api as _api

    return _api._failure(account, exc)[0]


def _refusal(exc: _cmd.CommandRefused) -> tuple[dict, int]:
    return {"error": str(exc), "code": exc.code}, exc.status


BIND_HOST_ENV = "ACL_BIND_HOST"
LOOPBACK_REFUSAL = ("Campaign commands are only available when the dashboard listens on this "
                    "computer alone (127.0.0.1). It is bound to a network address, so nothing "
                    "was changed.")


def bound_to_loopback() -> bool:
    """Адрес привязки сервера (его ставит `serve.py`) — loopback. Не известен — нет."""
    import ipaddress
    import os

    host = (os.environ.get(BIND_HOST_ENV) or "").strip().strip("[]")
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _guard() -> tuple[dict, int] | None:
    if not api_enabled():
        return {"error": RPA_REFUSAL, "code": "rpa_backend"}, 409
    if not bound_to_loopback():
        return {"error": LOOPBACK_REFUSAL, "code": "not_loopback"}, 403
    return None


#: ACL-2457: the reason the bulk-edit control shows on the RPA backend.
BULK_RPA_REASON = "API backend only"


def availability() -> dict:
    """Что страница может предлагать: включены ли команды и почему нет. Ничего не читает у Meta."""
    if not api_enabled():
        return {"available": False, "code": "rpa_backend", "reason": "Needs ACL_FB_BACKEND=api",
                "bulk": {"available": False, "reason": BULK_RPA_REASON, "max_campaigns": 0}}
    if not bound_to_loopback():
        reason = "Only when the dashboard listens on this computer alone (127.0.0.1)"
        return {"available": False, "code": "not_loopback", "reason": reason,
                "bulk": {"available": False, "reason": reason, "max_campaigns": 0}}
    from src.fb_api import bulk_edit

    # ACL-2668, решение 30: потолка объектов на команду нет — сервер идёт кусками сам.
    return {"available": True, "code": "", "reason": "",
            "bulk": {"available": True, "reason": "",
                     "max_campaigns": min(bulk_edit.MAX_CAMPAIGNS, max(1, (_cmd.call_ceiling() - 5) // 3))}}


def run_preview(body: dict[str, Any], *, sessions=None) -> tuple[dict, int]:
    refused = _guard()
    if refused:
        return refused
    account = str(body.get("account") or "")
    try:
        from src.analysis_agent import campaign_inventory
        saved = campaign_inventory.get_snapshot(account)
        baseline = {}
        if saved is not None:
            for level, rows in (("campaign", saved.campaigns), ("adset", saved.adsets), ("ad", saved.ads)):
                baseline.update({level + ":" + str(row["id"]): row for row in rows})
        kwargs = {"baseline": baseline} if baseline else {}
        op = _cmd.preview(_cmd.get_store(), sessions or _sessions(), account=account,
                          actor=body.get("actor"), command=str(body.get("command") or ""),
                          value=body.get("value"), targets=body.get("targets"), **kwargs)
    except _cmd.CommandRefused as exc:
        if exc.code == "stale":
            _refresh_stale({"account": account})
        return _refusal(exc)
    except (GraphStop, GraphError) as exc:
        return {"error": _failure(account, exc), "code": getattr(exc, "kind", "")}, 502
    except Exception as exc:  # noqa: BLE001 — профиль не открылся и т. п.
        return {"error": _failure(account, exc), "code": getattr(exc, "code", "")}, 503
    return op, 200


def run_bulk_preview(body: dict[str, Any], *, sessions=None) -> tuple[dict, int]:
    """ACL-2457: preview of one change set over several campaigns of one account. Writes nothing."""
    refused = _guard()
    if refused:
        return {**refused[0], "error": BULK_RPA_REASON if refused[0].get("code") == "rpa_backend"
                else refused[0]["error"]}, refused[1]
    account = str(body.get("account") or "")
    try:
        from src.fb_api import bulk_edit

        op = bulk_edit.preview(_cmd.get_store(), sessions or _sessions(), account=account, actor=body.get("actor"),
                               changes=body.get("changes"), campaigns=body.get("campaigns"))
    except _cmd.CommandRefused as exc:
        return _refusal(exc)
    except (GraphStop, GraphError) as exc:
        return {"error": _failure(account, exc), "code": getattr(exc, "kind", "")}, 502
    except Exception as exc:  # noqa: BLE001 — профиль не открылся и т. п.
        return {"error": _failure(account, exc), "code": getattr(exc, "code", "")}, 503
    return op, 200


def run_execute(body: dict[str, Any], *, sessions=None) -> tuple[dict, int]:
    refused = _guard()
    if refused:
        return refused
    try:
        op = _cmd.execute(_cmd.get_store(), sessions or _sessions(), revision_id=str(body.get("revision_id") or ""),
                          idempotency_key=str(body.get("idempotency_key") or ""),
                          after_write=_refresh_after_write, on_stale=_refresh_stale,
                          after_release=_refresh_after_release)
    except _cmd.CommandRefused as exc:
        return _refusal(exc)
    return op, 202 if op.get("state") in (_cmd.RUNNING, _cmd.VERIFYING) else 200


def _refresh_after_write(op: dict, sess: Any) -> None:
    """ACL-2789: внутри сессии только правим строку по результату сверки; Graph не трогаем.

    Полное чтение списка идёт после отпускания профиля (`_refresh_after_release`).
    """
    from src.analysis_agent import campaign_inventory

    campaign_inventory.apply_confirmed(op["account"], op.get("affected") or [])


_PENDING: set[str] = set()
_PENDING_LOCK = threading.Lock()


def _refresh_after_release(op: dict) -> None:
    """ACL-2789: обновить список после отпускания профиля; одно чтение на серию команд.

    Отложенное обновление принадлежит аккаунту: если после записи на нём ещё идёт другая
    команда, пометка остаётся, и чтение делает та команда, что закончит последней, при любом
    исходе (успех, отказ, сбой). Очередь к тому же склеивает заявки одного аккаунта.
    """
    account = op["account"]
    with _PENDING_LOCK:
        if _cmd.wrote(op):
            _PENDING.add(account)
        if account not in _PENDING or _cmd.get_store().others_running(account, op.get("op_id", "")):
            return
        _PENDING.discard(account)
    _refresh_stale(op)


def _refresh_stale(op: dict) -> None:
    from src.analysis_agent import account_refresh

    q = account_refresh.queue()
    q.request(op["account"], "action", force=True)
    q.start()


def get_status(op_id: str) -> tuple[dict, int]:
    refused = _guard()
    if refused:
        return refused
    op = _cmd.status(_cmd.get_store(), op_id)
    if op is None:
        return {"error": "Unknown operation."}, 404
    return op, 200


def account_history(account: str, limit: int = 20, assignment_ref: str = "") -> tuple[dict, int]:
    """Журнал команд одного аккаунта («What was changed here» под его строкой).

    Только чтение локального журнала, Meta не трогается и бэкенд не важен: журнал показывают и там, где команды выключены. Превью в журнал не
    попадает (`history()` их отсекает): нажатие без подтверждения ничего не меняло.

    ACL-3656: с ``assignment_ref`` (веб) — ещё команды других людей в этом кабинете, с их именем в ``by``.
    """
    account = str(account or "").strip()
    if not account:
        return {"ok": False, "error": "account is required"}, 400
    ops = [o for o in _cmd.get_store().history(limit=500) if o.get("account") == account]
    keep = ("op_id", "state", "command", "value", "currency", "actor", "created_at", "summary", "message")
    # ACL-3656: время записи — подтверждение, а не превью
    entries = [{**{k: o.get(k) for k in keep}, "created_at": o.get("confirmed_at") or o.get("created_at")} for o in ops]
    unread = False
    if assignment_ref:
        from src.web import team_accounts, web_child

        me = web_child.user_namespace()
        theirs = team_accounts.changes(assignment_ref=assignment_ref)
        unread = theirs is None
        entries += [{**{k: c.get(k) for k in keep if k != "actor"}, "by": c.get("name") or ""}
                    for c in theirs or [] if c.get("by") != me]
        entries.sort(key=lambda e: str(e.get("created_at") or ""), reverse=True)
    return {"ok": True, "entries": entries[:max(1, min(200, limit))], **({"others_unread": True} if unread else {})}, 200


def _sessions():
    """Точка подмены в тестах: `open_session(account, commands)`."""
    return open_session


@contextmanager
def open_session(account: str, commands: bool):
    """Сессия под замком профиля (читатель браузера + очередь профиля), как у чтений.

    Профиль, который поднят не нами, не останавливается — это делает `_session`.
    """
    from src.analysis_agent import account_spend as _as
    from src.analysis_agent import account_spend_api as _api
    from src.fb_ads_rpa.operations import browser_operation, profile_lock

    from src.fb_api.connection import user_started_action

    # ACL-2272: preview/execute are started by the person, so they may bring up a closed profile.
    # ACL-2790: команда стоит в очереди с момента ожидания замка — профиль после чтения не закрывается.
    with _as.action_queued(account), browser_operation.reading(), profile_lock(_as._profile_key(account)):
        # ACL-2652: a budget/status/bulk edit is a person's write: it may pass an auth hold (code 31) and make one
        # real attempt. The hold file is cleared only after Meta answers; a failure before any call keeps it.
        from src.fb_api import account_blocks as _blocks
        # ACL-2791: превью (commands=False) берёт тот же режим графа, что и выполнение, - без повторной передачи токена
        extra = {} if commands else {"preview": True}
        # ACL-2668: and a held profile is probed like Retry (healthy page lifts the hold, else the reason shows).
        with (_blocks.person_edit(), user_started_action(), _blocks.problem_action("command"),
              _api._session(account, commands=commands, **extra) as sess):
            yield sess

"""ACL-3634: тонкий клиент ребёнка веб-режима к данным команды в шлюзе (`web_gateway/team_data.py`).

Адрес и токен — те же, что у мест профилей (`RemoteSlots`), ключ — того, кто вошёл.
Только веб-версия: на Desktop у каждого своя машина, чужих папок там нет.
"""
from __future__ import annotations

import logging
from datetime import datetime

from src.web import operational_auth, web_child

log = logging.getLogger(__name__)

DESKTOP_MESSAGE = "Team data is available on the website."
UNAVAILABLE_MESSAGE = "Team accounts could not be loaded. Try again."
KEY_HEADER = "x-acl-user-key"
NOTE_UNKNOWN_MESSAGE = "It is not known whether the note was saved. Refresh the page before you write it again."
#: Шлюз сам ждёт Hub до 10 секунд и файл заметок до 5.
TIMEOUT_S = 20.0
#: ACL-3656: без имён кампании и история показываются всё равно — долго их не ждут.
CHANGES_TIMEOUT_S = 5.0


def _remote():
    from src.web import publish_jobs

    return publish_jobs._slots._remote  # noqa: SLF001 - один клиент координатора на процесс


def call(path: str, body: dict) -> tuple[int, dict]:
    """`(HTTP-код, ответ)` для маршрута дашборда. Блокирующий: звать вне цикла событий."""
    if not web_child.is_web_child():
        return 409, {"ok": False, "error": DESKTOP_MESSAGE}
    try:
        _, key = operational_auth._named_key()  # noqa: SLF001
    except operational_auth.Denied as exc:
        return exc.status, {"ok": False, "error": str(exc)}
    try:
        remote = _remote()
        status, data = remote._http_post(path, body, headers={KEY_HEADER: key},  # noqa: SLF001
                                         timeout=CHANGES_TIMEOUT_S if path == "/team/changes" else TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - шлюз недоступен или клиента нет
        log.warning("Team data: the gateway did not answer (%s)", type(exc).__name__)
        return 503, {"ok": False, "error": NOTE_UNKNOWN_MESSAGE if path == "/team/note" else UNAVAILABLE_MESSAGE}
    # Ответ самих маршрутов несёт `ok`; отказ охраны входа (старый токен) — нет.
    if not isinstance(data, dict) or "ok" not in data:
        return 503, {"ok": False, "error": UNAVAILABLE_MESSAGE}
    return status, data


# -- the feed of a team lead (ACL-3635) ---------------------------------------

NOT_THIS_ACCOUNT = "The saved campaigns are of another account. Refresh the page."


def _local(iso) -> str:
    """The read time as this machine's account states write it, or ""."""
    try:
        return datetime.fromisoformat(str(iso)).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return ""


def _state(item: dict) -> dict:
    """The state of the account by the same rules as an own one. The spend is added by the page."""
    from src.fb_api.account_status import map_status
    from src.web.account_state import account_state

    status, failed = item.get("status") or {}, (item.get("status") or {}).get("failed") or {}
    code, text = ("", "") if status.get("account_status") is None else map_status(
        status["account_status"], status.get("disable_reason"))
    got = account_state({"act_id": "-", "status": {
        "status": code, "status_text": text, "at": _local(item.get("saved_at")),
        "tried_at": _local(failed.get("at")), "tried_error": failed.get("code") or ""}})
    return {"key": got["key"], "line": got.get("status_line") or got.get("status_tip") or ""}


def listed() -> tuple[int, dict]:
    """`/team/accounts` for the page: buyers by the key of the feed instead of emails, and the shown state."""
    from src.analysis_agent import account_names
    from src.web import company_teams

    status, data = call("/team/accounts", {})
    if status != 200 or not data.get("ok"):
        return status, data
    items = [dict(item) for item in data["accounts"]]
    keys = company_teams.buyer_keys({item.get("owner") or "" for item in items if not item["own"]})
    for item in items:
        item["buyer"] = keys.get(item.pop("owner", ""), "")
        item["key"] = account_names.account_key(item["account_name"])
        item["state"] = _state(item)
    return 200, {"ok": True, "accounts": items}


def changes(**which) -> list[dict] | None:
    """ACL-3656: the campaign commands of everybody in one account (``assignment_ref``, or ``account`` for an own one).

    Only on the website. None: they could not be read (no answer, a refusal, an older gateway)."""
    if not web_child.is_web_child():
        return []
    status, data = call("/team/changes", which)
    return data.get("changes") or [] if status == 200 and data.get("ok") else None


def saved_list(ref: str, account: str):
    """The saved campaign list of a member's account (`Snapshot`) with what this lead changed after it was read.

    `account` is the name the statistics use: a list of another account is refused. Raises `operational_auth.Denied`."""
    from src.analysis_agent import campaign_inventory as ci

    status, data = call("/team/inventory", {"assignment_ref": ref})
    if status != 200 or not data.get("ok"):
        raise operational_auth.Denied(status if status >= 400 else 503, str(data.get("error") or UNAVAILABLE_MESSAGE))
    if data.get("own") or not _is_line_of(account, data.get("account_name"), ref):
        raise operational_auth.Denied(409, NOT_THIS_ACCOUNT)
    raw = data.get("snapshot")
    if not isinstance(raw, dict):
        return None
    raw["account"] = data["account_name"]           # the name commands go by
    _put_own_changes(raw, data.get("saved_at"))
    return ci._snapshot_from(raw)  # noqa: SLF001


def _is_line_of(line: str, name, ref: str) -> bool:
    """The line of the statistics is this account: its full name, or its number while the buyer has one such account.

    The same rule as `teamItem` of company_traffic.js. Only the short name asks the Hub about the other accounts."""
    if operational_auth.spelled(line) == operational_auth.spelled(name):
        return True
    if not operational_auth.short_name_of(line, name):
        return False
    rows = [row for row in operational_auth.scope()["accounts"] if isinstance(row, dict)]
    owner = next((row.get("user_email") for row in rows if row.get("assignment_ref") == ref), None)
    fits = [row.get("assignment_ref") for row in rows if row.get("user_email") == owner and (
        operational_auth.spelled(row.get("account_name")) == operational_auth.spelled(line)
        or operational_auth.short_name_of(line, row.get("account_name")))]
    return owner is not None and fits == [ref]


def _put_own_changes(raw: dict, saved_at) -> None:
    """Meta confirmed them, but the owner's list is read again only on the owner's side. A later change by the owner stays."""
    from src.analysis_agent import campaign_inventory as ci
    from src.fb_api import commands

    try:
        read = datetime.fromisoformat(str(saved_at))
        for op in reversed(commands.get_store().history(limit=500)):
            if op.get("account") == raw["account"] and op.get("updated_at") and (
                    datetime.fromisoformat(op["updated_at"].replace("Z", "+00:00")) > read):
                ci.put_confirmed(raw, op.get("affected") or [], at=op["updated_at"])
    except (TypeError, ValueError):
        log.warning("Team data: the time of the saved list is not known, own changes are not added")

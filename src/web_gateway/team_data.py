"""ACL-3634: статус, заметка и сохранённый список кампаний аккаунтов команды.

У каждого сотрудника веб-версии свой процесс и своя папка, поэтому тимлид не видит
сохранённое у своих людей. Читает и пишет шлюз (не браузер и не процесс тимлида), на
входе координатора мест: тот же токен и только loopback.

* Каждый запрос несёт Hub-ключ человека; `GET /v1/operational-scope` спрашивается каждый раз,
  права не кэшируются. Кто человек и что ему видно — только из ответа Hub.
* Вызывающий называет только `assignment_ref`: ни владельца, ни почты, ни пути.
* Свои строки — всем; чужие — только `team_lead` (в его области у Hub лишь свои люди).
* Ключи, почты, заметки и пути в журнал не пишутся.
* ACL-3656: кто менял кампании кабинета — из журналов команд в папках людей. Автор — тот, кто вошёл: веб-команда
  пишет его почту в `actor`, и она обязана совпасть с папкой. Наружу уходит имя и отпечаток, не почта.
"""
from __future__ import annotations

import asyncio
import hashlib
import http.client
import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from src.analysis_agent import campaign_inventory as inventory
from src.web import account_notes
from src.web.buyer_holds import display_name
from src.web.operational_auth import _canonical, _named, note_identity, same_label, saved_binding
from src.web.team_accounts import KEY_HEADER
from src.web_gateway.children import holder_of, multi_node, user_dir
from src.web_gateway.config import GatewayConfig

log = logging.getLogger(__name__)

INVENTORY_FILE = "campaign_inventory.json"
NOTES_FILE = "account_notes.json"
HISTORY_FILE = "campaign_command_history.jsonl"
CHANGES_MAX = 200
HUB_TIMEOUT_S = 10.0
NOTE_WAIT_S = 5.0         # вместе с Hub меньше, чем ждёт ребёнок: отказ не должен означать запись позже
ROLES = frozenset({"admin", "team_lead", "buyer"})

SIGN_IN = "Sign in to your authorized Web workspace."
REFUSED = "Current Hub authorization refused this operation."
OUTSIDE = "The account assignment is outside your current operational scope."
UNAVAILABLE = "Current Hub authorization is unavailable."
NOT_LOADED = "Team accounts could not be loaded. Try again."
NOT_SAVED = "Could not save the note. Try again."
SEVERAL_SERVERS = "Team accounts are not available while several servers are in use."

#: get(url, key) -> (status, json|None)
Get = Callable[[str, str], "tuple[int, Any]"]


class Refused(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _urllib_get(url: str, key: str) -> tuple[int, Any]:
    import urllib.error
    import urllib.request

    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}", "User-Agent": "acl-web-gateway"})
    try:
        with urllib.request.urlopen(req, timeout=HUB_TIMEOUT_S) as res:  # noqa: S310 - адрес хаба из настроек
            raw, status = res.read(), res.status
    except urllib.error.HTTPError as err:
        raw, status = b"", err.code
    try:
        return status, json.loads(raw.decode("utf-8")) if raw else None
    except ValueError:
        return status, None


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _valid_row(row: Any) -> bool:
    return (isinstance(row, dict) and isinstance(row.get("account_name"), str) and bool(_text(row.get("user_email")))
            and bool(re.fullmatch(r"[0-9a-f]{64}", _text(row.get("assignment_ref")))))


def _allowed(hub_url: str, key: str, get: Get) -> list[tuple[dict, bool]]:
    """Назначения, которые человеку можно видеть сейчас: `(строка Hub, своя ли)`."""
    if not key:
        raise Refused(401, SIGN_IN)
    try:
        status, data = get(f"{hub_url.rstrip('/')}/v1/operational-scope", key)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        log.warning("Team data: the Hub did not answer (%s)", type(exc).__name__)
        raise Refused(503, UNAVAILABLE) from None
    if status == 401:
        raise Refused(401, SIGN_IN)
    if status == 403:
        raise Refused(403, REFUSED)
    actor = data.get("actor") if status == 200 and isinstance(data, dict) else None
    rows = data.get("accounts") if isinstance(actor, dict) else None
    if (not isinstance(actor, dict) or not _text(actor.get("email")) or actor.get("role") not in ROLES
            or not isinstance(rows, list) or not all(_valid_row(row) for row in rows)):
        log.warning("Team data: the Hub scope could not be used (status %s)", status)
        raise Refused(503, UNAVAILABLE)
    me = _text(actor["email"]).lower()
    pairs = [(row, _text(row["user_email"]).lower() == me) for row in rows]
    return [(row, own) for row, own in pairs if own or actor["role"] == "team_lead"]


def _row(allowed: list[tuple[dict, bool]], ref: Any) -> tuple[dict, bool]:
    found = [(row, own) for row, own in allowed
             if isinstance(ref, str) and row["assignment_ref"] == ref and _text(row["account_name"])]
    if len(found) != 1:
        raise Refused(403, OUTSIDE)
    return found[0]


class _Owners:
    """Файлы владельцев на один запрос: каждый разбирается один раз. Чтение ничего не создаёт."""

    def __init__(self, cfg: GatewayConfig, allowed: list[tuple[dict, bool]]):
        self.cfg = cfg
        self._rows = [row for row, _ in allowed]
        self._same: dict[str, Callable] = {}
        self._records: dict[str, dict] = {}
        self._notes: dict[str, dict] = {}

    def records(self, email: str) -> dict:
        if email not in self._records:
            self._records[email] = inventory.read_records(user_dir(self.cfg, email) / INVENTORY_FILE)
        return self._records[email]

    def same(self, email: str) -> Callable:
        """Какой это аккаунт владельца: то же правило, что у его собственной страницы."""
        if email not in self._same:
            self._same[email] = note_identity(self._rows, email, self.records(email))
        return self._same[email]

    def note_doubt(self, email: str, account: str) -> str:
        """ACL-3635: почему владелец может не увидеть заметку: у него есть похожее имя, а что это один аккаунт, не
        доказано (`similar`), или его страница этот аккаунт ещё не читала и имя на ней неизвестно (`unread`)."""
        records, same = self.records(email), self.same(email)
        self.note(email, account)
        if any(same(label) == same(account) for label in records):
            return ""
        return "similar" if any(same_label(label, account) and same(label) != same(account)
                                for label in {*records, *self._notes[email]}) else "unread"

    def note(self, email: str, account: str) -> str:
        if email not in self._notes:
            self._notes[email] = account_notes.ByAccount(
                account_notes.load(user_dir(self.cfg, email) / NOTES_FILE), self.same(email))
        return self._notes[email].get(account, "")


def _saved(owners: _Owners, row: dict) -> tuple[inventory.Snapshot | None, dict | None]:
    """Снимок и последняя неудачная попытка этой привязки. Другая привязка — «не читали»."""
    name, records, same = _text(row["account_name"]), owners.records(row["user_email"]), owners.same(row["user_email"])
    current = saved_binding(row)
    for label in sorted(records, key=lambda k: (k != name, k)):
        rec = records[label]
        if not isinstance(rec, dict) or (label != name and same(label) != same(name)):
            continue
        expected = rec.get("machine_binding")
        if expected is not None and expected != current:
            continue
        raw, attempt = rec.get("snapshot"), rec.get("attempt")
        try:
            snap = inventory._snapshot_from(raw) if isinstance(raw, dict) else None  # noqa: SLF001
        except TypeError:
            snap = None
        return snap, attempt if isinstance(attempt, dict) else None
    return None, None


def _saved_at(snap: inventory.Snapshot | None) -> str | None:
    if snap is None:
        return None
    if snap.finished_at_utc:
        return str(snap.finished_at_utc)
    try:                                    # старый снимок: только местное время этой же машины
        read = time.mktime(time.strptime(snap.finished_at, "%Y-%m-%d %H:%M:%S"))
    except (TypeError, ValueError, OverflowError):
        return None
    return datetime.fromtimestamp(read, timezone.utc).isoformat(timespec="seconds")


def _summary(row: dict, own: bool, owners: _Owners) -> dict:
    snap, attempt = _saved(owners, row)
    saved_at = _saved_at(snap)
    failed = None
    if attempt and (not saved_at or str(attempt.get("at_utc") or "") > saved_at):
        failed = {"code": _text(attempt.get("code")), "stop": _text(attempt.get("stop")),
                  "at": _text(attempt.get("at_utc")) or None}
    counts = None if snap is None else {
        level: len(getattr(snap, level) or []) for level in ("campaigns", "adsets", "ads")}
    return {"assignment_ref": row["assignment_ref"], "account_name": _text(row["account_name"]), "own": own,
            "owner": _text(row["user_email"]).lower(), "ready": row.get("ready") is True,
            "note": owners.note(row["user_email"], _text(row["account_name"])),
            "note_doubt": owners.note_doubt(row["user_email"], _text(row["account_name"])),
            "status": {"account_status": None if snap is None else snap.account_status,
                       "disable_reason": None if snap is None else snap.disable_reason, "failed": failed},
            "saved_at": saved_at, "counts": counts}


def accounts(cfg: GatewayConfig, allowed: list, body: dict) -> dict:
    owners = _Owners(cfg, allowed)
    return {"ok": True, "accounts": [_summary(row, own, owners) for row, own in allowed
                                     if _text(row["account_name"])]}


def one_inventory(cfg: GatewayConfig, allowed: list, body: dict) -> dict:
    row, own = _row(allowed, body.get("assignment_ref"))
    snap, _ = _saved(_Owners(cfg, allowed), row)
    data = None
    if snap is not None:
        data = snap.to_dict()
        data.update(error="", problems=[])          # тексты ошибок могут называть пути этой машины
    return {"ok": True, "assignment_ref": row["assignment_ref"], "account_name": _text(row["account_name"]),
            "own": own, "saved_at": _saved_at(snap), "snapshot": data}


def save_note(cfg: GatewayConfig, allowed: list, body: dict) -> dict:
    row, _ = _row(allowed, body.get("assignment_ref"))
    text, was = body.get("text"), body.get("was")
    if not isinstance(text, str) or not isinstance(was, str):
        raise Refused(400, "text and was must be strings")
    name, same = _text(row["account_name"]), _Owners(cfg, allowed).same(row["user_email"])
    path = user_dir(cfg, row["user_email"]) / NOTES_FILE
    saved = {"ok": True, "assignment_ref": row["assignment_ref"], "note": ""}
    if not text.strip() and not was.strip() and not path.exists():
        return saved                                # стирать нечего: папку владельца не заводим
    report: dict = {}
    try:
        if was.strip() and not path.exists():
            raise account_notes.NoteOutdated(name, "")
        items = account_notes.set_note(name, text, was=was, path=path, same=same, report=report,
                                       wait_s=NOTE_WAIT_S)
    except account_notes.NoteOutdated as exc:
        return {"ok": False, "error": "The note changed meanwhile", "note": exc.current}
    except ValueError as exc:
        raise Refused(400, str(exc)) from None
    except OSError as exc:
        log.warning("Team data: a note was not saved (%s)", type(exc).__name__)
        raise Refused(500, NOT_SAVED) from None
    saved["note"] = items.get(name, "")
    if report.get("set_aside"):
        saved["warning"] = "The notes file was damaged; a copy was kept."
    return saved


def _journal(path, act: str) -> list[dict]:
    """Последнее состояние каждой команды кабинета из журнала. Только чтение: `OperationStore` при загрузке пишет.

    Журнал читается весь, но по строке: каждый переход команды повторяет запись целиком, и одна большая команда
    занимает мегабайты, а в памяти остаётся только её последняя запись."""
    ops: dict[str, dict] = {}
    mark = act.encode()
    try:
        with path.open("rb") as fh:
            for line in fh:
                if mark not in line:
                    continue
                try:
                    op = json.loads(line.decode("utf-8"))
                except ValueError:                  # оборванная или недописанная строка
                    continue
                if (isinstance(op, dict) and op.get("op_id") and op.get("state") != "Preview"
                        and _canonical(op.get("act")) == act):
                    ops[str(op["op_id"])] = op
    except OSError:
        return []
    return list(ops.values())


def _at(op: dict) -> str:
    """Время подтверждения; у команд до ACL-3656 его нет — время превью."""
    return str(op.get("confirmed_at") or op.get("created_at") or "")


def _names(ask: Callable[[str], "tuple[int, Any]"]) -> dict:
    """`match` человека -> его имя в Hub. Hub не ответил — пусто."""
    try:
        status, data = ask("/v1/company-teams")
    except (OSError, ValueError, http.client.HTTPException) as exc:
        log.warning("Team data: the names were not read (%s)", type(exc).__name__)
        return {}
    rows = data.get("buyers") if status == 200 and isinstance(data, dict) else None
    return {row.get("match"): _text(row.get("name")) for row in rows or [] if isinstance(row, dict)}


def _match(email: str) -> str:
    """Как Hub называет человека без почты (ACL-3556). Не из `company_teams`: тот тянет в шлюз статистику."""
    return hashlib.sha256(f"acl-company-teams:{email}".encode("utf-8")).hexdigest()


def changes(cfg: GatewayConfig, allowed: list, body: dict, ask: Callable) -> dict:
    """ACL-3656: команды всех людей над одним кабинетом, который человеку виден: по `assignment_ref` или по имени
    своего аккаунта. Только по назначению, которое Hub считает готовым; `owner` — команда владельца этого назначения."""
    if body.get("assignment_ref"):
        rows = [_row(allowed, body.get("assignment_ref"))[0]]
    else:
        rows = _named([row for row, own in allowed if own], _text(body.get("account")))
    if body.get("assignment_ref") and rows[0].get("ready") is not True:
        raise Refused(403, OUTSIDE)
    rows = [row for row in rows if row.get("ready") is True]
    acts = {_canonical(row.get("ad_account_id")) or _canonical(row.get("canonical_id")) for row in rows} - {""}
    if len(acts) != 1:                          # неясно, какой это кабинет: имён нет
        return {"ok": True, "changes": []}
    act = acts.pop()
    folders = [p for p in cfg.users_dir.iterdir() if p.is_dir()] if cfg.users_dir.is_dir() else []
    found = [(folder.name, op) for folder in folders for op in _journal(folder / HISTORY_FILE, act)]
    found.sort(key=lambda pair: _at(pair[1]), reverse=True)
    viewer = {holder_of(row["user_email"]) for row, own in allowed if own}
    owners = {holder_of(row["user_email"]) for row in rows}
    names: dict | None = None
    out = []
    for holder, op in found[:CHANGES_MAX]:
        author, name = _text(op.get("actor")).lower(), ""
        if holder not in viewer and "@" in author and holder_of(author) == holder:
            names = _names(ask) if names is None else names
            # админа в списке людей Hub нет: тогда часть его почты до «@», как у занятых профилей (ACL-3173)
            name = names.get(_match(author)) or ""
            if not name or "@" in name:
                name = display_name(author)
        saved = [str(i.get("id")) for i in op.get("affected") or [] if isinstance(i, dict) and i.get("result") == "saved"]
        out.append({**{k: op.get(k) for k in ("op_id", "state", "command", "value", "currency", "summary", "message")},
                    "created_at": _at(op), "saved": saved, "by": holder, "name": name, "owner": holder in owners})
    return {"ok": True, "changes": out}


def register(app: FastAPI, cfg: GatewayConfig, *, hub_url: str | None = None, get: Get = _urllib_get) -> None:
    """Маршруты на входе координатора мест: токен и отказ внешним запросам проверяет он сам."""
    hub = str(hub_url if hub_url is not None else cfg.hub_url)

    def route(path: str, handler: Callable[..., dict], *, asks_hub: bool = False) -> None:
        def answer(key: str, body: dict) -> JSONResponse:
            try:
                allowed = _allowed(hub, key, get)
                if multi_node(cfg):         # папка человека может лежать на другом сервере: заметка раздвоилась бы
                    raise Refused(409, SEVERAL_SERVERS)
                more = [lambda what: get(f"{hub.rstrip('/')}{what}", key)] if asks_hub else []
                data = handler(cfg, allowed, body, *more)
            except Refused as exc:
                return JSONResponse({"ok": False, "error": str(exc)}, status_code=exc.status)
            except Exception as exc:  # noqa: BLE001 - трассировка назвала бы пути и данные
                log.error("Team data request failed (%s)", type(exc).__name__)
                return JSONResponse({"ok": False, "error": NOT_LOADED}, status_code=503)
            return JSONResponse(data, status_code=200 if data["ok"] else 409)

        async def endpoint(request: Request):
            try:
                body = await request.json()
            except Exception:
                body = {}
            return await asyncio.to_thread(answer, (request.headers.get(KEY_HEADER) or "").strip(),
                                           body if isinstance(body, dict) else {})

        app.add_api_route(path, endpoint, methods=["POST"])

    route("/team/accounts", accounts)
    route("/team/inventory", one_inventory)
    route("/team/note", save_note)
    route("/team/changes", changes, asks_hub=True)

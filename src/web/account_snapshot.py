"""ACL-3248: снимки своих аккаунтов на хаб (состояние, спенд, лиды, FTD за сегодня и вчера).

Тимлид видит числа байеров только из хаба, а считает их машина каждого байера. Поэтому любая
вошедшая установка (байер, тимлид, админ — роль не важна) после сборки Home отправляет
`POST /v1/my-snapshots` (ACL-3244) с ключом юзера, только по аккаунтам, назначенным ему на хабе.

- Без таймеров: запуск из сборки Home, в фоновом потоке. Страница его не ждёт; ошибка — строка в логе.
- Нет ключа — ничего не происходит, Home как раньше.
- Уходят только изменённые строки; последние принятые значения — в файле машины `account_snapshots_sent.json`.
- `not_yours` за этот день больше не отправляется (на следующий день — одна новая попытка); хаб
  не отвечает — ничего не запоминаем, изменённые строки уйдут со следующей сборкой Home.
- В запросе только ALLOWED_FIELDS: ни прокси, ни трекинг-ссылок, ни ключей.
"""
from __future__ import annotations

import json
import logging
import threading
from datetime import date, timedelta
from typing import Iterable

from src.web import user_accounts as ua

log = logging.getLogger(__name__)

#: Ровно поля строки, которые принимает хаб. Ничего другого в запрос не попадает.
ALLOWED_FIELDS = ("account_name", "day", "state", "state_reason", "spend", "leads", "ftd", "currency")
STATES = ("active", "issue", "dead", "new", "unknown")
MAX_ROWS = 500
REASON_MAX = 200
NAME_MAX = 200
#: Спенд книги — колонка `$ Spend`.
CURRENCY = "USD"
SENT_FILE = "account_snapshots_sent.json"

_run_lock = threading.Lock()


def _key(name: str, day: str) -> str:
    return f"{name.casefold()}|{day}"


# -- что отправлять ---------------------------------------------------------------

def items_from_view(view: dict) -> list[dict]:
    """Строки карты Home -> [{account, alias, country, state, reason}]. Дёшево, без книги."""
    out = []
    for mc in (view or {}).get("countries") or []:
        if mc.get("virtual"):
            continue
        for r in mc.get("rows") or []:
            name = str(r.get("account") or "").strip()
            if not name:
                continue
            st = r.get("state") if isinstance(r.get("state"), dict) else {}
            out.append({"account": name, "alias": str(r.get("workbook_alias") or ""),
                        "country": str(mc.get("country") or ""), "state": str(st.get("key") or "unknown"),
                        "reason": str(st.get("short_reason") or "")})
    return out


def _day_frame(df, day: str):
    if df is None or "Date" not in getattr(df, "columns", []):
        return None
    import pandas as pd

    days = pd.to_datetime(df["Date"], errors="coerce").dt.date
    return df[days == date.fromisoformat(day)]


def _numbers(frame, country: str, alias: str) -> dict | None:
    if frame is None or frame.empty or not country or not alias:
        return None
    from src.analysis_agent.morning_report import build_account_performance_summary

    got = build_account_performance_summary(frame, country, alias)
    return got if got.get("has_data") else None


def build_rows(items: Iterable[dict], df, today: date) -> list[dict]:
    """Строки снимков: по одной на аккаунт и день (сегодня, вчера); страны аккаунта складываются."""
    days = [today.isoformat(), (today - timedelta(days=1)).isoformat()]
    frames = {d: _day_frame(df, d) for d in days}
    rows: dict[str, dict] = {}
    for it in items:
        name = it["account"][:NAME_MAX]
        state = it["state"] if it["state"] in STATES else "unknown"
        reason = (it.get("reason") or "")[:REASON_MAX] or None
        for d in days:
            row = rows.setdefault(_key(name, d), {
                "account_name": name, "day": d, "state": state, "state_reason": reason,
                "spend": None, "leads": None, "ftd": None, "currency": None})
            num = _numbers(frames[d], it.get("country") or "", it.get("alias") or it["account"])
            if num is None:
                continue
            row["spend"] = round((row["spend"] or 0) + float(num.get("spend") or 0), 2)
            row["leads"] = (row["leads"] or 0) + int(num.get("leads") or 0)
            row["ftd"] = (row["ftd"] or 0) + int(num.get("deposits") or 0)
            row["currency"] = CURRENCY
    return [{k: r[k] for k in ALLOWED_FIELDS} for r in rows.values()]


# -- файл «уже отправлено» ----------------------------------------------------------

def _load_sent(email: str, days: set[str]) -> dict:
    data = ua._load_json(ua._local(SENT_FILE))
    if data.get("email") != email:
        return {"email": email, "sent": {}, "skip": []}
    keep = lambda k: k.rsplit("|", 1)[-1] in days  # noqa: E731
    sent = data.get("sent") if isinstance(data.get("sent"), dict) else {}
    skip = data.get("skip") if isinstance(data.get("skip"), list) else []
    return {"email": email, "sent": {k: v for k, v in sent.items() if keep(k)},
            "skip": [k for k in skip if isinstance(k, str) and keep(k)]}


def _save_sent(state: dict) -> None:
    path = ua._local(SENT_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    ua._write_json(path, state)


# -- отправка ----------------------------------------------------------------------

def _active_names(http, key: str) -> set[str] | None:
    """Ключи имён, активно назначенных юзеру на хабе; None — хаб не ответил."""
    status, _h, data = ua._get_my_accounts(http, key, "")
    if status != 200 or not isinstance(data, dict) or not isinstance(data.get("accounts"), list):
        log.info("Account snapshots: hub did not return your accounts (status %s); will retry on the next Home build.",
                 status)
        return None
    return {str(a.get("account_name") or "").casefold() for a in data["accounts"]
            if isinstance(a, dict) and not a.get("removed_at")}


def send(items: list[dict], df, *, http=None, today: date | None = None) -> dict:
    """Отправить изменённые строки. Синхронно; из сборки Home зовётся через schedule()."""
    key = ua.load_key()
    if not key:
        return {"status": "no_key"}
    http = http or ua._urllib_http
    today = today or date.today()
    days = {today.isoformat(), (today - timedelta(days=1)).isoformat()}
    state = _load_sent(ua._email_of(key), days)
    synced = ua.load_state()
    # Сначала дёшево, по файлу синхронизации: аккаунты, добавленные только на этой машине, не идут дальше.
    known = {n.casefold() for n in synced["names"]} - {n.casefold() for n in synced["sync_hidden"]}
    skip = set(state["skip"])
    rows = [r for r in build_rows([i for i in items if i["account"].casefold() in known], df, today)
            if _key(r["account_name"], r["day"]) not in skip
            and state["sent"].get(_key(r["account_name"], r["day"])) != r]
    if not rows:
        return {"status": "unchanged"}
    try:
        active = _active_names(http, key)
        if active is None:
            return {"status": "failed"}
        # Снятые на хабе (в файле синхронизации их имя остаётся) за этот день больше не проверяем.
        for r in rows:
            if r["account_name"].casefold() not in active:
                state["skip"].append(_key(r["account_name"], r["day"]))
        rows = [r for r in rows if r["account_name"].casefold() in active]
        written = not_yours = invalid = 0
        for i in range(0, len(rows), MAX_ROWS):
            chunk = rows[i:i + MAX_ROWS]
            status, _h, data = http("POST", ua.hub_url() + "/v1/my-snapshots",
                                    {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                     "User-Agent": "acl-dashboard"},
                                    json.dumps({"rows": chunk}).encode("utf-8"))
            if status != 200 or not isinstance(data, dict):
                log.info("Account snapshots were not accepted (hub status %s); will retry on the next Home build.",
                         status)
                _save_sent(state)
                return {"status": "failed", "written": written}
            reasons = {}
            for s in data.get("skipped") or []:
                if isinstance(s, dict) and isinstance(s.get("account_name"), str):
                    reasons[s["account_name"].casefold()] = s.get("reason")
            for r in chunk:
                k = _key(r["account_name"], r["day"])
                why = reasons.get(r["account_name"].casefold())
                if why == "not_yours":
                    state["sent"].pop(k, None)
                    state["skip"].append(k)
                    not_yours += 1
                else:
                    # Записанная и отвергнутая как invalid — до изменения значений не повторяем.
                    state["sent"][k] = r
                    invalid += why == "invalid"
            written += int(data.get("written") or 0)
        _save_sent(state)
        if not_yours:
            log.info("Account snapshots: %d row(s) not_yours (not assigned to you on the hub); not retried today.",
                     not_yours)
        if invalid:
            log.info("Account snapshots: %d row(s) rejected by the hub as invalid.", invalid)
        return {"status": "sent", "written": written, "not_yours": not_yours, "invalid": invalid}
    except Exception as exc:  # noqa: BLE001 - нет сети или хаб лежит: Home не страдает
        log.info("Account snapshots: hub is unreachable (%s); will retry on the next Home build.",
                 type(exc).__name__)
        return {"status": "failed"}


def _run(items: list[dict], df) -> None:
    try:
        send(items, df)
    except Exception:  # noqa: BLE001 - фоновая отправка никогда не роняет сервер
        log.exception("Account snapshots: sending failed.")
    finally:
        _run_lock.release()


def schedule(view: dict, df) -> bool:
    """Из сборки Home: отправить снимки в фоне. False — не запускали (нет ключа или отправка уже идёт)."""
    try:
        if not ua.load_key():
            return False
        if not _run_lock.acquire(blocking=False):
            return False
        try:
            items = items_from_view(view)
            threading.Thread(target=_run, args=(items, df), name="acl-account-snapshots", daemon=True).start()
        except Exception:
            _run_lock.release()
            raise
        return True
    except Exception:  # noqa: BLE001 - Home строится в любом случае
        log.exception("Account snapshots: could not start.")
        return False


def wait_idle(timeout: float) -> bool:
    """Для тестов: дождаться конца фоновой отправки."""
    if _run_lock.acquire(timeout=timeout):
        _run_lock.release()
        return True
    return False

"""ACL-3248: снимки своих аккаунтов на хаб (состояние, спенд, лиды, FTD за сегодня и вчера).

Тимлид видит числа байеров только из хаба, а считает их машина каждого байера. Поэтому любая
вошедшая установка (байер, тимлид, админ — роль не важна) после сборки Home отправляет
`POST /v1/my-snapshots` (ACL-3244) с ключом юзера, только по аккаунтам, назначенным ему на хабе.

- Без таймеров: запуск из сборки Home, в фоновом потоке. Страница его не ждёт; ошибка — строка в логе.
- Нет ключа — ничего не происходит, Home как раньше.
- Уходят только изменённые строки; последние принятые значения — в файле машины `account_snapshots_sent.json`.
- `not_yours` за этот день больше не отправляется (на следующий день — одна новая попытка); хаб
  не отвечает — изменённые строки уйдут со следующей сборкой Home.
- Состояние снимка — по числам самого дня, а не по периоду на экране; день без чисел не затирает
  уже отправленные числа этого дня.
- В запросе только ALLOWED_FIELDS: ни прокси, ни трекинг-ссылок, ни ключей.
"""
from __future__ import annotations

import contextvars
import json
import logging
import threading
import time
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
                        "reason": str(st.get("short_reason") or ""),
                        # Состояние на Home считается и по спенду выбранного периода. В снимок идёт состояние
                        # по числам самого дня: иначе смена периода на экране меняла бы его у тимлида.
                        "row": {k: r.get(k) for k in _STATE_INPUTS}})
    return out


#: Поля строки карты, из которых account_state выводит состояние (без чисел периода).
_STATE_INPUTS = ("account", "status", "hold", "act_id", "profile_id", "has_profile", "in_workbook")


def _day_state(it: dict, num: dict | None, day: date) -> tuple[str, str | None]:
    """(state, reason) аккаунта по его строке карты и числам этого дня; без строки — то, что дала карта."""
    if not isinstance(it.get("row"), dict):
        state = it.get("state") if it.get("state") in STATES else "unknown"
        return state, (it.get("reason") or "")[:REASON_MAX] or None
    from src.web import account_state as astate

    got = astate.account_state({**it["row"], "spend": (num or {}).get("spend") or 0, "has_data": num is not None},
                               day)
    state = got.get("key") if got.get("key") in STATES else "unknown"
    return state, str(got.get("short_reason") or "")[:REASON_MAX] or None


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
    src: dict[str, dict] = {}
    for it in items:
        name = it["account"][:NAME_MAX]
        for d in days:
            k = _key(name, d)
            src.setdefault(k, it)
            row = rows.setdefault(k, {"account_name": name, "day": d, "spend": None, "leads": None, "ftd": None,
                                      "currency": None})
            num = _numbers(frames[d], it.get("country") or "", it.get("alias") or it["account"])
            if num is None:
                continue
            row["spend"] = round((row["spend"] or 0) + float(num.get("spend") or 0), 2)
            row["leads"] = (row["leads"] or 0) + int(num.get("leads") or 0)
            row["ftd"] = (row["ftd"] or 0) + int(num.get("deposits") or 0)
            row["currency"] = CURRENCY
    out = []
    for k, row in rows.items():
        num = None if row["spend"] is None else {"spend": row["spend"]}
        row["state"], row["state_reason"] = _day_state(src[k], num, date.fromisoformat(row["day"]))
        out.append({f: row[f] for f in ALLOWED_FIELDS})
    return out


# -- файл «уже отправлено» ----------------------------------------------------------

def _load_sent(email: str, days: set[str]) -> dict:
    data = ua._load_json(ua._own(SENT_FILE))
    if data.get("email") != email:
        return {"email": email, "sent": {}, "skip": [], "inactive": {}}
    keep = lambda k: isinstance(k, str) and k.rsplit("|", 1)[-1] in days  # noqa: E731
    sent = data.get("sent") if isinstance(data.get("sent"), dict) else {}
    skip = data.get("skip") if isinstance(data.get("skip"), list) else []
    inactive = data.get("inactive") if isinstance(data.get("inactive"), dict) else {}
    return {"email": email, "sent": {k: v for k, v in sent.items() if keep(k) and isinstance(v, dict)},
            "skip": [k for k in skip if keep(k)],
            # Не назначен на хабе по последнему списку: ключ -> ETag синхронизации, при котором это узнали.
            # Новая синхронизация (другой ETag) снимает пропуск: аккаунт могли назначить днём.
            "inactive": {k: v for k, v in inactive.items() if keep(k)}}


def _save_sent(state: dict) -> None:
    path = ua._own(SENT_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    ua._write_json(path, state)


# -- отправка ----------------------------------------------------------------------

def _refused(status) -> None:
    if status in (401, 403):
        log.warning("Account snapshots: the hub refused your sign-in (status %s); sign in to the hub again.", status)
    else:
        log.warning("Account snapshots were not accepted (hub status %s); will retry on the next Home build.", status)


def _active_names(http, key: str) -> set[str] | None:
    """Ключи имён, активно назначенных юзеру на хабе; None — хаб не ответил."""
    status, _h, data = ua._get_my_accounts(http, key, "")
    if status != 200 or not isinstance(data, dict) or not isinstance(data.get("accounts"), list):
        _refused(status)
        return None
    return {str(a.get("account_name") or "").casefold() for a in data["accounts"]
            if isinstance(a, dict) and not a.get("removed_at")}


def _keep_numbers(row: dict, old: dict | None) -> dict:
    """Нет чисел за день сейчас, а раньше они ушли — оставить отправленные: пустое не затирает хаб."""
    if row["spend"] is None and old and old.get("spend") is not None:
        return {**row, **{k: old.get(k) for k in ("spend", "leads", "ftd", "currency")}}
    return row


def _as_hub_item(it: dict, hub_names: list[str]) -> "dict | None":
    """ACL-3062: the item under the name the hub knows. A joined account is one map row under its KLD_ name, the
    hub may list it under its rule twin (`FacebookMKTOBFM…`); numbers are still read under the map row's names.
    Two hub names equal to it by the rule — no guess: not sent, logged."""
    from src.analysis_agent.account_names import rule_split
    from src.meta_campaign_agent.ad_account_map import map_name_for

    name = it["account"]
    hub = map_name_for(hub_names, name)
    if not hub:
        hit = rule_split(name)
        if hit and sum(1 for n in hub_names if rule_split(n) == hit) > 1:
            log.warning("ACL-3062: account %s matches more than one hub account name; its snapshot was not sent",
                        name)
            return None
        return it
    if hub.casefold() == name.casefold():  # the same name: the map spelling is sent (ACL-3248)
        return it
    if not rule_split(hub) or rule_split(hub) != rule_split(name):
        return it  # only the explicit name rule makes two names one account (not a shared first word)
    return {**it, "account": hub, "alias": it.get("alias") or name}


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
    etag = synced["etag"]
    # Сначала дёшево, по файлу синхронизации: аккаунты, добавленные только на этой машине, не идут дальше.
    removed = ua.removed_keys()
    known = {n.casefold() for n in synced["names"] if not ua.is_removed(n, removed)}
    skip = set(state["skip"]) | {k for k, v in state["inactive"].items() if v == etag}
    rows = []
    hub_names = [n for n in synced["names"] if n.casefold() in known]
    for r in build_rows([i for i in (_as_hub_item(i, hub_names) for i in items) if i is not None
                         and i["account"].casefold() in known], df, today):
        k = _key(r["account_name"], r["day"])
        r = _keep_numbers(r, state["sent"].get(k))
        if k not in skip and state["sent"].get(k) != r:
            rows.append(r)
    if not rows:
        return {"status": "unchanged"}
    written = not_yours = invalid = 0
    try:
        active = _active_names(http, key)
        if active is None:
            return {"status": "failed"}
        # Снятые на хабе (в файле синхронизации их имя остаётся) до следующей синхронизации не проверяем.
        for r in rows:
            if r["account_name"].casefold() not in active:
                state["inactive"][_key(r["account_name"], r["day"])] = etag
        rows = [r for r in rows if r["account_name"].casefold() in active]
        for i in range(0, len(rows), MAX_ROWS):
            chunk = rows[i:i + MAX_ROWS]
            status, _h, data = http("POST", ua.hub_url() + "/v1/my-snapshots",
                                    {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                     "User-Agent": "acl-dashboard"},
                                    json.dumps({"rows": chunk}).encode("utf-8"))
            if status != 200 or not isinstance(data, dict):
                _refused(status)
                return {"status": "failed", "written": written}
            # Хаб называет пропущенную строку только по имени: оба дня аккаунта получают одну причину.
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
            got = data.get("written")
            got = got if isinstance(got, int) and not isinstance(got, bool) else -1
            if got != len(chunk) - sum(1 for r in chunk if r["account_name"].casefold() in reasons):
                log.warning("Account snapshots: the hub wrote %s of %d row(s) with %d skipped.",
                            data.get("written"), len(chunk), len(data.get("skipped") or []))
            written += max(got, 0)
    except OSError as exc:  # нет сети, хаб лежит, тайм-аут: Home не страдает, изменения уйдут позже
        log.info("Account snapshots: hub is unreachable (%s); will retry on the next Home build.",
                 type(exc).__name__)
        return {"status": "failed", "written": written}
    finally:
        # И при обрыве посередине: принятые чанки и пропуски не отправляются повторно.
        _save_sent(state)
    if not_yours:
        log.info("Account snapshots: %d row(s) not_yours (not assigned to you on the hub); not retried today.",
                 not_yours)
    if invalid:
        log.warning("Account snapshots: %d row(s) rejected by the hub as invalid.", invalid)
    return {"status": "sent", "written": written, "not_yours": not_yours, "invalid": invalid}


_started: list[float] = [0.0]
#: Отправка дольше этого — подозрение на зависший запрос; новые сборки Home тем временем её пропускают.
STUCK_S = 600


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
            if time.monotonic() - _started[0] > STUCK_S:
                log.warning("Account snapshots: the previous send has run for more than %d s; skipping this one.",
                            STUCK_S)
            return False
        try:
            _started[0] = time.monotonic()
            items = items_from_view(view)
            # ACL-3603: the numbers belong to the person whose page was built, also after another sign-in.
            threading.Thread(target=contextvars.copy_context().run, args=(_run, items, df), name="acl-account-snapshots", daemon=True).start()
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

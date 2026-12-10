"""ACL-3160: push per-day FTD from BI into the telemetry hub (POST /v1/bi-ftd).

  python scripts/acl_hub_bi_push.py             # read BI (READ ONLY), send to the hub
  python scripts/acl_hub_bi_push.py --dry-run   # read BI, print counts only, send nothing

Window: from the 1st of yesterday's month (or yesterday - 7, if earlier) through
yesterday, Israel time. Every run re-sends the whole window; the hub replaces the
rows of each day it receives, so a BI recount never adds up twice. The window goes
as several pushes (newest days first), each within the hub's per-push limits: at
most 45 D1 statements (the Workers Free plan allows 50 per request) and 512 KB.

Settings from the machine env (``config.paths.load_env``): ``BI_MYSQL_HOST``,
``BI_MYSQL_USER``, ``BI_MYSQL_PASSWORD`` (+ optional ``BI_MYSQL_PORT`` /
``BI_MYSQL_DATABASE`` / ``BI_MYSQL_TABLE``), ``ACL_HUB_URL`` and
``ACL_HUB_BI_PUSH_KEY`` (= the hub's ``BI_PUSH_KEY`` secret).

The payload carries only account alias, ad set name and FTD counts: no CM ids,
no people, no money. Never prints the password or the key. Exit code 1 on any failure.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

TZ = ZoneInfo("Asia/Jerusalem")
DEFAULT_PORT = 3306
DEFAULT_DATABASE = "BI_Export"
DEFAULT_TABLE = "UF.Export"
UNKNOWN = "Unknown"
MAX_NAME = 200
MAX_FTDS = 1000          # пределы хаба (deploy/acl-hub/src/bi.js, тест паритета): на строку, строк и дней в пуше
MAX_ROWS = 3000
MAX_DAYS = 40
MAX_BODY = 512 * 1024    # байт на пуш
ROWS_PER_INSERT = 25     # строк в одном INSERT хаба
MAX_STMTS = 45           # операторов D1 на пуш (тариф Free: 50 запросов на вызов)
TIMEOUT_S = 60

Post = Callable[[str, bytes, Dict[str, str]], Tuple[int, str]]


class PushError(RuntimeError):
    """Сбой с безопасным текстом (без адресов, логинов, паролей и ключей)."""


# Копия маленькой части bi_stats без pandas (план ACL-3160, п. 13): настройки и READ ONLY соединение.
def _settings() -> Dict[str, Any]:
    env = os.environ.get
    return {
        "host": (env("BI_MYSQL_HOST") or "").strip(),
        "port": int((env("BI_MYSQL_PORT") or DEFAULT_PORT)),
        "user": (env("BI_MYSQL_USER") or "").strip(),
        "password": (env("BI_MYSQL_PASSWORD") or "").strip(),
        "database": (env("BI_MYSQL_DATABASE") or DEFAULT_DATABASE).strip(),
        "table": (env("BI_MYSQL_TABLE") or DEFAULT_TABLE).strip(),
    }


def _table_ref(cfg: Dict[str, Any]) -> str:
    # Точка — часть имени таблицы ("UF.Export"), не разделитель схемы.
    quote = lambda name: "`" + name.replace("`", "``") + "`"  # noqa: E731
    return f"{quote(cfg['database'])}.{quote(cfg['table'])}"


def _connect(cfg: Dict[str, Any]):
    import pymysql

    conn = pymysql.connect(
        host=cfg["host"], port=cfg["port"], user=cfg["user"],
        password=cfg["password"], database=cfg["database"],
        connect_timeout=15, read_timeout=120, charset="utf8mb4",
    )
    try:
        with conn.cursor() as cur:
            cur.execute("SET SESSION TRANSACTION READ ONLY")
    except BaseException:
        conn.close()     # не оставляем соединение, если сессию не удалось сделать READ ONLY
        raise
    return conn


def window(today: dt.date) -> Tuple[dt.date, dt.date]:
    """(первый, последний) день окна для «сегодня» по Израилю."""
    yesterday = today - dt.timedelta(days=1)
    return min(yesterday.replace(day=1), yesterday - dt.timedelta(days=7)), yesterday


def _day(value: Any) -> str:
    if isinstance(value, dt.datetime):
        return value.date().isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    text = str(value or "").strip()[:10]
    dt.date.fromisoformat(text)          # ValueError на мусоре
    return text


def _loaded_at(value: Any) -> Optional[str]:
    """MAX(DATE_INSERTED) из BI (время Израиля, без зоны) → ISO со смещением."""
    if value is None:
        return None
    if not isinstance(value, dt.datetime):
        value = dt.datetime.fromisoformat(str(value).strip())
    if value.tzinfo is None:
        value = value.replace(tzinfo=TZ)
    return value.isoformat(timespec="seconds")


def _name(value: Any) -> str:
    """Имя для хаба: пустое → Unknown; не длиннее MAX_NAME единиц UTF-16 (так считает длину хаб на JS)."""
    text = str(value if value is not None else "").strip() or UNKNOWN
    while len(text.encode("utf-16-le")) // 2 > MAX_NAME:
        text = text[:-1]
    return text


def read_bi(cfg: Dict[str, Any], first: dt.date, last: dt.date, connect=None) -> Dict[str, Any]:
    """Два SELECT в сессии READ ONLY: итоги по дням и сгруппированные строки с FTDS > 0."""
    conn = (connect or _connect)(cfg)
    table = _table_ref(cfg)
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT `DATE`, COUNT(*), COALESCE(SUM(`FTDS`), 0), MAX(`DATE_INSERTED`) FROM {table} "
                "WHERE `DATE` >= %s AND `DATE` <= %s GROUP BY `DATE`",
                (first.isoformat(), last.isoformat()))
            totals = list(cur.fetchall())
            cur.execute(
                f"SELECT `DATE`, `ACCOUNT_ALIAS`, `ADSET_NAME`, SUM(`FTDS`) FROM {table} "
                "WHERE `DATE` >= %s AND `DATE` <= %s AND `FTDS` > 0 "
                "GROUP BY `DATE`, `ACCOUNT_ALIAS`, `ADSET_NAME`",
                (first.isoformat(), last.isoformat()))
            rows = list(cur.fetchall())
    finally:
        conn.close()
    return build_payload(totals, rows)


def build_payload(totals: List[tuple], rows: List[tuple]) -> Dict[str, Any]:
    days: Dict[str, Dict[str, Any]] = {}
    loaded: List[str] = []
    for day, rows_total, ftd_total, inserted in totals:
        key = _day(day)
        days[key] = {"day": key, "rows_total": int(rows_total or 0), "ftd_total": int(ftd_total or 0), "rows": []}
        stamp = _loaded_at(inserted)
        if stamp:
            loaded.append(stamp)
    merged: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for day, alias, adset, ftds in rows:
        key = _day(day)
        if key not in days:
            raise PushError(f"BI row for {key} without a day total")
        a, s = _name(alias), _name(adset)
        k = (key, a.lower(), s.lower())
        item = merged.setdefault(k, {"day": key, "alias": a, "adset": s, "ftds": 0})
        item["ftds"] += int(ftds or 0)
    for item in merged.values():
        if item["ftds"] <= 0:
            continue
        if item["ftds"] > MAX_FTDS:
            raise PushError(f"{item['ftds']} FTD on one ad set on {item['day']}: over the hub limit {MAX_FTDS}")
        days[item["day"]]["rows"].append({"alias": item["alias"], "adset": item["adset"], "ftds": item["ftds"]})
    if len(days) > MAX_DAYS:
        raise PushError(f"{len(days)} days: over the hub limit {MAX_DAYS}")
    # Время загрузки — по последнему дню окна, который есть в BI (по нему хаб решает «загружен ли вчера»).
    return {"loaded_at": max(loaded) if loaded else None, "days": [days[k] for k in sorted(days)]}


def day_statements(day: Dict[str, Any]) -> int:
    """Операторы D1 на один день в хабе: DELETE + INSERT по ROWS_PER_INSERT строк + bi_loads."""
    return 2 + -(-len(day["rows"]) // ROWS_PER_INSERT)


def _body(days: List[Dict[str, Any]], loaded_at: Optional[str]) -> bytes:
    return json.dumps({"loaded_at": loaded_at, "days": days}, ensure_ascii=False).encode("utf-8")


def split(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Окно → пуши под пределы хаба. День целиком в одном пуше; новые дни — в первом пуше."""
    parts: List[List[Dict[str, Any]]] = []
    cur: List[Dict[str, Any]] = []
    stmts = 0
    for day in reversed(payload["days"]):
        n = day_statements(day)
        if n > MAX_STMTS or len(day["rows"]) > MAX_ROWS or len(_body([day], payload["loaded_at"])) > MAX_BODY:
            raise PushError(f"{day['day']}: {len(day['rows'])} FTD rows, over the hub limit for one push")
        if cur and (stmts + n > MAX_STMTS or len(cur) >= MAX_DAYS or sum(len(d["rows"]) for d in cur) + len(day["rows"]) > MAX_ROWS
                    or len(_body([*cur, day], payload["loaded_at"])) > MAX_BODY):
            parts.append(cur)
            cur, stmts = [], 0
        cur.append(day)
        stmts += n
    if cur:
        parts.append(cur)
    return [{"loaded_at": payload["loaded_at"], "days": sorted(p, key=lambda d: d["day"])} for p in parts]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Ключ в Authorization не уходит по редиректу на чужой адрес: редирект = ошибка."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401, ANN001
        return None


def _hub_error(raw: bytes) -> str:
    """Причина отказа из ответа хаба ({"error": "..."}): текст хаба, без данных BI и секретов."""
    try:
        text = str(json.loads(raw.decode("utf-8")).get("error") or "")
    except Exception:  # noqa: BLE001
        return ""
    return text[:200]


def _post(url: str, body: bytes, headers: Dict[str, str]) -> Tuple[int, str]:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=TIMEOUT_S) as res:
            return int(res.status), ""
    except urllib.error.HTTPError as err:
        try:
            raw = err.read()
        except Exception:  # noqa: BLE001
            raw = b""
        return int(err.code), _hub_error(raw)
    except (urllib.error.URLError, OSError) as err:
        raise PushError(f"hub not reachable ({type(err).__name__})") from None


def push(payload: Dict[str, Any], hub_url: str, key: str, post: Optional[Post] = None) -> Tuple[int, str]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    url = hub_url.rstrip("/") + "/v1/bi-ftd"
    return (post or _post)(url, body, {"Content-Type": "application/json", "Authorization": f"Bearer {key}"})


def summary(payload: Dict[str, Any]) -> str:
    days = payload["days"]
    if not days:
        return "BI has no rows in the window."
    rows = sum(len(d["rows"]) for d in days)
    ftd = sum(d["ftd_total"] for d in days)
    return f"{len(days)} day(s) {days[0]['day']}..{days[-1]['day']}, {rows} FTD row(s), {ftd} FTD, loaded_at {payload['loaded_at']}"


def _describe(exc: BaseException) -> str:
    """Класс ошибки и числовой код драйвера, без текста PyMySQL (в нём адрес и логин)."""
    if isinstance(exc, PushError):
        return str(exc)
    text = type(exc).__name__
    code = exc.args[0] if getattr(exc, "args", None) else None
    if isinstance(code, int) and not isinstance(code, bool):
        text += f" {code}"
    return text


def main(argv: Optional[List[str]] = None, *, connect=None, post: Optional[Post] = None,
         today: Optional[dt.date] = None) -> int:
    parser = argparse.ArgumentParser(description="Push per-day FTD from BI to the ACL hub.")
    parser.add_argument("--dry-run", action="store_true", help="read BI and print counts; send nothing")
    args = parser.parse_args(argv)
    try:
        cfg = _settings()
    except ValueError:
        print("bi push: BI_MYSQL_PORT is not a number", file=sys.stderr)
        return 1
    hub_url = (os.environ.get("ACL_HUB_URL") or "").strip()
    key = (os.environ.get("ACL_HUB_BI_PUSH_KEY") or "").strip()
    missing = [n for n, v in (("BI_MYSQL_HOST", cfg["host"]), ("BI_MYSQL_USER", cfg["user"]),
                              ("BI_MYSQL_PASSWORD", cfg["password"])) if not v]
    if not args.dry_run:
        missing += [n for n, v in (("ACL_HUB_URL", hub_url), ("ACL_HUB_BI_PUSH_KEY", key)) if not v]
    if missing:
        print(f"bi push: not configured: {', '.join(missing)}", file=sys.stderr)
        return 1
    first, last = window(today or dt.datetime.now(TZ).date())
    try:
        payload = read_bi(cfg, first, last, connect=connect)
    except Exception as exc:  # noqa: BLE001 — любой сбой BI: код 1 и безопасное описание
        print(f"bi push: cannot read BI: {_describe(exc)}", file=sys.stderr)
        return 1
    print(f"bi push: {summary(payload)}")
    if args.dry_run:
        print("bi push: dry run, nothing sent")
        return 0
    try:
        parts = split(payload)
    except PushError as exc:
        print(f"bi push: {exc}", file=sys.stderr)
        return 1
    for i, part in enumerate(parts, 1):
        days = f"{part['days'][0]['day']}..{part['days'][-1]['day']}"
        try:
            status, reason = push(part, hub_url, key, post=post)
        except Exception as exc:  # noqa: BLE001
            print(f"bi push: cannot send part {i}/{len(parts)} ({days}): {_describe(exc)}", file=sys.stderr)
            return 1
        if status != 200:
            # Принятые части уже записаны целиком; не принятые дни остаются прежними. Следующий запуск перешлёт всё окно.
            print(f"bi push: part {i}/{len(parts)} ({days}): hub answered HTTP {status}{f': {reason}' if reason else ''}; "
                  f"{i - 1} of {len(parts)} part(s) accepted", file=sys.stderr)
            return 1
    print(f"bi push: hub accepted {len(parts)} part(s)")
    return 0


def _load_env() -> None:
    os.environ.setdefault("ACL_DEFER_TOKEN_PROTECTION", "1")
    try:
        from config.paths import load_env

        load_env()
    except Exception as exc:  # noqa: BLE001 — без .env работают переменные окружения
        print(f"bi push: machine env not loaded ({type(exc).__name__})", file=sys.stderr)


if __name__ == "__main__":
    try:
        from scripts._console import use_utf8

        use_utf8()
    except Exception:  # noqa: BLE001
        pass
    _load_env()
    sys.exit(main())

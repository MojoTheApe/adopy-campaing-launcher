"""Статистика из BI (MySQL, таблица `BI_Export`.`UF.Export`).

ACL-103 / ACL-3094. BI отдаёт строки статистики с кодом менеджера (`CM_ID`)
вместо имени и под своими именами колонок. Здесь строки приводятся к общей
схеме статистики, чтобы дальше работал тот же конвейер
(``compute_metrics`` → ``enrich_structure``).

Настройки — в машинном `.env` (через ``config.paths.load_env``):

- ``BI_MYSQL_HOST``, ``BI_MYSQL_USER``, ``BI_MYSQL_PASSWORD`` — без любого из
  них BI выключен, дешборд показывает сохранённые дни локального архива или
  экран входа (адрес и логин в репо не храним);
- ``BI_MYSQL_PORT`` / ``BI_MYSQL_DATABASE`` / ``BI_MYSQL_TABLE`` — по
  умолчанию 3306 / BI_Export / UF.Export;
- ``BI_STATS_ALL_CMS=1`` — оставить менеджеров вне карты менеджеров BI.

Карта ``CM_ID`` → имя менеджера лежит только в папке машины
(``bi_cm_map.json``, см. ``src/analysis_agent/cm_map.py``, ACL-3162): имён
сотрудников нет ни в репо, ни в установщике.

Доступ только на чтение: сессия открывается ``READ ONLY``, запросы — SELECT.
"""
from __future__ import annotations

import os
import threading
import time
from datetime import date
from typing import Any, Dict, Optional, Tuple

import pandas as pd

from config import paths

# ACL-3162: one loader for BI and Keitaro (pandas-free); callers use the module attribute.
from src.analysis_agent.cm_map import load_cm_map  # noqa: F401

DEFAULT_PORT = 3306
DEFAULT_DATABASE = "BI_Export"
DEFAULT_TABLE = "UF.Export"


# BI-колонка → колонка книги.
COLUMN_MAP = {
    "DATE": "Date",
    "ACCOUNT_ALIAS": "Account Alias",
    "ADSET_NAME": "Adset Name",
    "AD_TITLE": "Ad Title",
    "AD_ASSET": "Ad Asset",
    "COUNTRY": "Country",
    "VARIANT": "Variant",
    "LEADS": "# Leads",
    "FTDS": "# FTDs",
    "SPEND": "$ Spend",
    "NET": "$ Net",
}

UNKNOWN = "Unknown"

# Ревизия данных BI = момент последней загрузки. Спрашивать её у сервера на
# каждый запрос страницы нельзя (peek идёт из цикла событий), поэтому она
# обновляется только из рабочего потока и только по событиям (ACL-2668 #21):
# первая сборка после старта, Refresh, смена периода/сравнения на странице.
# Периодического опроса нет. REVISION_TTL — лишь защита от повторов для
# вызовов без force.
REVISION_TTL = 300.0
_REV_LOCK = threading.Lock()
_REV: Dict[str, Any] = {"value": None, "checked": 0.0}


def bi_enabled() -> bool:
    """BI включён: заданы адрес, логин и пароль (ACL-3094: FB_STATS_SOURCE не читается)."""
    return all(
        (os.environ.get(name) or "").strip()
        for name in ("BI_MYSQL_HOST", "BI_MYSQL_USER", "BI_MYSQL_PASSWORD")
    )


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
    with conn.cursor() as cur:
        cur.execute("SET SESSION TRANSACTION READ ONLY")
    return conn


def fetch_raw(cfg: Optional[Dict[str, Any]] = None) -> pd.DataFrame:
    cfg = cfg or _settings()
    conn = _connect(cfg)
    try:
        with conn.cursor() as cur:
            from src.analysis_agent.bi_compare import BI_METADATA_COLUMNS

            # Только явно относящиеся к единицам статистики колонки; валюта
            # аккаунта/одного SPEND не доказывает общую валюту SPEND и NET.
            try:
                cur.execute("SELECT COLUMN_NAME FROM information_schema.COLUMNS "
                            "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s",
                            (cfg["database"], cfg["table"]))
                available = {str(row[0]).upper(): str(row[0]) for row in cur.fetchall()}
            except Exception:  # noqa: BLE001 — отказ метаданных не отменяет сами числа
                available = {}
            optional = [available[name] for name in BI_METADATA_COLUMNS if name in available]
            cols = ["CM_ID", *COLUMN_MAP, *optional]
            cur.execute(f"SELECT {', '.join('`' + c + '`' for c in cols)} FROM {_table_ref(cfg)}")
            rows = cur.fetchall()
    finally:
        conn.close()
    frame = pd.DataFrame(list(rows), columns=cols)
    return frame.rename(columns={name: name.upper() for name in optional})


class FeedUnavailable(RuntimeError):
    """The separate read-only feed could not load scoped BI totals."""


def read_feed(codes: list[str], first: date, last: date) -> dict[str, list[dict]]:
    """Return totals by allowed CM, alias, country and currency over one period."""
    from src.analysis_agent import bi_compare

    if not codes:
        return {}
    if not bi_enabled():
        raise FeedUnavailable("BI is not configured")
    cfg = _settings()
    unit = bi_compare.configured_metadata("bi")["currency_code"] or bi_compare.DEFAULT_SOURCE_CURRENCY
    placeholders = ", ".join("%s" for _ in codes)
    try:
        conn = _connect(cfg)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = %s "
                            "AND TABLE_NAME = %s AND COLUMN_NAME = 'STATS_CURRENCY'",
                            (cfg["database"], cfg["table"]))
                currency_sql = "%s"
                if cur.fetchone():
                    value = "UPPER(TRIM(`STATS_CURRENCY`))"
                    currency_sql = f"CASE WHEN {value} REGEXP '^[A-Z]{{3}}$' THEN {value} ELSE %s END"
                cur.execute(
                    "SELECT `CM_ID`, TRIM(`ACCOUNT_ALIAS`) AS account, UPPER(TRIM(`COUNTRY`)) AS country, "
                    f"{currency_sql} AS currency, SUM(`SPEND`), SUM(`LEADS`), SUM(`FTDS`) "
                    f"FROM {_table_ref(cfg)} WHERE `CM_ID` IN ({placeholders}) "
                    "AND `DATE` >= %s AND `DATE` < DATE_ADD(%s, INTERVAL 1 DAY) AND TRIM(`ACCOUNT_ALIAS`) <> '' "
                    "GROUP BY `CM_ID`, account, country, currency ORDER BY account, country, currency",
                    (unit, *codes, first, last),
                )
                rows = cur.fetchall()
        finally:
            conn.close()
    except Exception as exc:
        raise FeedUnavailable("Scoped BI totals could not be read") from exc

    result: dict[str, list[dict]] = {code: [] for code in codes}
    for code, account, country, currency, spend, leads, ftd in rows:
        matching = result.get(str(code).strip())
        if matching is not None:
            matching.append({"account": str(account), "country": str(country or ""), "currency": str(currency),
                             "spend": float(spend or 0), "leads": int(leads or 0), "ftd": int(ftd or 0)})
    return result


def normalize(raw: pd.DataFrame) -> pd.DataFrame:
    """Сырые строки BI → колонки и типы книги; ``CM_ID`` остаётся как есть."""
    df = raw.rename(columns=COLUMN_MAP).copy()
    df["CM_ID"] = df["CM_ID"].fillna(UNKNOWN).astype(str).str.strip()
    for col in ("# Leads", "# FTDs"):
        df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0).astype("int64")
    for col in ("$ Spend", "$ Net"):
        df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0.0).astype("float64")
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    for col in ("Country", "Account Alias", "Adset Name", "Ad Title", "Ad Asset", "Variant"):
        df[col] = df[col].fillna("").astype(str).str.strip()
    from src.analysis_agent import bi_compare

    return bi_compare.annotate_source(df, "bi")


def assign_cm(df: pd.DataFrame, cm_map: Dict[str, str], *, keep_unmapped: bool = False) -> pd.DataFrame:
    """``CM_ID`` → имя менеджера (колонка ``CM``), ``CM_ID`` убирается.

    Строке с ``CM_ID = Unknown`` достаётся менеджер, к которому этот аккаунт
    относится в остальных строках BI (чужой код на общем аккаунте — не наш,
    его не присваиваем). Остальные строки — чужие команды и Taboola: книга их
    не содержала, поэтому по умолчанию они отбрасываются; с ``keep_unmapped``
    остаются под именем ``CM <код>``.
    """
    df = df.copy()
    codes = df.pop("CM_ID").fillna(UNKNOWN).astype(str).str.strip()
    names = codes.map(cm_map)

    if paths.is_web_child():
        # The archive spans teams and dates. An alias cannot establish ownership,
        # and a global exclusion count cannot describe a Web report selection.
        mapped = names.notna() & codes.ne("") & codes.str.casefold().ne(UNKNOWN.casefold())
        result = df.loc[mapped].copy()
        result["CM"] = names.loc[mapped]
        result.attrs.pop("unmapped_cm_rows", None)
        return result

    known = pd.DataFrame({"alias": df["Account Alias"], "cm": names}).dropna()
    if not known.empty:
        by_alias = known.groupby("alias")["cm"].agg(lambda s: s.value_counts().index[0])
        inherit = codes.eq(UNKNOWN) & names.isna()
        names = names.where(~inherit, df["Account Alias"].map(by_alias))
    unresolved = int(names.isna().sum())
    if not keep_unmapped:
        df, codes, names = df[names.notna()].copy(), codes[names.notna()], names[names.notna()]
    df["CM"] = names.fillna("CM " + codes)
    df.attrs["unmapped_cm_rows"] = unresolved if not keep_unmapped else 0
    return df


def to_workbook_frame(
    raw: pd.DataFrame, cm_map: Dict[str, str], *, keep_unmapped: bool = False
) -> pd.DataFrame:
    """Строки BI → схема книги Stats (см. normalize + assign_cm)."""
    return assign_cm(normalize(raw), cm_map, keep_unmapped=keep_unmapped)


def keep_all_cms() -> bool:
    return (os.environ.get("BI_STATS_ALL_CMS") or "").strip().lower() in ("1", "true", "yes")


def read_bi_stats() -> pd.DataFrame:
    return to_workbook_frame(fetch_raw(), load_cm_map(), keep_unmapped=keep_all_cms())


def fetch_revision(cfg: Optional[Dict[str, Any]] = None) -> str:
    """Отпечаток данных: последняя загрузка + число строк (дёшево, один SELECT)."""
    cfg = cfg or _settings()
    conn = _connect(cfg)
    try:
        with conn.cursor() as cur:
            cur.execute(f"SELECT MAX(`DATE_INSERTED`), COUNT(*) FROM {_table_ref(cfg)}")
            last, count = cur.fetchone()
    finally:
        conn.close()
    return f"{last}|{count}"


def describe_error(exc: BaseException) -> str:
    """Безопасное описание сбоя BI для лога, страницы и error.html.

    Только класс исключения и числовой код драйвера (``OperationalError 2003``).
    Текст ошибки PyMySQL не берётся совсем: он содержит адрес сервера и логин
    (ACL-103). На случай, если описание когда-нибудь дополнят, итог всё равно
    проходит общий скраббер — он прячет настроенные BI_MYSQL_*.
    """
    from src.fb_ads_rpa.run_telemetry import scrub

    text = type(exc).__name__
    code = exc.args[0] if getattr(exc, "args", None) else None
    if isinstance(code, int) and not isinstance(code, bool):
        text += f" {code}"
    return scrub(text)


def redact(text: str) -> str:
    """Текст чужой ошибки (например, архива) через общий скраббер."""
    from src.fb_ads_rpa.run_telemetry import scrub

    return scrub(text)


class BIUnavailable(FileNotFoundError):
    """BI не ответил, а сохранённых дней в архиве нет. FileNotFoundError — чтобы
    страницы показали обычную ошибку «нет данных», а не 500."""


def known_revision() -> Optional[str]:
    """Последняя известная ревизия, без сети."""
    return _REV["value"]


def refresh_revision(*, force: bool = False) -> Optional[str]:
    """Обновить ревизию, если устарела (или force). Ошибка сети — старое значение."""
    with _REV_LOCK:
        if not force and _REV["value"] is not None and time.monotonic() - _REV["checked"] < REVISION_TTL:
            return _REV["value"]
        try:
            _REV["value"] = fetch_revision()
        except Exception:  # noqa: BLE001 — BI недоступен: решит загрузчик (архив)
            if _REV["value"] is None:
                _REV["value"] = "unavailable"
        _REV["checked"] = time.monotonic()
        return _REV["value"]


def source_key() -> Optional[Tuple[Any, ...]]:
    """Ключ кэша отчёта при BI: последняя известная ревизия BI (без сети)."""
    rev = known_revision()
    if rev is None:
        return None
    return ("bi", rev)

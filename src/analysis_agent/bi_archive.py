"""Локальный архив статистики: копит дни из BI, отчёт читается из него.

ACL-103 / ACL-3094. BI отдаёт скользящее окно в ~8 дней и каждый день
перезаливает его. Архив хранит все дни, которые когда-либо видел, в SQLite в
папке машины (``config.paths.get_local_config_dir()``); это единственный
источник отчёта:

- новое окно BI целиком заменяет свои дни (BI пересчитывает прошлые дни,
  FTD дозревают);
- строки с источником ``workbook`` импортировала старая версия ACL из ручной
  книги статистики. Они остаются историей и читаются как есть; новых таких
  строк больше нет (ACL-3094). Meta ``workbook_version`` тоже остаётся лежать
  и не читается.

Строки BI хранятся с ``CM_ID`` (имя подставляется при чтении, так что правка
карты менеджеров в папке машины — ``bi_cm_map.json``, ACL-3162 — действует
и на прошлые дни, а без карты строки не теряются); сохранённая история — с
именем CM.

На новый компьютер историю переносят разовой копией файла архива
(docs/runtime/DELIVERY.md, ACL-3094).
"""
from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Dict, Optional

import pandas as pd

TABLE = "stats_rows"
FILE_NAME = "bi_stats_archive.sqlite3"

# Колонки строки в схеме книги + код менеджера BI + источник.
TEXT_COLS = ["Country", "Account Alias", "Adset Name", "Ad Title", "Ad Asset", "Variant", "CM"]
NUM_COLS = ["# Leads", "# FTDs", "$ Spend", "$ Net"]
META_COLS = ["_stats_currency_code", "_stats_timezone", "_stats_day_boundary"]

_LOCK = threading.RLock()


def archive_path() -> str:
    override = (os.environ.get("BI_ARCHIVE_PATH") or "").strip()
    if override:
        return override
    from config.paths import get_local_config_dir

    return str(Path(get_local_config_dir()) / FILE_NAME)


def _connect(path: Optional[str] = None) -> sqlite3.Connection:
    path = path or archive_path()
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    cols = ", ".join(f'"{c}" TEXT' for c in TEXT_COLS) + ", " + ", ".join(f'"{c}" REAL' for c in NUM_COLS)
    conn.execute(
        f'CREATE TABLE IF NOT EXISTS {TABLE} ("Date" TEXT NOT NULL, {cols}, "CM_ID" TEXT, source TEXT NOT NULL)'
    )
    conn.execute(f'CREATE INDEX IF NOT EXISTS {TABLE}_date ON {TABLE} ("Date", source)')
    conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    # Добавочная миграция сохраняет все прежние строки/источники/версии книги.
    with _LOCK:
        existing = {r[1] for r in conn.execute(f"PRAGMA table_info({TABLE})")}
        for col in META_COLS:
            if col not in existing:
                try:
                    conn.execute(f'ALTER TABLE {TABLE} ADD COLUMN "{col}" TEXT')
                except sqlite3.OperationalError:
                    # Другой процесс мог закончить ту же добавочную миграцию.
                    if col not in {r[1] for r in conn.execute(f"PRAGMA table_info({TABLE})")}:
                        conn.close()
                        raise
    return conn


def _day(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series, errors="coerce").dt.strftime("%Y-%m-%d")


def _rows(df: pd.DataFrame, source: str) -> pd.DataFrame:
    from src.analysis_agent import bi_compare

    df = bi_compare.annotate_source(df, source)
    out = pd.DataFrame({"Date": _day(df["Date"])})
    for c in TEXT_COLS:
        out[c] = df[c].fillna("").astype(str) if c in df.columns else None
    for c in NUM_COLS:
        out[c] = pd.to_numeric(df[c], errors="coerce").fillna(0.0) if c in df.columns else 0.0
    out["CM_ID"] = df["CM_ID"].astype(str) if "CM_ID" in df.columns else None
    out["source"] = source
    for col in META_COLS:
        out[col] = df[col].map(bi_compare.text)
    return out[out["Date"].notna()]


def _insert(conn: sqlite3.Connection, rows: pd.DataFrame) -> None:
    cols = list(rows.columns)
    sql = f"INSERT INTO {TABLE} ({', '.join(chr(34) + c + chr(34) for c in cols)}) VALUES ({', '.join('?' * len(cols))})"
    conn.executemany(sql, rows.itertuples(index=False, name=None))


def ingest_bi_window(window: pd.DataFrame, path: Optional[str] = None) -> int:
    """Окно BI (в схеме книги + CM_ID) заменяет в архиве все свои дни."""
    rows = _rows(window, "bi")
    days = sorted(set(rows["Date"]))
    if not days:
        return 0
    with _LOCK, closing(_connect(path)) as conn, conn:
        conn.executemany(f'DELETE FROM {TABLE} WHERE "Date" = ?', [(d,) for d in days])
        _insert(conn, rows)
    return len(days)


def archive_version(path: Optional[str] = None) -> Optional[str]:
    """``"<mtime_ns>|<size>"`` файла архива или None, если файла нет.

    Ключ кэша отчёта без BI (ACL-3094): меняется, только когда архив записан.
    Чтение архива файл не меняет (журнал SQLite по умолчанию — rollback,
    без -wal рядом), поэтому ключ стабилен между запросами.
    """
    try:
        st = os.stat(path or archive_path())
    except OSError:
        return None
    return f"{st.st_mtime_ns}|{st.st_size}"


def read_archive(path: Optional[str] = None) -> pd.DataFrame:
    if not os.path.isfile(path or archive_path()):
        return pd.DataFrame(columns=["Date", *TEXT_COLS, *NUM_COLS, "CM_ID", "source"])
    with closing(_connect(path)) as conn:
        df = pd.read_sql_query(f"SELECT * FROM {TABLE}", conn)
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    for c in ("# Leads", "# FTDs"):
        df[c] = df[c].fillna(0).astype("int64")
    return df


def archive_days(path: Optional[str] = None) -> Dict[str, int]:
    """{источник: число дней} — для отчёта и проверки."""
    if not os.path.isfile(path or archive_path()):
        return {}
    with closing(_connect(path)) as conn:
        return dict(conn.execute(f'SELECT source, COUNT(DISTINCT "Date") FROM {TABLE} GROUP BY source').fetchall())

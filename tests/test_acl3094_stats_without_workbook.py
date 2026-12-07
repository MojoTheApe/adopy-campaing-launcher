"""ACL-3094: statistics come only from BI and the local archive, never from a workbook.

Fictional rows only; BI is stubbed; the archive lives in a temporary BI_ARCHIVE_PATH.
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from copy import deepcopy
from datetime import date
from decimal import Decimal

import pandas as pd
import pytest

from src.analysis_agent import bi_archive, bi_stats, morning_service
from src.web import cache

RAW_COLS = ["CM_ID", *bi_stats.COLUMN_MAP]
CM_MAP = {"1106": "Test Manager"}


def _raw_day(day: date, spend: str = "5") -> list:
    return ["1106", day, "FacebookTest101", "MX_AMZ_All_Image_1_HV_40_22.10", "Image 1",
            "Amazon", "Mexico", "21701_es", 1, 0, Decimal(spend), Decimal("0")]


def _raw(days) -> pd.DataFrame:
    return pd.DataFrame([_raw_day(d) for d in days], columns=RAW_COLS)


def _seed_bi(days) -> None:
    bi_archive.ingest_bi_window(bi_stats.normalize(_raw(days)))


def _seed_saved_workbook_rows(days) -> None:
    """Rows an older ACL imported from the workbook (source='workbook') stay history."""
    book = pd.DataFrame({
        "Date": pd.to_datetime(list(days)),
        "Country": "Mexico", "Account Alias": "FacebookTest101",
        "Adset Name": "MX_AMZ_All_Image_1_HV_40_22.10", "Ad Title": "Image 1",
        "Ad Asset": "Amazon", "Variant": "", "CM": "Test Manager",
        "# Leads": 1, "# FTDs": 0, "$ Spend": 3.0, "$ Net": 0.0,
    })
    with closing(bi_archive._connect()) as conn, conn:
        bi_archive._insert(conn, bi_archive._rows(book, "workbook"))


def archive_rows_without_bi(monkeypatch, tmp_path, rows: pd.DataFrame) -> None:
    """Test helper for other files: these statistics rows are the machine's saved history.

    BI is switched off and the archive lives in tmp_path, so the real loader reads them.
    """
    monkeypatch.setenv("BI_ARCHIVE_PATH", str(tmp_path / "archive.sqlite3"))
    for name in ("BI_MYSQL_HOST", "BI_MYSQL_USER", "BI_MYSQL_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    rows = rows.copy()
    if "Date" not in rows.columns:
        rows["Date"] = pd.Timestamp("2026-10-18")
    with closing(bi_archive._connect()) as conn, conn:
        bi_archive._insert(conn, bi_archive._rows(rows, "workbook"))


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("BI_ARCHIVE_PATH", str(tmp_path / "archive.sqlite3"))
    for name in ("BI_MYSQL_HOST", "BI_MYSQL_USER", "BI_MYSQL_PASSWORD", "FB_STATS_SOURCE",
                 "FB_STATS_EXCEL", "BI_STATS_ALL_CMS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setitem(bi_stats._REV, "value", None)
    monkeypatch.setitem(bi_stats._REV, "checked", 0.0)
    monkeypatch.setattr(bi_stats, "load_cm_map", lambda path=None: CM_MAP)


def _enable_bi(monkeypatch):
    monkeypatch.setenv("BI_MYSQL_HOST", "bi.invalid")
    monkeypatch.setenv("BI_MYSQL_USER", "reader")
    monkeypatch.setenv("BI_MYSQL_PASSWORD", "x")


def _no_bi_network(monkeypatch):
    monkeypatch.setattr(bi_stats, "fetch_raw", lambda cfg=None: pytest.fail("BI must not be asked"))
    monkeypatch.setattr(bi_stats, "fetch_revision", lambda cfg=None: pytest.fail("BI must not be asked"))


def _forbid_workbook_reads(monkeypatch):
    import openpyxl

    monkeypatch.setattr(pd, "read_excel", lambda *a, **k: pytest.fail("workbook read"))
    monkeypatch.setattr(openpyxl, "load_workbook", lambda *a, **k: pytest.fail("workbook read"))


def _existing_workbook(monkeypatch, tmp_path):
    book = tmp_path / "cursor example.xlsx"
    book.write_bytes(b"")
    monkeypatch.setenv("FB_STATS_EXCEL", str(book))
    return book


def test_not_connected_skips_gsheet(monkeypatch):
    _no_bi_network(monkeypatch)
    monkeypatch.setattr(morning_service, "fetch_account_rows",
                        lambda **kw: pytest.fail("GSheet must not be asked when nothing can be shown"))
    with pytest.raises(morning_service.StatsNotConnected):
        morning_service.load_morning_report()


def test_no_bi_empty_archive_file_raises_not_connected(monkeypatch):
    _no_bi_network(monkeypatch)
    bi_archive._connect().close()  # file and table exist, no rows
    with pytest.raises(morning_service.StatsNotConnected):
        morning_service._read_stats_rows()


def test_no_bi_broken_archive_raises_not_connected(monkeypatch):
    _no_bi_network(monkeypatch)

    def broken(path=None):
        raise sqlite3.DatabaseError("file is not a database")

    monkeypatch.setattr(bi_archive, "read_archive", broken)
    with pytest.raises(morning_service.StatsNotConnected, match="could not be read"):
        morning_service._read_stats_rows()


def test_no_bi_broken_archive_is_logged(monkeypatch, caplog):
    # The sign-in screen shows no reason; the log keeps it (silent-failure review).
    _no_bi_network(monkeypatch)

    def broken(path=None):
        raise sqlite3.DatabaseError("file is not a database")

    monkeypatch.setattr(bi_archive, "read_archive", broken)
    with caplog.at_level("WARNING", logger="src.analysis_agent.morning_service"):
        with pytest.raises(morning_service.StatsNotConnected):
            morning_service._read_stats_rows()
    assert "could not be read" in caplog.text and "DatabaseError" in caplog.text


def test_workbook_env_is_ignored_with_bi(monkeypatch, tmp_path):
    _existing_workbook(monkeypatch, tmp_path)
    _forbid_workbook_reads(monkeypatch)
    _enable_bi(monkeypatch)
    monkeypatch.setattr(bi_stats, "fetch_raw", lambda cfg=None: _raw([date(2026, 10, 18), date(2026, 10, 19)]))

    rows, source, note = morning_service._read_stats_rows()

    assert source == "bi" and note is None
    assert set(rows["_stats_source"]) == {"bi"}
    assert bi_archive.archive_days() == {"bi": 2}


def test_source_excel_env_no_longer_forces_workbook(monkeypatch):
    _enable_bi(monkeypatch)
    monkeypatch.setenv("FB_STATS_SOURCE", "excel")
    assert bi_stats.bi_enabled() is True


def test_bi_down_shows_archive(monkeypatch):
    _enable_bi(monkeypatch)
    _seed_bi([date(2026, 10, 16), date(2026, 10, 17), date(2026, 10, 18)])

    def timeout(cfg=None):
        raise TimeoutError()

    monkeypatch.setattr(bi_stats, "fetch_raw", timeout)
    rows, source, note = morning_service._read_stats_rows()

    assert source == "archive"
    assert "BI unavailable" in note and "saved days" in note
    assert "workbook" not in note.lower()
    assert rows["Date"].nunique() == 3


def test_no_bi_shows_archive_with_note(monkeypatch):
    _no_bi_network(monkeypatch)
    _seed_bi([date(2026, 10, 16), date(2026, 10, 17), date(2026, 10, 18)])
    _seed_saved_workbook_rows([date(2026, 9, 1), date(2026, 9, 2)])

    rows, source, note = morning_service._read_stats_rows()

    assert source == "archive"
    assert note == "BI is not connected on this computer — showing saved days."
    assert rows["Date"].nunique() == 5
    assert set(rows["_stats_source"]) == {"bi", "workbook"}
    assert set(rows["CM"]) == {"Test Manager"}


def test_no_bi_empty_archive_raises_not_connected(monkeypatch):
    _no_bi_network(monkeypatch)
    with pytest.raises(morning_service.StatsNotConnected) as raised:
        morning_service._read_stats_rows()
    assert isinstance(raised.value, FileNotFoundError)
    assert "BI is not connected" in str(raised.value)


def test_bi_down_archive_broken_raises_bi_unavailable(monkeypatch):
    _enable_bi(monkeypatch)

    def broken(path=None):
        raise sqlite3.DatabaseError("file is not a database")

    def down(cfg=None):
        raise OSError("down")

    monkeypatch.setattr(bi_archive, "read_archive", broken)
    monkeypatch.setattr(bi_stats, "fetch_raw", down)
    with pytest.raises(bi_stats.BIUnavailable) as raised:
        morning_service._read_stats_rows()
    assert "workbook" not in str(raised.value).lower()


def test_bi_down_empty_archive_raises_bi_unavailable(monkeypatch):
    _enable_bi(monkeypatch)
    monkeypatch.setattr(bi_stats, "fetch_raw", lambda cfg=None: (_ for _ in ()).throw(OSError("down")))
    with pytest.raises(bi_stats.BIUnavailable) as raised:
        morning_service._read_stats_rows()
    assert not isinstance(raised.value, morning_service.StatsNotConnected)
    assert "workbook" not in str(raised.value).lower()


def test_bi_window_used_when_archive_is_broken(monkeypatch):
    _enable_bi(monkeypatch)
    monkeypatch.setattr(bi_stats, "fetch_raw", lambda cfg=None: _raw([date(2026, 10, 18)]))

    def broken(path=None):
        raise sqlite3.DatabaseError("file is not a database")

    monkeypatch.setattr(bi_archive, "read_archive", broken)
    rows, source, note = morning_service._read_stats_rows()
    assert source == "bi"
    assert "Stats archive unavailable" in note
    assert rows["$ Spend"].sum() == pytest.approx(5.0)


def test_cache_key_archive_mode_stable(monkeypatch):
    _no_bi_network(monkeypatch)
    _seed_bi([date(2026, 10, 17)])

    morning_service._read_stats_rows()
    k1 = cache._current_key()
    morning_service._read_stats_rows()
    k2 = cache._current_key()

    assert k1 is not None and k1[0] == "archive"
    assert k1 == k2

    bi_archive.ingest_bi_window(bi_stats.normalize(_raw([date(2026, 10, 18), date(2026, 10, 19)])))
    assert cache._current_key() != k1


def test_cache_key_is_none_without_bi_and_archive(monkeypatch):
    _no_bi_network(monkeypatch)
    assert cache._current_key() is None


def test_cache_key_with_bi_is_revision_only(monkeypatch):
    _enable_bi(monkeypatch)
    _seed_bi([date(2026, 10, 17)])
    assert cache._current_key() is None  # revision not known yet
    monkeypatch.setitem(bi_stats._REV, "value", "rev-1")
    assert cache._current_key() == ("bi", "rev-1")


def test_archive_version_follows_file(tmp_path):
    path = str(tmp_path / "other.sqlite3")
    assert bi_archive.archive_version(path) is None
    bi_archive._connect(path).close()
    version = bi_archive.archive_version(path)
    assert version and "|" in version


def test_startup_reads_no_workbook(monkeypatch, tmp_path):
    _existing_workbook(monkeypatch, tmp_path)
    _forbid_workbook_reads(monkeypatch)
    _enable_bi(monkeypatch)
    monkeypatch.setattr(bi_stats, "fetch_raw", lambda cfg=None: _raw([date(2026, 10, 18)]))
    monkeypatch.setattr(bi_stats, "fetch_revision", lambda cfg=None: "rev-start")
    monkeypatch.setattr(morning_service, "fetch_account_rows", lambda **kw: [])
    monkeypatch.setattr(cache, "_CACHE", deepcopy(cache._CACHE))
    cache.cache_clear()

    report, df, _warnings = cache.get_cached_report(my_cm="Test Manager")

    assert df.attrs["stats_source"] == "bi"
    assert report["stats_source"] == "bi"
    assert "source_excel" not in report
    assert cache.entry_source_key() == ("bi", "rev-start")


def test_report_without_bi_uses_archive(monkeypatch):
    _no_bi_network(monkeypatch)
    _seed_bi([date(2026, 10, 17), date(2026, 10, 18)])

    report, df, warnings = morning_service.load_morning_report(skip_gsheet=True)

    assert report["stats_source"] == "archive"
    assert df.attrs["stats_source"] == "archive"
    assert "BI is not connected on this computer — showing saved days." in warnings


def _junk_archive_file() -> None:
    with open(bi_archive.archive_path(), "wb") as f:
        f.write(b"not a sqlite database, just junk bytes" * 8)


def test_corrupt_archive_file_gives_sign_in_before_gsheet(monkeypatch):
    # A real garbage file fails inside _connect, not in a stubbed reader (test review).
    _no_bi_network(monkeypatch)
    monkeypatch.setattr(morning_service, "fetch_account_rows",
                        lambda **kw: pytest.fail("GSheet must not be asked"))
    _junk_archive_file()

    with pytest.raises(morning_service.StatsNotConnected, match="could not be read"):
        morning_service.load_morning_report()


def test_archive_write_invalidates_reused_rows(monkeypatch):
    # Without BI the enriched rows are reused until the archive file changes.
    _no_bi_network(monkeypatch)
    monkeypatch.setattr(morning_service, "fetch_account_rows", lambda **kw: [])
    monkeypatch.setattr(cache, "_CACHE", deepcopy(cache._CACHE))
    cache.cache_clear()
    reads = []
    real_read = bi_archive.read_archive
    monkeypatch.setattr(bi_archive, "read_archive", lambda path=None: reads.append(1) or real_read(path))
    _seed_saved_workbook_rows([date(2026, 10, 17)])

    cache.get_cached_report(force_rebuild=True, my_cm="Test Manager")
    cache.get_cached_report(force_rebuild=True, my_cm="Test Manager")
    assert len(reads) == 1  # same archive: rows reused

    _seed_saved_workbook_rows([date(2026, 10, 18)])
    _report, df, _warnings = cache.get_cached_report(my_cm="Test Manager")
    assert len(reads) == 2
    assert pd.Timestamp("2026-10-18") in set(pd.to_datetime(df["Date"]).dt.normalize())


# ── Review R1206W: F3, F4, T1, T2 ────────────────────────────────────────────

def _broken_reader(monkeypatch, *, times=None):
    """read_archive fails (all calls, or the first `times` calls) like a locked or damaged file."""
    real = bi_archive.read_archive
    calls = []

    def reader(path=None):
        calls.append(1)
        if times is None or len(calls) <= times:
            raise sqlite3.OperationalError("database is locked")
        return real(path)

    monkeypatch.setattr(bi_archive, "read_archive", reader)
    return calls


def test_bi_down_broken_archive_names_and_logs_the_archive_reason(monkeypatch, caplog):
    # F3: the BIUnavailable message keeps the archive's reason, and the log has it.
    _enable_bi(monkeypatch)
    monkeypatch.setattr(bi_stats, "fetch_raw", lambda cfg=None: (_ for _ in ()).throw(OSError("down")))
    _broken_reader(monkeypatch)
    with caplog.at_level("WARNING", logger="src.analysis_agent.morning_service"):
        with pytest.raises(bi_stats.BIUnavailable) as raised:
            morning_service._read_stats_rows()
    assert "OperationalError" in str(raised.value) and "database is locked" in str(raised.value)
    assert "could not be read" in caplog.text and "OperationalError" in caplog.text


def test_bi_up_broken_archive_is_logged(monkeypatch, caplog):
    _enable_bi(monkeypatch)
    monkeypatch.setattr(bi_stats, "fetch_raw", lambda cfg=None: _raw([date(2026, 10, 18)]))
    _broken_reader(monkeypatch)
    with caplog.at_level("WARNING", logger="src.analysis_agent.morning_service"):
        _rows, source, note = morning_service._read_stats_rows()
    assert source == "bi" and "Stats archive unavailable" in note
    assert "could not be read" in caplog.text


def _bi_cache(monkeypatch):
    _enable_bi(monkeypatch)
    monkeypatch.setattr(bi_stats, "fetch_revision", lambda cfg=None: "rev-1")
    monkeypatch.setattr(morning_service, "fetch_account_rows", lambda **kw: [])
    monkeypatch.setattr(cache, "_CACHE", deepcopy(cache._CACHE))
    cache.cache_clear()


def test_window_only_report_is_not_reused_after_archive_recovers(monkeypatch):
    # F4: BI up, archive locked once → the 1-day window is not kept as complete data.
    _seed_saved_workbook_rows([date(2026, 10, 10), date(2026, 10, 11)])
    _bi_cache(monkeypatch)
    monkeypatch.setattr(bi_stats, "fetch_raw", lambda cfg=None: _raw([date(2026, 10, 18)]))
    calls = _broken_reader(monkeypatch, times=1)

    _r, df, _w = cache.get_cached_report(force_rebuild=True, my_cm="Test Manager")
    assert df.attrs.get("archive_failed") is True
    assert pd.to_datetime(df["Date"]).dt.normalize().nunique() == 1

    _r, df, _w = cache.get_cached_report(force_rebuild=True, my_cm="Test Manager")
    assert len(calls) == 2  # Refresh read the archive again
    assert pd.to_datetime(df["Date"]).dt.normalize().nunique() == 3
    assert not df.attrs.get("archive_failed")


def test_archive_shown_while_bi_down_is_not_reused_once_bi_answers(monkeypatch):
    # T1: data loaded while BI was down is not reused after BI is back.
    _seed_saved_workbook_rows([date(2026, 10, 10)])
    _bi_cache(monkeypatch)
    answers = []

    def fetch(cfg=None):
        answers.append(1)
        if len(answers) == 1:
            raise OSError("down")
        return _raw([date(2026, 10, 18)])

    monkeypatch.setattr(bi_stats, "fetch_raw", fetch)
    _r, df, _w = cache.get_cached_report(force_rebuild=True, my_cm="Test Manager")
    assert df.attrs["stats_source"] == "archive"

    _r, df, _w = cache.get_cached_report(force_rebuild=True, my_cm="Test Manager")
    assert len(answers) == 2
    assert df.attrs["stats_source"] == "bi"


def test_without_bi_the_workbook_is_never_read_at_runtime(monkeypatch, tmp_path):
    # T2: an existing FB_STATS_EXCEL file is ignored by the real loader and cache.
    _existing_workbook(monkeypatch, tmp_path)
    _forbid_workbook_reads(monkeypatch)
    _no_bi_network(monkeypatch)
    monkeypatch.setattr(morning_service, "fetch_account_rows", lambda **kw: [])
    monkeypatch.setattr(cache, "_CACHE", deepcopy(cache._CACHE))
    cache.cache_clear()
    _seed_saved_workbook_rows([date(2026, 10, 17)])

    report, df, _warnings = cache.get_cached_report(force_rebuild=True, my_cm="Test Manager")
    assert df.attrs["stats_source"] == "archive" and report["stats_source"] == "archive"

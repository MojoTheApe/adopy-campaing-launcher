"""Shared orchestration for the morning report.

The web app (`src/web/app.py`, through `src/web/cache.py`) calls
`load_morning_report` so env handling, GSheet fetching, error reporting,
and the call into `build_morning_report` live in one place.

Returns the report dict, the enriched DataFrame (needed by the web app's
drilldown endpoint), and a list of human-readable warnings (e.g. GSheet
unavailable). No exceptions raised for "soft" failures like a missing
GSheet credential — the caller decides how to surface warnings.
"""
from __future__ import annotations

import concurrent.futures
import csv
import logging
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import pandas as pd

_PROJ_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJ_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJ_ROOT))

from config.paths import get_ad_account_map_path
from src.analysis_agent.analyze_fb_stats import (
    compute_metrics,
    enrich_structure,
)
from src.creative_variant import apply_backfill as apply_variant_backfill
from src.analysis_agent.gsheet_accounts import fetch_account_rows
from src.analysis_agent.morning_report import build_morning_report, canonical_gsheet_country_code
from src.analysis_agent import bi_archive, bi_compare, bi_stats
from src.analysis_agent.news_context import NewsFetcher, build_news_context

_log = logging.getLogger(__name__)


_RE_TWO_UPPER = re.compile(r"^[A-Z]{2}$")


def _alias_from_label(label: str) -> str:
    """Strip trailing short suffix (country code, etc.) to get account alias."""
    parts = label.strip().rsplit(" ", 1)
    if len(parts) == 2 and len(parts[1]) <= 4 and parts[1].isalpha():
        return parts[0].strip()
    return label.strip()


def _country_from_label(label: str) -> str:
    """Return first 2-uppercase-letter token from account name (e.g. 'MX' from 'FacebookElf161 MX')."""
    for token in label.split():
        if _RE_TWO_UPPER.match(token):
            return token
    return ""


def _linked_countries_for(label: str) -> List[str]:
    """Страны аккаунта из account_links.csv (пусто, если ссылок нет или файл не читается)."""
    try:
        from src.web import account_links

        return [str(v).strip().upper() for v in account_links.values_for(label, "country") if str(v).strip()]
    except Exception:  # noqa: BLE001
        return []


def _drop_hidden_accounts(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Убирает аккаунты, спрятанные кнопкой Remove на Accounts (hidden_accounts.json).

    Билдер собирает список из листа и карты, а не из /api/accounts-overview,
    поэтому фильтр Accounts до него не доходил. Ключ сравнения тот же, что у
    Remove. Не читается файл — показываем всё: лишняя строка лучше пропавшей.
    """
    try:
        from src.web import hidden_accounts

        hidden = hidden_accounts.load()
        if not hidden:
            return rows
        return [
            r for r in rows
            if not hidden_accounts.is_hidden(str(r.get("account_label") or r.get("alias") or ""), hidden)
        ]
    except Exception:  # noqa: BLE001
        return rows


def _fallback_accounts_from_csv(cm_name: str) -> List[Dict[str, Any]]:
    """Load all accounts from ad_account_map.csv as fallback when GSheet returns no rows.

    Returns minimal account-row dicts compatible with gsheet_accounts format,
    all marked is_ready=True so they appear in the campaign builder.

    Goes through the canonical resolver rather than building the path here.
    The map moved out of the checkout to the machine-local ACL folder on
    2026-08-25, and
    this line still pointed at the old location — so during a Sheets outage the
    buyer's accounts would have vanished from the campaign builder even though
    a perfectly good map was sitting on the machine (audit finding F-07).
    """
    csv_path = Path(get_ad_account_map_path())
    rows: List[Dict[str, Any]] = []
    if not csv_path.exists():
        return rows
    try:
        with open(csv_path, newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                label = (row.get("account_name") or "").strip()
                if not label:
                    continue
                # Explicit 'country' column (set via dashboard or CSV) wins over
                # guessing from the account name — a name suffix like "SA" is just
                # a legacy label, not necessarily where the account is actually
                # running today (that can change day to day).
                #
                # Страны, назначенные аккаунту на странице Accounts, лежат в
                # account_links.csv, а не в колонке карты — без них аккаунт
                # с пустой колонкой не попадал ни в одну страну билдера. Ссылок
                # может быть несколько: по строке на каждую страну.
                column = (row.get("country") or "").strip().upper()
                linked = _linked_countries_for(label)
                country_codes = linked or [column or _country_from_label(label)]
                for country_code in country_codes:
                    rows.append({
                        "cm": cm_name,
                        "country_code": country_code,
                        "account_label": label,
                        "alias": _alias_from_label(label),
                        "cost": "",
                        "leads": "",
                        "ftds": "",
                        "stock": "",
                        "to_do": "",
                        "to_do_extra": "",
                        "is_ready": True,
                        "account_status": None,
                    })
    except Exception as e:  # noqa: BLE001
        print(f"[morning_service] Failed to load fallback accounts from CSV: {e}", file=sys.stderr)
    return rows


class StatsNotConnected(FileNotFoundError):
    """ACL-3094: BI is not connected and the local archive has no saved days.

    The dashboard shows the "Connect statistics" sign-in screen for this type
    (not for a message text). FileNotFoundError keeps every other caller on its
    ordinary "no data" path instead of a 500.
    """

    MESSAGE = "BI is not connected on this computer and there are no saved statistics yet."

    def __init__(self, reason: Optional[str] = None) -> None:
        text = self.MESSAGE if not reason else f"{self.MESSAGE} ({reason})"
        super().__init__(text)


NOT_CONNECTED_NOTE = "BI is not connected on this computer — showing saved days."


def _resolve_my_cm(my_cm: Optional[str]) -> str:
    return (my_cm or "").strip() or os.environ.get("MY_CM_NAME", "").strip()  # ACL-3164: no fixed person


def _load_enriched_df(*, progress: Callable[[str], None] | None = None) -> pd.DataFrame:
    """Read the statistics rows + run the same enrichment pipeline.

    The web layer's drilldown filters need the enriched DataFrame
    (Country Final, Offer, Device, Interest, Age, Creative, TextSegment
    columns), not the raw rows.
    """
    if progress is not None:
        progress("reading")
    df_raw, source, note = _read_stats_rows()
    archive_failed = bool(df_raw.attrs.get("archive_failed"))
    if progress is not None:
        progress("processing")
    df = compute_metrics(df_raw)
    # ACL-1593: вариант для объявлений, построенных до имени с вариантом.
    df = apply_variant_backfill(enrich_structure(df))
    df.attrs["stats_source"] = source
    df.attrs["stats_note"] = note
    if archive_failed:
        df.attrs["archive_failed"] = True
    return df


def _archive_rows(stored: pd.DataFrame, notes: List[str]) -> pd.DataFrame:
    """Saved archive rows in the stats schema: BI rows get their manager name now.

    Rows an older ACL imported from the workbook (source ``workbook``) stay
    history and already carry the manager name (ACL-3094 D3).
    """
    stored = stored.rename(columns={"source": bi_compare.SOURCE_COLUMN})
    from_bi = stored[stored[bi_compare.SOURCE_COLUMN] == "bi"].drop(columns=["CM"])
    saved_history = stored[stored[bi_compare.SOURCE_COLUMN] == "workbook"].drop(columns=["CM_ID"])
    from_bi = bi_stats.assign_cm(from_bi, bi_stats.load_cm_map(), keep_unmapped=bi_stats.keep_all_cms())
    if from_bi.attrs.get("unmapped_cm_rows"):
        notes.append("BI coverage is incomplete: some saved rows have no mapped campaign manager and remain outside the selected team.")
    return pd.concat([saved_history, from_bi], ignore_index=True, sort=False)


def _read_stats_rows() -> Tuple[pd.DataFrame, str, Optional[str]]:
    """(строки в схеме статистики, источник, предупреждение).

    ACL-103 / ACL-3094: единственный источник отчёта — локальный архив
    (bi_archive). При BI его окно дописывается в архив при каждом чтении, и
    отчёт читается из архива. Источник ``bi`` — окно BI прочитано сейчас;
    ``archive`` — BI не ответил или не подключён на этом компьютере, показаны
    сохранённые дни. Без BI и без сохранённых дней — ``StatsNotConnected``
    (экран входа). Книга статистики больше не читается.
    """
    if not bi_stats.bi_enabled():
        try:
            stored = bi_archive.read_archive()
        except Exception as e:  # noqa: BLE001 — архив сломан: вход остаётся рабочим путём
            _log.warning("stats archive %s could not be read", bi_archive.archive_path(), exc_info=True)
            raise StatsNotConnected(
                f"the stats archive could not be read: {type(e).__name__}") from e
        if stored.empty:
            raise StatsNotConnected()
        notes = [NOT_CONNECTED_NOTE]
        return _archive_rows(stored, notes), "archive", " ".join(notes)

    notes: List[str] = []
    window = None
    bi_reason = "no answer"
    archive_reason = ""
    try:
        window = bi_stats.normalize(bi_stats.fetch_raw())
    except Exception as e:  # noqa: BLE001 — покажем архив ниже
        bi_reason = bi_stats.describe_error(e)
        notes.append(f"BI unavailable ({bi_reason}) — showing saved days.")
    try:
        if window is not None:
            bi_archive.ingest_bi_window(window)
        stored = bi_archive.read_archive()
    except Exception as e:  # noqa: BLE001 — архив сломан: только окно BI
        _log.warning("stats archive %s could not be read", bi_archive.archive_path(), exc_info=True)
        archive_reason = f"{type(e).__name__}: {bi_stats.redact(str(e))}"
        notes.append(f"Stats archive unavailable ({archive_reason}).")
        stored = None

    if stored is None:
        if window is None:
            raise bi_stats.BIUnavailable(
                f"BI unavailable ({bi_reason}) and the stats archive is unavailable ({archive_reason})")
        bi = bi_stats.assign_cm(window, bi_stats.load_cm_map(), keep_unmapped=bi_stats.keep_all_cms())
        if bi.attrs.get("unmapped_cm_rows"):
            notes.append("BI coverage is incomplete: some rows have no mapped campaign manager and remain outside the selected team.")
        # Review F4: only BI's window, without the saved history. The cache must
        # not keep it as complete data: the next Refresh reads the archive again.
        bi.attrs["archive_failed"] = True
        return bi, "bi", " ".join(notes)

    if stored.empty:
        raise bi_stats.BIUnavailable(
            f"BI unavailable ({bi_reason}) and the stats archive has no saved days yet")
    rows = _archive_rows(stored, notes)
    if window is None:
        print(f"[morning_service] {notes[0]}", file=sys.stderr)
    return rows, ("bi" if window is not None else "archive"), (" ".join(notes) or None)


def load_morning_report(
    *,
    my_cm: Optional[str] = None,
    trend_days: int = 7,
    country_filter: Optional[str] = None,
    skip_gsheet: bool = False,
    with_news: bool = False,
    news_fetcher: Optional[NewsFetcher] = None,
    enriched_df: Optional[pd.DataFrame] = None,
    account_rows_cached: Optional[List[Dict[str, Any]]] = None,
    progress: Callable[[str], None] | None = None,
) -> Tuple[Dict[str, Any], pd.DataFrame, List[str]]:
    """Build the full morning report from the statistics (BI + archive) + GSheet.

    Statistics are read + enriched ONCE. The enriched DataFrame is returned
    alongside the report dict so the caller (web app drilldown) doesn't
    re-read on every drill request.

    Pass ``enriched_df`` to skip re-reading statistics (Refresh reuses the DF
    when the source key is unchanged). GSheet fetch runs in parallel with the
    statistics load when both are needed.

    ``progress`` observes actual reading, processing and preparation boundaries.
    The statistics callback runs on the loader's worker thread when Sheets is
    fetched concurrently; callers own synchronization and job identity.

    Returns:
        (report_dict, enriched_df, warnings)

    Raises:
        StatsNotConnected: BI is not connected and there are no saved days.
        bi_stats.BIUnavailable: BI failed and there are no saved days.
    """
    warnings: List[str] = []

    # ACL-3094 (B3): дешёвая проверка до параллельной загрузки GSheet — экран
    # «Connect statistics» не должен каждый раз ходить в таблицу.
    if enriched_df is None and not bi_stats.bi_enabled():
        try:
            saved_days = bi_archive.archive_days()
        except Exception as e:  # noqa: BLE001 — сломанный архив: тот же экран входа
            _log.warning("stats archive %s could not be read", bi_archive.archive_path(), exc_info=True)
            raise StatsNotConnected(
                f"the stats archive could not be read: {type(e).__name__}") from e
        if not saved_days:
            raise StatsNotConnected()

    resolved_cm = _resolve_my_cm(my_cm)
    if not resolved_cm:  # ACL-3164: no fixed person; say so instead of showing a silent zero row
        warnings.append("Your CM name is not set (Logged as / MY_CM_NAME): section 1 highlights nobody "
                        "and sections 6-9 list every CM's accounts.")

    account_rows: List[Dict[str, Any]] = []
    sheet_rows: List[Dict[str, Any]] | None = None
    fallback_mode = False
    gsheet_error: Exception | None = None

    def _fetch_gsheet() -> List[Dict[str, Any]]:
        return fetch_account_rows(my_cm=resolved_cm)

    # GSheet + statistics are independent — run in parallel when both must load.
    if skip_gsheet:
        warnings.append("GSheet skipped (skip_gsheet=True)")
        if enriched_df is None:
            enriched_df = _load_enriched_df(progress=progress)
    elif account_rows_cached is not None:
        # Строки GSheet не зависят от дат. Пересобирая тот же отчёт за другой
        # период, ходить за ними второй раз незачем — а с пропуском GSheet
        # целиком погасли бы секции 6-9, что выглядело бы как «данных нет».
        account_rows = list(account_rows_cached)
    elif enriched_df is not None:
        try:
            account_rows = _fetch_gsheet()
        except Exception as e:  # noqa: BLE001 - graceful degradation
            gsheet_error = e
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            fut_gsheet = pool.submit(_fetch_gsheet)
            fut_df = pool.submit(_load_enriched_df, progress=progress)
            try:
                account_rows = fut_gsheet.result()
            except Exception as e:  # noqa: BLE001
                gsheet_error = e
            enriched_df = fut_df.result()

    if gsheet_error is not None:
        warnings.append(
            f"GSheet unavailable: {type(gsheet_error).__name__}: {gsheet_error}. "
            f"Sections 6-9 will be empty or limited."
        )

    if account_rows_cached is None and not skip_gsheet and gsheet_error is None and account_rows:
        sheet_rows = list(account_rows)          # as the sheet gave them, before this computer's accounts are added

    # If GSheet returned no accounts for this CM, fetch ALL accounts from the same
    # tab (no CM filter) so the campaign builder shows every available account.
    if not account_rows and not skip_gsheet and gsheet_error is None:
        try:
            all_rows = fetch_account_rows(my_cm=None)
        except Exception as e:  # noqa: BLE001
            all_rows = []
            warnings.append(f"GSheet fallback fetch failed: {type(e).__name__}: {e}")
        if all_rows:
            account_rows = all_rows
            fallback_mode = True
            warnings.append(
                f"GSheet has no accounts for {resolved_cm!r} today — "
                f"showing all {len(all_rows)} account(s) from the sheet (free to open campaigns)."
            )

    # Supplement with ad_account_map.csv: accounts that are Multilogin-mapped for
    # RPA but aren't listed in today's GSheet tab (e.g. not scheduled for any CM
    # today) still need to be pickable in Campaign Builder — otherwise a mapped
    # account is invisible until someone adds it to the sheet for that day.
    # По паре (аккаунт, страна), а не по одному имени: у аккаунта из листа могут
    # быть ещё страны, назначенные вручную, и без них он не виден в этих странах.
    existing_labels = {
        ((r.get("account_label") or "").strip().lower(), canonical_gsheet_country_code(str(r.get("country_code", ""))))
        for r in account_rows
    }
    csv_rows = _fallback_accounts_from_csv(resolved_cm)
    new_from_csv = [
        r for r in csv_rows
        if (r["account_label"].strip().lower(), canonical_gsheet_country_code(str(r.get("country_code", "")))) not in existing_labels
    ]
    if new_from_csv:
        account_rows = account_rows + new_from_csv
        fallback_mode = True
        # Предупреждения здесь нет намеренно. Аккаунты из карты, которых нет в
        # сегодняшнем листе, добавляются каждый день — это обычная работа, а не
        # событие. Полоса «Added 13 account(s)…» висела над дешбордом всегда,
        # убрать её было нельзя, и она приучала не читать это место вовсе. Тогда
        # настоящее предупреждение, встав туда же, тоже осталось бы непрочитанным.
        # Сами аккаунты видны там, где они и нужны, — на карте аккаунтов.

    account_rows = _drop_hidden_accounts(account_rows)

    assert enriched_df is not None

    if progress is not None:
        progress("preparing")
    report = build_morning_report(
        df=enriched_df,
        account_rows=account_rows,
        my_cm=resolved_cm,
        trend_days=trend_days,
        country_filter=country_filter,
    )
    report["is_fallback_mode"] = fallback_mode
    report["_sheet_rows"] = sheet_rows

    if with_news:
        sections = report.get("countries", [])
        max_workers = max(1, int(os.environ.get("MORNING_NEWS_WORKERS", "6")))

        def _load_country_news(section: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any] | None, str | None]:
            country = section.get("country", "")
            try:
                assets = [row.get("offer", "") for row in section.get("asset_summary", [])]
                news_context = build_news_context(
                    country,
                    assets,
                    top_combos=section.get("top_combos", []),
                    fetcher=news_fetcher,
                )
                return section, news_context, None
            except Exception as e:  # noqa: BLE001 - report should degrade gracefully
                return section, None, (
                    f"News context unavailable for {country}: {type(e).__name__}: {e}"
                )

        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [executor.submit(_load_country_news, section) for section in sections]
            for future in concurrent.futures.as_completed(futures):
                section, news_context, warning = future.result()
                if news_context is not None:
                    section["news_context"] = news_context
                if warning:
                    warnings.append(warning)
    report["stats_source"] = enriched_df.attrs.get("stats_source", "archive")
    # ACL-103e: валюта и граница дня источника — вместе с цифрами. Допущение
    # (пока BI не подтвердил) названо прямо, чтобы цифру не читали как точную.
    report["source_info"] = bi_compare.provenance(report["stats_source"], enriched_df)
    if report["stats_source"] in ("bi", "archive") and report["source_info"]["assumed"]:
        warnings.append(report["source_info"]["note"])
    note = enriched_df.attrs.get("stats_note")
    if note:
        warnings.append(note)
    # для пересборки за период: см. account_rows_cached выше
    report["_account_rows"] = account_rows
    return report, enriched_df, warnings

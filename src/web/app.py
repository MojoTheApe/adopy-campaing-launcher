"""FastAPI app: interactive morning report dashboard.

Routes:
    GET  /              - render the full morning report as HTML
    GET  /details       - return one <tr><td colspan> drill fragment
    POST /refresh       - rebuild report (reuse Excel DF), JSON or redirect to /
    POST /build-upload  - §11 selections → validated Upload FB xlsx download
    GET  /api/ref-data  - JSON with ad copies, creatives, targetings from Upload FB.xlsx
"""
from __future__ import annotations

from src.analysis_agent.country_names import COUNTRY_CODES as _COUNTRY_CODES, country_key

import asyncio
import contextvars
import functools
import ipaddress
import json
import logging
import math
import os
import re as _re
import re
import sys
import tempfile
import threading
import weakref
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict
from urllib.parse import urlencode, urlsplit

from fastapi import FastAPI, Query, Request, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.templating import Jinja2Templates

from src.web import account_notes as _account_notes
from src.web import operational_auth as _opauth
from src.web import builder_drafts as _builder_drafts
from src.web import landing_check as _landing_check
from src.web import buyer_holds as _buyer_holds
from src.web import limited_qa as _limited_qa
from src.web import limited_qa_scope as _lqa_scope
from src.keitaro import client as _keitaro
from src.web import keitaro_links as _keitaro_links

# Make project root importable when invoked via `uvicorn src.web.app:app`
_PROJ_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJ_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJ_ROOT))

from src.analysis_agent import account_names as _account_names
from src.analysis_agent.morning_drilldown import get_underlying_rows
from src.analysis_agent.morning_report import _my_cm_totals
from src.campaign_bridge.assembly import assemble_account_upload, assemble_from_form_slots
from src.fb_ads_rpa.preview import preview_campaign_drafts
from src.fb_api.connection import user_started_action
from src.web.publish_jobs import (DuplicateJobError, get_job, job_review_refused, known_request_job, request_guard,
                                 start_job, cancel_job)
from src.web.cache import (
    background_build_state,
    background_progress_callback,
    cache_built_at,
    cache_clear,
    entry_source_key,
    forget_background_error,
    get_cached_report,
    rebuild_deferred,
    has_entry as report_has_entry,
    peek_cached_report,
    recheck_bi_revision,
    start_background_build,
    verified_source_key,
)
from src.analysis_agent import bi_stats
from src.web import report_store
from src.web.request_limits import (
    BUILDER_FORM,
    DEFAULT_MAX_BODY,
    ROUTE_MAX_BODY,
    RequestBodyLimit,
    SafeStaticFiles,
    read_form,
)
from concurrent.futures import ThreadPoolExecutor
from src.analysis_agent.money_format import fmt_usd, fmt_currency, fmt_summary_amount
from src.analysis_agent import metric_columns
from src.web import period_compare
from src.creative_agent.creative_scanner import find_creative_file, scan_file, SUPPORTED_EXTS
from src.creative_agent.audience_builder import build_audience_profile
from src.creative_agent.stats_correlator import correlate
from src.creative_agent.vision_analyzer import analyze as vision_analyze
from src.creative_agent.prompt_generator import generate_brief
from src.upload_agent.build_upload_excel import load_reference_data
from src.campaign_bridge.open_rec_mapper import parse_creative_from_ad_title
from config.paths import (
    BusyFileError,
    get_ad_account_map_path,
    get_creatives_root,
    get_upload_fb_excel_path,
    update_machine_env,
    write_csv_atomic,
)
from src.campaign_bridge.link_validation import classify_link
from src.meta_campaign_agent.ad_account_map import (alias_conflict, load_ad_account_map, map_name_for,
                                                 resolve_account_entry)
from src.web.user_accounts import PendingSaveError
from src.web.adset_helpers import parse_adset_for_builder, resolve_interest_alias
from src.meta_campaign_agent.creative_finder import (
    find_creative_file as _find_creative_file_scoped,
    CreativeNotFoundError,
    CreativeUnavailableError,
    AmbiguousCreativeError,
)


_TEMPLATES_DIR = Path(__file__).parent / "templates"
_STATIC_DIR = Path(__file__).parent / "static"
_FAVICON = _STATIC_DIR / "favicon.svg"
_FAVICON_ICO = _STATIC_DIR / "favicon.ico"
templates = Jinja2Templates(directory=str(_TEMPLATES_DIR))


_ref_opts_cache: dict | None = None
_ref_opts_mtime: float = -1.0
_ref_full_cache: dict | None = None
_ref_full_mtime: float = -1.0


class CountryLinksUnreadable(ValueError):
    """ACL-3225: the row's tracking_links cell is not a JSON object; a save never overwrites it."""


def _save_link_to_machine_map(account_name: str, link: str, country: str | None = None) -> bool:
    """Store the tracking link locally; False means the account is not mapped.

    Rewrites the whole CSV rather than patching a line: the file is a dozen
    rows, and a half-written map is worse than a slow one.

    ACL-3225: with ``country`` only that country's entry of the ``tracking_links`` cell is set;
    the account link (``tracking_link``) stays as it is and is still read for other countries.
    """
    import csv as _csv

    map_path = Path(get_ad_account_map_path())
    if not map_path.is_file():
        return False
    with open(map_path, newline="", encoding="utf-8-sig") as f:
        reader = _csv.DictReader(f)
        rows = list(reader)
        fieldnames = list(reader.fieldnames or [])
    if not fieldnames:
        return False
    if "tracking_link" not in fieldnames:
        fieldnames.append("tracking_link")

    name_lower = (account_name or "").strip().casefold()
    exact = [row for row in rows if (row.get("account_name") or row.get("account") or "").strip().casefold() == name_lower]
    if not exact:
        # ACL-3075: the same account under its other name (explicit name rule) keeps one row.
        from src.meta_campaign_agent.ad_account_map import map_name_for
        alias = map_name_for([(r.get("account_name") or r.get("account") or "").strip() for r in rows], account_name)
        exact = [row for row in rows if alias and (row.get("account_name") or row.get("account") or "").strip() == alias]
    candidates = exact or [row for row in rows if name_lower and
        (row.get("account_name") or row.get("account") or "").strip() and (
        name_lower in (row.get("account_name") or row.get("account") or "").casefold()
        or (row.get("account_name") or row.get("account") or "").strip().casefold() in name_lower)]
    if not candidates:
        return False
    if len(candidates) != 1:
        raise ValueError("Account name is ambiguous; use the complete account name")
    hit = candidates[0]
    key = _limited_qa.country_key(country) if country else ""
    if key:
        from src.meta_campaign_agent.ad_account_map import parse_tracking_links

        links = parse_tracking_links(hit.get("tracking_links"))
        if links is None:
            raise CountryLinksUnreadable(
                "The country links of this account could not be read; fix tracking_links in the account map.")
        links[key] = (link or "").strip()
        hit["tracking_links"] = json.dumps(links, ensure_ascii=False, sort_keys=True)
        if "tracking_links" not in fieldnames:
            fieldnames.append("tracking_links")
        write_csv_atomic(map_path, fieldnames, rows)
        return True
    hit["tracking_link"] = (link or "").strip()
    hit["tracking_link_set"] = "1"
    if "tracking_link_set" not in fieldnames:
        fieldnames.append("tracking_link_set")
    write_csv_atomic(map_path, fieldnames, rows)
    return True


def _write_link_to_excel(account_name: str, link: str) -> str | None:
    """Write tracking link to Upload FB.xlsx → Accounts sheet → Link column.

    Returns the matched account name if found, or None if not found.
    Invalidates the in-memory ref cache so the next request picks up the new value.
    """
    from openpyxl import load_workbook as _lw

    excel_path = get_upload_fb_excel_path()
    if not os.path.isfile(excel_path):
        return None

    wb = _lw(excel_path, read_only=False, data_only=False)
    if "Accounts" not in wb.sheetnames:
        wb.close()
        return None

    ws = wb["Accounts"]

    # Find columns
    account_col = link_col = None
    for col in range(1, ws.max_column + 1):
        hdr = (ws.cell(row=1, column=col).value or "")
        if str(hdr).strip().lower() == "account":
            account_col = col
        elif str(hdr).strip().lower() == "link":
            link_col = col

    if not account_col or not link_col:
        wb.close()
        return None

    # Find matching row (case-insensitive, partial match same as get_account_info)
    name_lower = account_name.strip().lower()
    matched_row = None
    matched_name = None
    for r in range(2, ws.max_row + 1):
        val = ws.cell(row=r, column=account_col).value
        if val is None:
            continue
        key = str(val).strip()
        if key.lower() == name_lower or name_lower in key.lower() or key.lower() in name_lower:
            matched_row = r
            matched_name = key
            break

    if matched_row is None:
        wb.close()
        return None

    ws.cell(row=matched_row, column=link_col).value = link.strip() or None
    # Save beside the workbook and replace only after openpyxl produced a
    # complete ZIP. A crash during wb.save() must not destroy the operator's
    # Upload FB source file.
    target = Path(excel_path)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{target.stem}.", suffix=f".tmp{target.suffix}", dir=target.parent
    )
    os.close(fd)
    temp_path = Path(temp_name)
    try:
        wb.save(temp_path)
        os.replace(temp_path, target)
    finally:
        wb.close()
        temp_path.unlink(missing_ok=True)

    # Invalidate ref caches so the next dashboard load picks up the new link
    global _ref_full_cache, _ref_full_mtime, _ref_opts_cache, _ref_opts_mtime
    _ref_full_cache = None
    _ref_full_mtime = -1.0
    _ref_opts_cache = None
    _ref_opts_mtime = -1.0

    return matched_name


def _load_draft_status() -> dict:
    """Load current build verdicts, including interrupted and unverified runs."""
    from src.web.publish_jobs import load_draft_status

    return load_draft_status()


def _get_upload_ref_cached() -> dict:
    """Return the full load_reference_data() result, cached by file mtime."""
    global _ref_full_cache, _ref_full_mtime
    excel_path = get_upload_fb_excel_path()
    if not os.path.isfile(excel_path):
        return {}
    try:
        mtime = os.path.getmtime(excel_path)
    except OSError:
        return {}
    if _ref_full_cache is not None and mtime == _ref_full_mtime:
        return _ref_full_cache
    try:
        ref = load_reference_data(excel_path)
        _ref_full_cache = ref
        _ref_full_mtime = mtime
        return ref
    except Exception:
        return {}


def _my_goal_countries(report: dict | None, cm: str | None = None) -> list[str]:
    """Страны человека — стартовый список его целей, пока своих он не задал.

    Где у него есть хоть что-то в книге (спенд, лиды, депозиты), плюс страны,
    к которым он сам привязал аккаунты на карте этой машины. Чужие страны
    сюда не попадают: 30.09 у байера стояли цели владельца (ACL-1452).

    `report` должен быть полным (за всю книгу), а не отчётом за период:
    панель и сохранение берут страны из одного источника, иначе первая
    правка сохранит не те страны, что человек видел. Отчёт берётся только
    если он про того же `cm`; карта связей этой машины — только для её
    хозяина (MY_CM_NAME): тимлид, правящий чужие цели, не дарит их своих
    стран.
    """
    report = report or {}
    from src.web.buyer import default_cm

    report_cm = (report.get("my_cm") or default_cm() or "").strip()
    who = (report_cm if cm is None else cm).strip()
    out: list[str] = []
    if who.casefold() == report_cm.casefold():
        for country in report.get("countries", []):
            totals = country.get("my_totals") or {}
            if any(float(totals.get(k) or 0) for k in ("spend", "leads", "deposits")):
                out.append((country.get("country") or "").strip())
    owner = default_cm()
    if who and owner and who.casefold() == owner.casefold():
        try:
            from src.web import account_links

            out += [v for v in account_links.all_values("country") if account_links.accounts_for("country", v)]
        except Exception:  # карта связей не должна ронять цели
            pass
    return [c for c in out if c]


def _build_goals_view(report: dict, seed_countries: list[str] | None = None) -> dict:
    """Each country's target next to what actually happened, ready to render.

    Progress is computed here rather than in the page so the compact strip and
    any future screen cannot drift apart — and so a country with a target but no
    data still appears, at zero, instead of vanishing on the day it matters most.
    """
    from src.web import goals as goals_store

    if _web_child.is_web_child():
        # Never cache a manager's private KPIs in a reusable report. The
        # scoped panel fetches its own fresh goals independently of view filters.
        return {"cm": "", "rows": [], "target": 0, "deposits": 0, "pct": None, "team_lead": False}

    cm = (report.get("my_cm") or os.environ.get("MY_CM_NAME") or "").strip()
    actual: dict[str, dict] = {}
    for country in report.get("countries", []):
        name = (country.get("country") or "").strip()
        totals = country.get("my_totals") or {}
        for key in {name.casefold(), _country_code(name).casefold()}:
            if key:
                actual[key] = totals

    rows = []
    # Стартовые страны — из полного отчёта (seed_countries), а не из отчёта
    # за период: так их видит и сохраняет POST /goals (ACL-1452, ревью #453).
    if seed_countries is None:
        seed_countries = _my_goal_countries(report, cm)
    for goal in goals_store.for_cm(cm, seed_countries):
        name = (goal.get("country") or "").strip()
        got = actual.get(name.casefold()) or actual.get((goal.get("code") or "").casefold()) or {}
        target = int(goal.get("ftd") or 0)
        deposits = int(got.get("deposits") or 0)
        leads = int(got.get("leads") or 0)
        spend = float(got.get("spend") or 0.0)
        rows.append({
            **goal,
            "deposits": deposits,
            "leads": leads,
            "spend": spend,
            "cpa_actual": (spend / deposits) if deposits else None,
            "cr_actual": (deposits / leads * 100.0) if leads else None,
            "pct": min(100, round(deposits / target * 100)) if target else None,
        })

    rows.sort(key=lambda r: (r.get("market") or "", r.get("country") or ""))
    total_target = sum(int(r.get("ftd") or 0) for r in rows)
    total_deposits = sum(r["deposits"] for r in rows)
    return {
        "cm": cm,
        "rows": rows,
        "target": total_target,
        "deposits": total_deposits,
        "pct": min(100, round(total_deposits / total_target * 100)) if total_target else None,
        "team_lead": goals_store.is_team_lead(),
    }


def _workbench_goals(goals_view: dict) -> dict:
    """{страна (casefold): {ftd, cpa, cr}} — цели из My Goals; пустое поле = цели нет."""
    out: dict[str, dict] = {}
    for row in (goals_view or {}).get("rows", []):
        name = (row.get("country") or "").strip().casefold()
        if name:
            out[name] = {"ftd": row.get("ftd") or None, "cpa": row.get("cpa"), "cr": row.get("cr"),
                         "leads_per_day": row.get("leads_per_day")}
    return out


def _workbook_dates(df) -> list[str]:
    """Every date the workbook actually has, as ISO strings.

    The calendar greys out everything else. Offering a full month when the file
    holds two days is an invitation to pick a day and conclude the accounts are
    dead — the data was never there, and the screen should say so before the
    click, not after.
    """
    try:
        import pandas as pd

        if df is None or "Date" not in getattr(df, "columns", []):
            return []
        # ACL-1399: спрашивается из цикла событий на каждый опрос «готово ли»;
        # книга в кэше не меняется, а разбор дат — ~0.2 с. Помним последнюю.
        memo = _DATES_MEMO[0]
        if memo is not None and memo[0]() is df:
            return list(memo[1])
        days = pd.to_datetime(df["Date"], errors="coerce").dt.date.dropna()
        dates = sorted({d.isoformat() for d in days})
        try:
            _DATES_MEMO[0] = (weakref.ref(df), tuple(dates))
        except TypeError:
            pass
        return dates
    except Exception:
        return []


_DATES_MEMO: list = [None]


def _month_to_date(dates: list[str]) -> tuple[str, str]:
    """Месяц по текущее число — от календаря, а не от последнего дня книги.

    Раньше считалось от книги: если файл отстал на два дня, период молча
    заканчивался позавчера. Выглядело аккуратно и было неправдой — «месяц по
    текущее число» показывал не по текущее число, а пресет «This month» в
    календаре не совпадал с умолчанием, хотя называется так же.

    Отставшая книга даёт в конце пустые дни — это видно в шапке по датам и
    честнее, чем тихо сдвинутая граница. Но если в текущем месяце книга не
    знает вообще ничего, дешборд открылся бы пустым, а причина была бы не
    видна: тогда откатываемся на её последний месяц.
    """
    from datetime import date as _date

    if not dates:
        return "", ""
    today = _date.today()
    start = today.replace(day=1).isoformat()
    end = today.isoformat()
    if any(start <= d <= end for d in dates):
        return start, end
    last = dates[-1]
    return last[:7] + "-01", last


def resolve_period(df, date_from: str, date_to: str, span: str) -> tuple[str, str]:
    """Какой период показывать: выбранный, «все даты» или умолчание.

    Одно место на весь дешборд — иначе шапка и карта аккаунтов рано или поздно
    начнут показывать разные месяцы и оба будут выглядеть правдой.
    """
    if span == "all":
        return "", ""
    if date_from or date_to:
        return date_from, date_to
    return _month_to_date(_workbook_dates(df))


#: отчёты за период — ключ (excel mtime, менеджер, период). Пересборка стоит
#: около секунды, и без кэша она случалась бы на каждом переключении вкладки.
_PERIOD_CACHE: dict[tuple, dict] = {}
_PERIOD_CACHE_MAX = 8
_PERIOD_LOCK = threading.Lock()


class PeriodReportError(RuntimeError):
    """A requested range could not be calculated; full totals cannot replace it."""


def report_for_period(report: dict, df, date_from: str, date_to: str) -> dict:
    """Тот же отчёт, посчитанный только по строкам внутри периода.

    Excel уже разобран и лежит в кэше — здесь пересобирается только сам отчёт.
    Без периода возвращается ровно то, что пришло: ни лишней работы, ни риска
    разойтись с общим кэшем.
    """
    if df is None or not (date_from or date_to):
        return report

    from src.web.buyer import get_selected_cm

    key = _period_key(report, date_from, date_to)
    # Callers outside the main cache may supply a standalone report. Without
    # a source revision it is safer to recalculate than to retain stale values.
    cacheable = report.get("_cache_revision") is not None
    hit = _PERIOD_CACHE.get(key) if cacheable else None
    if hit is not None:
        return hit

    rows = _filter_by_period(df, date_from, date_to)
    try:
        from src.analysis_agent.morning_service import load_morning_report

        scoped, _df, _warnings = load_morning_report(
            my_cm=report.get("my_cm") or get_selected_cm(),
            enriched_df=rows, account_rows_cached=report.get("_account_rows")
        )
    except Exception as exc:
        raise PeriodReportError("Could not calculate the selected period. Refresh and try again.") from exc

    scoped["period_from"] = date_from
    scoped["period_to"] = date_to
    if cacheable:
        # Период теперь считают и фоновая сборка, и пул запросов (ACL-1399).
        with _PERIOD_LOCK:
            while len(_PERIOD_CACHE) >= _PERIOD_CACHE_MAX:
                _PERIOD_CACHE.pop(next(iter(_PERIOD_CACHE)))
            _PERIOD_CACHE[key] = scoped
    return scoped


def _period_key(report: dict, date_from: str, date_to: str) -> tuple:
    from config import signed_in
    from src.web.buyer import get_selected_cm

    return (
        signed_in.tag(),
        report.get("_cache_revision"),
        (report.get("my_cm") or get_selected_cm() or ""),
        date_from,
        date_to,
    )


def _period_cached(report: dict, date_from: str, date_to: str) -> bool:
    return (report.get("_cache_revision") is not None
            and _period_key(report, date_from, date_to) in _PERIOD_CACHE)


def _filter_by_period(df, date_from: str, date_to: str):
    """Rows inside [from, to]. Either end may be blank — then it is not bounded."""
    if df is None or not (date_from or date_to) or "Date" not in getattr(df, "columns", []):
        return df
    try:
        import pandas as pd

        days = pd.to_datetime(df["Date"], errors="coerce").dt.date
        mask = days.notna()
        if date_from:
            mask &= days >= pd.to_datetime(date_from).date()
        if date_to:
            mask &= days <= pd.to_datetime(date_to).date()
        return df[mask]
    except Exception:
        return df


def _restore_removed(account: str, allowed) -> None:
    """ACL-3601: the person put an account they had removed into a country: it is added again.

    Desktop also tells the Hub (queued, sent right after); in Web a removed account of one's own has left the scope
    and comes back only through Add."""
    from src.web import user_accounts

    who = _same_account(allowed) if allowed else user_accounts._name_key  # noqa: SLF001
    gone = [n for n in user_accounts.load_state()["removed"] + user_accounts.pending_removals(user_accounts.me())
            if who(n) == who(account)]
    if not gone:
        return
    if _web_child.is_web_child():
        user_accounts.restore(gone)
    else:
        user_accounts.queue_pending(user_accounts.me(), [{"account_name": account}])
        user_accounts.restore(gone)


async def _hub_names(labels):
    """ACL-3592, Web: whether a name the Hub keeps is one of these accounts, as Home reads it. None on Desktop.

    A name with its own map row is its own account. Asked while the rows are still there."""
    if not _web_child.is_web_child():
        return None
    allowed = await asyncio.to_thread(_opauth.visible_grants)
    if not isinstance(allowed, _opauth.Names):      # the Hub did not answer: exact and rule-equal names only
        allowed = _opauth.Names()
    from src.meta_campaign_agent.ad_account_map import load_ad_account_map, map_name_for

    try:
        map_names = list(load_ad_account_map(get_ad_account_map_path()))
    except (OSError, ValueError):
        map_names = []
    rows = {" ".join(n.split()).casefold() for n in map_names}
    who = _same_account(allowed)
    keys = {_opauth.account_key(label) for label in labels}
    accounts = {who(label) for label in labels}
    from src.analysis_agent.account_names import account_key as name_key

    def mine(name: str) -> bool:
        if _opauth.account_key(name) in keys:
            return True
        if " ".join(name.split()).casefold() in rows:
            return False
        if not dict.__contains__(allowed, _opauth.account_key(name)):
            # A longer name of the row settings sync wrote it into ("Elf191 - Person"), under the same number.
            row = map_name_for(map_names, name)
            if row and _opauth._number(row) == _opauth._number(name) and _opauth.account_key(row) in keys:
                return True
        # ACL-3601: by the number alone only a name of the scope (or an explicit name rule) means this account; a
        # similar account that stopped being the person's keeps its own countries.
        if not dict.__contains__(allowed, _opauth.account_key(name)) and name_key(name) not in {name_key(x) for x in labels}:
            return False
        return who(name) in accounts

    return mine


def _same_account(allowed):
    """ACL-3592: which account of the scope a stored name means, as Home matches it (`Elf191 CO` is `Elf191`)."""
    who = _opauth.Identities(allowed)
    return lambda name: who[allowed._find(_opauth.account_key(name)) or name]


def _own_accounts_view(allowed, *period, only=None) -> dict:
    """ACL-3627: what tells the signed-in person's own accounts on the map, for «Me» in Company traffic.

    Web: ``own_label``, whether an account is assigned to the person (a lead and an admin see more accounts).
    Desktop: the map follows the Workspace buyer; with another one chosen the person's own countries are read here."""
    if allowed is not None:
        if _opauth.unavailable(allowed):
            return {}
        who = _same_account(allowed)
        own = {who(key) for key in getattr(allowed, "own", set(allowed))}
        return {"own_label": lambda label: who(label) in own}
    from src.web.account_buyer import _key
    from src.web.buyer import default_cm, get_selected_cm, rendering_cm

    person = default_cm()
    if _key(person) == _key(get_selected_cm()):
        return {}
    with rendering_cm(person):
        return {"own_countries": _build_account_map_view({"countries": []}, *period, compare_only=True,
                                                        only=only)["countries"]}


def _build_account_map_view(
    report: dict,
    df=None,
    date_from: str = "",
    date_to: str = "",
    span: str = "",
    compare_only: bool = False,
    only: "set[str] | None" = None,
) -> dict:
    """The account map on Home: every country, its accounts, and what they did.

    ``compare_only`` (ACL-2808): карта прошлого периода для PeriodCompare. Сравнение
    читает только страны, их строки и итоги; источник статистики по каждому
    аккаунту из списка Available на странице не рисуется, и его не считаем.

    Countries come from the links store, not from the workbook, because the two
    answer different questions. The workbook says where money was spent; the
    links say where this team decided to work. A country that was opened
    yesterday has no spend yet and must still appear, and a country that was
    closed must stop appearing even while last week's numbers are still in the
    file.

    Numbers come from the selected statistics source, per account per country — leads, deposits,
    spend, CPL, CPA, CR are already computed there, so nothing is recalculated
    here and the map cannot disagree with the rest of the page.
    """
    from src.web import account_links

    allowed = _opauth.visible_grants()
    # ACL-3514: отметка состояния аккаунтов для вкладки — до чтения связей и по тому же ответу Hub, без ещё одного запроса.
    accounts_revision = _builder_access.revision(allowed) if allowed is not None and not compare_only else ""
    try:
        if allowed is None:
            account_links.seed_from_account_map()
    except Exception:  # pragma: no cover - a missing map must not blank the page
        pass

    # account performance per (country, account), straight from the report.
    #
    # Keyed by BOTH the full name and the two-letter code: the account map has
    # always stored codes ("CR"), the workbook and the report use full names
    # ("Costa Rica"), and matching on one of them alone silently produces a map
    # where every account says "no data" — which reads as a data problem rather
    # than as a join that missed.
    # Ничего не выбрано — это не «покажи всё». Пустой период молча складывал
    # каждый день книги в одно число, и никто этого не выбирал; месяц по
    # текущее число — тот ответ, который человек и имеет в виду. «Все даты»
    # остаются, но теперь их надо попросить (span=all).
    dates = _workbook_dates(df)
    if not date_from and not date_to and span != "all":
        date_from, date_to = _month_to_date(dates)

    period = _filter_by_period(df, date_from, date_to) if (date_from or date_to) else None

    per_country: dict[str, dict[str, dict]] = {}
    labels_in_report: set[str] = set()
    display_name: dict[str, str] = {}
    # «Что сделать» и «готов ли» жили в отдельной секции под картой, где тот
    # же аккаунт описывался второй раз — своими числами и своей формой
    # подключения. Числа там дублировались, форма была хуже той, что на карте
    # (просила номер кабинета руками вместо того, чтобы прочитать его у
    # профиля), а эти два поля не показывались больше нигде. Секция убрана,
    # поля переехали сюда.
    todo_by_country: dict[str, dict[str, dict]] = {}
    for country in report.get("countries", []):
        name = (country.get("country") or "").strip()
        bucket: dict[str, dict] = {}
        todo: dict[str, dict] = {}
        for row in country.get("account_rows") or []:
            label = (row.get("account_label") or "").strip()
            if not label:
                continue
            labels_in_report.add(label)
            todo[label.casefold()] = {
                "to_do": row.get("to_do_display") or "",
                "ready": bool(row.get("is_ready")),
            }
            if period is None:
                bucket[label] = row.get("account_excel") or {}
            else:
                # Пересчёт за выбранный период тем же кодом, что считает всё
                # остальное на странице: две формулы для одного числа рано или
                # поздно разойдутся, и разойдутся молча.
                from src.analysis_agent.morning_report import build_account_performance_summary

                bucket[label] = build_account_performance_summary(
                    period, name, (row.get("alias") or label)
                )
        for key in {name.casefold(), _country_code(name).casefold()}:
            if key:
                per_country[key] = bucket
                todo_by_country[key] = todo
                display_name.setdefault(key, name)

    map_path = get_ad_account_map_path()
    map_entries = load_ad_account_map(map_path) if os.path.isfile(map_path) else {}
    map_entries = _opauth.scoped_projection(map_entries, allowed)
    # Per-buyer map: only the selected buyer's accounts are listed. The entries
    # stay whole (profiles, ids) for lookups; only the lists below are narrowed.
    from src.web import account_buyer as _ab

    from src.web.buyer import get_selected_cm as _selected_cm

    _tags = _ab.tags()
    from src.web import user_accounts as _uacc

    removed = _uacc.removed_keys()     # ACL-3601: a removed account is in no list
    # ACL-3737: `only` - карта из названных аккаунтов (строки ленты после чтения), без счёта всех остальных.
    _mine = lambda label: (only is None or label.casefold() in only) and not _uacc.is_removed(label, removed) and (  # noqa: E731
        _ab.is_visible(label, tag_map=_tags) if allowed is None else _opauth.account_key(label) in allowed)
    known = [k for k in map_entries if _mine(k)]
    candidates = set(known) | labels_in_report if allowed is None else {grant.account for grant in allowed.values()}
    all_known = sorted({a for a in candidates if _mine(a)}, key=str.casefold)

    # Названия стран и имена аккаунтов берём из самой книги, а не только из
    # отчёта. Отчёт строится за сегодня: 8 сентября книга заканчивалась 7-м, в
    # отчёте не было ни одной страны — и карта показывала сплошные прочерки при
    # любом совпадении имён. Числа карты не должны зависеть от того, случился ли
    # сегодня хоть один лид.
    wb_country: dict[str, str] = {}
    try:
        if df is not None and "Country Final" in df.columns:
            for name in {str(c).strip() for c in df["Country Final"].dropna()}:
                if not name:
                    continue
                wb_country.setdefault(name.casefold(), name)
                wb_country.setdefault(_country_code(name).casefold(), name)
    except Exception:  # pragma: no cover - кривая книга не должна гасить карту
        wb_country = {}

    frame = period if period is not None else df

    def _numbers(country_name: str, alias: str) -> dict:
        """Числа одного аккаунта прямо из книги за выбранный период.

        Тем же кодом, что считает страницу: `alias_matches` слепа к хвостам
        вроде «EC Ait», так что подключённое имя сходится с книжным само.
        """
        if frame is None or not country_name or not alias:
            return {}
        try:
            from src.analysis_agent.morning_report import build_account_performance_summary

            return build_account_performance_summary(frame, country_name, alias)
        except Exception:  # pragma: no cover
            return {}

    def _elsewhere(country_name: str, alias: str) -> dict[str, float]:
        """Где ещё в книге лежат числа этого аккаунта за тот же период.

        Без этого «строк нет» и «строки есть, но под другой страной» выглядят
        одинаково — прочерком. А это разные вещи: во втором случае аккаунт
        привязан не туда, и человеку надо чинить привязку, а не искать данные.
        """
        if frame is None or not alias:
            return {}
        try:
            from src.analysis_agent.analyze_fb_stats import alias_matches

            hit = frame[alias_matches(frame["Account Alias"], alias)]
            if hit.empty:
                return {}
            here = (country_name or "").strip().casefold()
            out: dict[str, float] = {}
            for name, spend in hit.groupby("Country Final")["$ Spend"].sum().items():
                label = str(name).strip()
                if label and label.casefold() != here and float(spend):
                    out[label] = round(float(spend), 2)
            return out
        except Exception:  # pragma: no cover
            return {}

    # Показания Read нужны и построчно (в таблице), и суммой в свёрнутой
    # строке страны — снимаются один раз до цикла.
    live = {} if span == "all" else _live_spend(date_from, date_to)
    # ACL-1282: у разбивки больше нет своей кнопки, на которой была видна её
    # неудача. Отказ показывается в той же клетке, что и спенд, и должен
    # пережить перезагрузку страницы — значит приходит с сервера.
    splits = {} if span == "all" else _live_splits(date_from, date_to)
    # ACL-1271: у кого за эти даты чтения нет вовсе — последнее удачное чтение
    # за другие даты. Показывается помеченным и в итоги страны не входит.
    # Без дат читать нечего (кнопка «Select dates»), и «not the dates on
    # screen» там неправда — запасное чтение только при выбранном периоде.
    fallback = _fallback_spend(live) if (date_from and span != "all") else {}

    countries: list[dict] = []
    for stored in account_links.all_values("country"):
        key = stored.casefold()
        stats = per_country.get(key, {})
        # Show the country the way the rest of the page shows it. The map stores
        # whatever was typed when the account was connected — often a code — and
        # a Home screen reading "CR" next to a sidebar reading "Costa Rica"
        # invites the reader to wonder whether they are the same place.
        country_name = display_name.get(key) or wb_country.get(key, stored)
        todo = todo_by_country.get(key, {})
        rows = []
        _placed = account_links.accounts_for("country", stored)
        _own = [a for a in _placed if _mine(a)]
        if _placed and not _own and not account_links.country_marked_for(stored, _selected_cm()):
            # The country holds only other buyers' accounts: not this buyer's map,
            # unless this buyer added the country themselves (ACL-2853).
            continue
        if not _placed and not account_links.empty_country_visible_to(stored, _selected_cm()):
            # ACL-2853: пустую страну с меткой другого байера этот байер не видит.
            continue
        for label in _own:
            excel = _numbers(country_name, label) or stats.get(label) or {}
            # Имя из Multilogin (`KLD_BFL_X84`) с книжным (`FacebookMKTOBFLX84`)
            # не сходится ничем, кроме хвоста — того самого, которым аккаунт и
            # называют вслух. Это уже догадка, поэтому она идёт последней, берётся
            # только при единственном совпадении и всегда подписывается на экране.
            alias = ""
            alias_exact = False
            from src.analysis_agent.account_names import rule_split

            # Под явным правилом имени разрешатель нужен и когда числа уже
            # нашлись: пользователь должен видеть, из какого имени книги они.
            if not excel.get("has_data") or rule_split(label):
                # Тот же разрешатель, что и у раскрытия объявлений: два способа
                # отвечать на один вопрос однажды разойдутся, и разойдутся молча.
                # Resolve identity against the whole workbook. A date filter
                # must not hide a collision or an older exact match.
                resolved = workbook_alias_for(df, country_name, label)
                if resolved and resolved.casefold() != label.casefold():
                    # Явное правило имён — точное совпадение: имя из книги
                    # по-прежнему показываем, но без пометки «догадка по хвосту».
                    from src.analysis_agent.account_names import account_key

                    alias = resolved
                    alias_exact = account_key(resolved) == account_key(label)
                    excel = _numbers(country_name, resolved) or excel
            rows.append({
                "account": label,
                # номер кабинета из карты аккаунтов — Home показывает его второй строкой под именем
                "act_id": (getattr(map_entries.get(label), "ad_account_id", "") or "").strip(),
                # ACL-2557: «Open profile» на Home только у аккаунтов с привязанным профилем Multilogin
                "has_profile": bool((getattr(map_entries.get(label), "profile_id", "") or "").strip()),
                # чем именно подставлены числа — чтобы совпадение по хвосту
                # никогда не выглядело как имя самого аккаунта
                "workbook_alias": alias,
                # True — имя из книги найдено по явному правилу (config/
                # account_name_rules.json), а не угадано по хвосту
                "workbook_alias_exact": alias_exact,
                # страны, под которыми числа этого аккаунта лежат на самом деле
                "elsewhere": {} if excel.get("has_data") else _elsewhere(country_name, alias or label),
                # состояние кабинета — без периода: спенд отвечает «сколько за
                # эти дни», состояние — «что с ним сейчас»
                "status": _account_status(label),
                # то же имя, что и у чисел: связка знает аккаунт по имени
                # Multilogin, отчёт — по книжному
                **{
                    k: (todo.get((alias or label).casefold()) or todo.get(label.casefold()) or {}).get(k, "" if k == "to_do" else False)
                    for k in ("to_do", "ready")
                },
                # «Книга про него не знает» и «книга знает и не считает
                # готовым» — разные вещи, а слово на экране было одно. Тестовый
                # аккаунт, заведённый на дешборде, в рабочей книге не появится
                # никогда, и вечное «needs setup» на нём означало бы задачу,
                # которой не существует.
                "in_workbook": bool(todo.get((alias or label).casefold()) or todo.get(label.casefold()))
                    or _workbook_has_account(df, country_name, label),
                "assets": account_links.values_for(label, "asset"),
                "countries": [
                    display_name.get(v.casefold(), v)
                    for v in account_links.values_for(label, "country")
                ],
                "spend": excel.get("spend"),
                "leads": excel.get("leads"),
                "deposits": excel.get("deposits"),
                "cpl": excel.get("cpl"),
                "cpa": excel.get("cpa"),
                "cr": excel.get("cr"),
                "has_data": bool(excel.get("has_data")),
            })
        # Спенд, снятый с самих кабинетов (Read), суммируется по стране
        # НА валюту: KWD и USD в одну цифру не складываются, а «не читали»
        # не равно нулю (acl-356). Пустой live_sums — «никто не смотрел».
        live_sums: dict[str, float] = {}
        unknown_sums: list[dict] = []
        live_read = 0
        for r in rows:
            lr = live.get(r["account"]) or {}
            if lr.get("state") != "ok" or lr.get("spend") is None:
                continue
            try:
                amount = float(lr["spend"])
            except (TypeError, ValueError):
                continue
            if not math.isfinite(amount):
                continue
            live_read += 1
            cur = str(lr.get("currency") or "").upper()
            if re.fullmatch(r"[A-Z]{3}", cur):
                live_sums[cur] = live_sums.get(cur, 0.0) + amount
            else:
                # Unknown units cannot be added to one another. The sign Meta
                # wrote ("$") is kept for display; it still does not say
                # dollars or pesos, so these stay separate values.
                unknown_sums.append({"currency": str(lr.get("currency") or "").strip(),
                                     "spend": amount, "account": r["account"]})

        countries.append({
            # `country` is what the reader sees, `key` is what the store knows.
            # They differ whenever the account map holds a code ("KW") and the
            # report holds a name ("Kuwait") — and a button that sends the label
            # instead of the key returns HTTP 200 having changed nothing.
            "country": country_name,
            "key": stored,
            "rows": rows,
            "spend": sum(r["spend"] or 0 for r in _rows_counted_once(rows)),
            "leads": sum(r["leads"] or 0 for r in _rows_counted_once(rows)),
            "deposits": sum(r["deposits"] or 0 for r in _rows_counted_once(rows)),
            "live_read": live_read,
            "live_sums": [
                {"currency": c, "spend": s} for c, s in sorted(live_sums.items())
            ] + unknown_sums,
        })

    # ── Одна таблица вместо двух (решение владельца 10.09, acl-356) ────
    # Countries overview сливается в карту: каждая строка несёт книжные
    # тоталы страны (my_totals — те же, что показывал overview), а страны
    # с деньгами в книге, но БЕЗ размещённых аккаунтов, попадают в список
    # «виртуальными» строками — их ноль аккаунтов подсвечивается: деньги
    # идут, а покрытия картой нет.
    book = {
        (c.get("country") or "").strip().casefold(): (c.get("my_totals") or {})
        for c in (report or {}).get("countries", [])
    }
    placed_keys = {(c["country"] or "").strip().casefold() for c in countries}
    for mc in countries:
        mc["book"] = book.get((mc["country"] or "").strip().casefold(), {})
    for c in (report or {}).get("countries", []):
        name = (c.get("country") or "").strip()
        if not name or name.casefold() in placed_keys:
            continue
        # ACL-3512: FTD приходит и после остановки рекламы. Страна без расхода, но с лидами или FTD обязана быть
        # здесь, иначе «Total» расходится с «You vs Others», которая считает все страны отчёта.
        got = c.get("my_totals") or {}
        spent = float(c.get("my_spend") or 0)
        if not (spent or float(got.get("leads") or 0) or float(got.get("deposits") or 0)):
            continue
        countries.append({
            "country": name,
            "key": "",
            "virtual": True,
            "no_spend": not spent,
            "rows": [],
            "spend": 0, "leads": 0, "deposits": 0,
            "live_read": 0, "live_sums": [],
            "book": got,
        })

    # ── acl-357: спенд, привязанный к стране самим кабинетом ──────────────
    #
    # Соседняя колонка «Account read» честно подписана «not country-attributed
    # spend»: она показывает весь спенд привязанных кабинетов по всем странам.
    # Эти числа — про страну: Ads Reporting разбивает спенд кабинета по
    # Country, и 15.09 живое чтение DQ501 показало Chile на аккаунте, где весь
    # вечер запускали кампании на Гватемалу.
    #
    # Страна, которой нет ни в связях, ни в книге, получает свою строку: иначе
    # её деньги не видно нигде, а это ровно тот случай, ради которого разбивка
    # и заводилась.
    by_country: dict[str, list[dict]] = {}
    try:
        from src.analysis_agent import country_split

        if date_from:
            for row in country_split.totals_by_country(date_from, date_to or date_from):
                by_country.setdefault(
                    (row.get("country") or "").strip().casefold(), []
                ).append(row)
    except Exception:  # pragma: no cover — показания не должны ронять страницу
        by_country = {}

    for mc in countries:
        mc["country_read"] = by_country.get((mc["country"] or "").strip().casefold(), [])

    seen_keys = {(mc["country"] or "").strip().casefold() for mc in countries}
    for key, rows in sorted(by_country.items()):
        if key in seen_keys:
            continue
        countries.append({
            "country": rows[0].get("country") or key,
            "key": "",
            "virtual": True,
            "from_reading": True,
            "rows": [],
            "spend": 0, "leads": 0, "deposits": 0,
            "live_read": 0, "live_sums": [],
            "book": {},
            "country_read": rows,
        })
    # Порядок как был у overview: деньги сверху, дальше по алфавиту.
    countries.sort(
        key=lambda mc: (-float((mc.get("book") or {}).get("spend") or 0), (mc["country"] or "").lower())
    )

    # Home «таблица как в Google»: состояние каждого аккаунта и счётчики. Только
    # сохранённые данные (статус кабинета, спенд периода) — ни Meta, ни Multilogin
    # здесь не читаются.
    from src.web import account_state as _astate

    _own_view = {} if compare_only else _own_accounts_view(allowed, df, date_from, date_to, span, only=only)
    _own_label = _own_view.pop("own_label", None)
    # ACL-2653: a profile held by a Facebook lock is shown from its hold (local file, no Meta call).
    _row_holds = _lock_holds(sorted({r["account"] for mc in countries for r in mc.get("rows") or []
                                     if r.get("account")}))
    for mc in countries:
        for r in mc.get("rows") or []:
            r["hold"] = _row_holds.get(r.get("account"))
            r["state"] = _astate.account_state(r)
            r["own"] = _own_label is None or _own_label(r["account"])
        mc["state_counts"] = _astate.state_counts(r["state"] for r in mc.get("rows") or [])
        mc["active"] = mc["state_counts"]["active"] > 0 and not mc.get("virtual")
        # ACL-3526: "Remove country" frees only the accounts that stand in no other country.
        mc["elsewhere"] = sum(len(r.get("countries") or []) > 1 for r in mc.get("rows") or [])
    countries.sort(key=lambda mc: (
        not mc["active"],
        -float(((mc.get("book") or {}).get("spend") or mc.get("spend") or 0)),
        (mc["country"] or "").casefold(),
    ))

    # ACL-1319: Available accounts — только те, с кем есть смысл работать.
    # `all_known` остаётся прежним: из него строятся выпадающие списки
    # привязки, и там нужен каждый аккаунт. Сужается только этот список и его
    # счётчик; правило и его причины — в `available_accounts.py`.
    from src.web import available_accounts as _avail

    # Окно активности меряется по всей книге, не по периоду на экране:
    # «работает ли аккаунт» не должно зависеть от выбранных дат.
    activity = _avail.workbook_activity(df)
    # ACL-3601: only accounts the person added or was assigned; one the statistics alone name is offered under Add.
    if allowed is None:
        added = set(known)
    else:
        own = getattr(allowed, "own", set(allowed))
        added = {grant.account for key, grant in allowed.items() if key in own}
    buckets = _avail.split_available(
        account_links.available_accounts([a for a in all_known if a in added]),
        connected=known,
        placed=[a for a, _v in account_links.all_pairs("country") if _mine(a)],
        activity=activity,
        who=_account_identities(allowed),
    )

    from src.analysis_agent import bi_compare

    activity_sources = {}
    if activity is not None and df is not None and not compare_only:
        window = bi_compare.period_rows(df, activity.window_from, activity.window_to)
        if "Account Alias" in window:
            activity_sources = {
                key: bi_compare.provenance(frame=part)
                for key, part in window.groupby(window["Account Alias"].map(_avail.alias_key))
            }
    connected_keys = {account_links.hidden_key(label) for label in known}

    def _with_assets(rows: list[dict]) -> list[dict]:
        out = []
        for row in rows:
            key = (_avail.workbook_key(row["account"], activity,
                   by_tail=account_links.hidden_key(row["account"]) in connected_keys)
                   if activity is not None else "")
            out.append({**row, "assets": account_links.values_for(row["account"], "asset"),
                        "source_info": activity_sources.get(key, {})})
        return out

    for mc in countries:
        # ACL-1633: заметка страны живёт под каноническим ключом, а не под
        # отображаемым именем («CR» и «Costa Rica» — одна заметка).
        mc["note_key"] = _account_notes.country_key(mc.get("country") or "")

    available = _with_assets(buckets["shown"])

    return {
        "countries": countries,
        **_own_view,
        "accounts_revision": accounts_revision,
        # ACL-3526: Hub не ответил — это не «аккаунтов нет»; страница показывает разное.
        "accounts_unavailable": _opauth.unavailable(allowed),
        "no_accounts": not _opauth.unavailable(allowed) and not all_known and not any(mc.get("rows") for mc in countries),
        "source_info": bi_compare.provenance(frame=period if period is not None else df) if df is not None else report.get("source_info"),
        # ACL-1654: строка Totals под странами.
        "totals": _amap_totals(countries, live),
        # ACL-1656: «Campaign managers» внизу Home.
        "cm_section": _amap_cm_section(report),
        "available": available,
        "available_inactive": _with_assets(buckets["inactive"]),
        "activity_window": (
            {"from": activity.window_from, "to": activity.window_to, "days": _avail.WINDOW_DAYS}
            if activity else None
        ),
        "all_accounts": all_known,
        "dates": dates,
        "live": live,
        "splits": splits,
        # ACL-1620: заметки менеджера по подписи аккаунта; читаются при каждой
        # сборке карты, поэтому переживают обновление отчёта и htmx-перерисовку.
        "notes": _own_notes(allowed),
        "country_notes": _account_notes.load_countries(),
        "fallback": fallback,
        "date_from": date_from,
        "date_to": date_to,
        "span": span,
    }



def _amap_totals(countries: list[dict], live: dict) -> dict:
    """Итог по строкам стран карты (ACL-1654).

    Spend, Leads и FTDs — суммы книжных тоталов стран; CPL, CPA и CR считает
    шаблон по этим суммам (`metric_values`), а не усредняет их по странам.

    `read` — суммарное чтение кабинетов, и считается оно по *различным*
    аккаунтам: один кабинет может быть привязан к нескольким странам, а
    сводка страны показывает весь его спенд, так что сложение по странам
    посчитало бы его дважды. Складывается только когда все прочитанные
    кабинеты в одной валюте (решение владельца 06.10); иначе None — прочерк.
    """
    spend = leads = deposits = 0.0
    for mc in countries:
        bk = mc.get("book") or {}
        spend += float(bk.get("spend") or 0)
        leads += float(bk.get("leads") or 0)
        deposits += float(bk.get("deposits") or 0)
    seen: set[str] = set()
    sums: dict[str, float] = {}
    mixed = False
    read_ok = 0
    for mc in countries:
        for r in mc.get("rows") or []:
            acc = r.get("account")
            if not acc or acc in seen:
                continue
            seen.add(acc)
            lr = (live or {}).get(acc) or {}
            if lr.get("state") != "ok" or lr.get("spend") is None:
                continue
            try:
                amount = float(lr["spend"])
            except (TypeError, ValueError):
                continue
            if not math.isfinite(amount):
                continue
            read_ok += 1
            cur = str(lr.get("currency") or "").strip()
            if not re.fullmatch(r"[A-Za-z]{3}", cur):
                mixed = True  # знак без кода не говорит, какая это валюта
                continue
            sums[cur.upper()] = sums.get(cur.upper(), 0.0) + amount
    read = None
    if sums and not mixed and len(sums) == 1:
        (cur, amount), = sums.items()
        read = {"currency": cur, "spend": amount}
    return {
        "spend": spend, "leads": int(leads), "deposits": int(deposits), "read": read,
        # для подсказки: сколько кабинетов прочитано из скольких и почему «—»
        "read_count": read_ok, "accounts": len(seen), "mixed": bool(mixed or len(sums) > 1),
    }


def _amap_cm_section(report: dict) -> list[dict]:
    """Менеджеры по странам для секции внизу Home (ACL-1656).

    Те же строки, что у CM Comparison в Manage (`cm_comparison`): один источник,
    поэтому две таблицы не разойдутся. Строка страны — сумма *всех* менеджеров
    (решение владельца 06.10: это сравнение, а не «мои числа»), CPL/CPA/CR из
    этих сумм считает шаблон. Текущий менеджер помечен `is_me`.
    """
    out: list[dict] = []
    for c in (report or {}).get("countries", []):
        cms = c.get("cm_comparison") or []
        if not cms:
            continue
        rows = [
            {
                "cm": (r.get("cm") or "").strip() or "(unknown)",
                "is_me": bool(r.get("is_me")),
                "spend": float(r.get("spend") or 0),
                "leads": int(r.get("leads") or 0),
                "deposits": int(r.get("deposits") or 0),
            }
            for r in cms
        ]
        rows.sort(key=lambda r: (not r["is_me"], -r["spend"], r["cm"].lower()))
        out.append({
            "country": c.get("country") or "",
            "spend": sum(r["spend"] for r in rows),
            "leads": sum(r["leads"] for r in rows),
            "deposits": sum(r["deposits"] for r in rows),
            "rows": rows,
        })
    out.sort(key=lambda x: (-x["spend"], x["country"].lower()))
    return out


def _live_spend(date_from: str = "", date_to: str = "") -> dict[str, dict]:
    """Показания спенда, снятые с аккаунтов за тот же период, что на экране."""
    try:
        from src.analysis_agent import account_spend

        if not date_from:
            return {}
        return {
            a: r.to_dict()
            for a, r in account_spend.all_readings(date_from, date_to or date_from).items()
        }
    except Exception:  # pragma: no cover - показания не должны ронять страницу
        return {}



def _live_splits(date_from: str = "", date_to: str = "") -> dict[str, dict]:
    """Пострановые чтения за тот же период, что на экране: аккаунт → чтение."""
    try:
        from src.analysis_agent import country_split

        if not date_from:
            return {}
        return country_split.all_splits(date_from, date_to or date_from)
    except Exception:  # pragma: no cover - показания не должны ронять страницу
        return {}


def _fallback_spend(live: dict) -> dict[str, dict]:
    """Последнее удачное чтение тех, у кого за период на экране его нет (ACL-1271).

    Нет чтения за эти даты — показывается запасное. Неудачное за эти даты —
    решение владельца 22.09: показывать оба, неудачу («failed · retry») и под
    ней запасное, иначе одна неудачная попытка прятала и число, и дерево.
    Идущее чтение — ответ в пути, его не подменяем ничем.
    """
    try:
        from src.analysis_agent import account_spend

        return {
            a: r.to_dict()
            for a, r in account_spend.latest_readings().items()
            if a not in live or (live[a] or {}).get("state") == "failed"
        }
    except Exception:  # pragma: no cover - показания не должны ронять страницу
        return {}


def _country_ftds(country: dict):
    """FTD страны для бокового списка ({'you','all'}) или None; сбой не роняет страницу."""
    try:
        from src.analysis_agent.country_workbench import country_ftd_counts

        return country_ftd_counts(country.get("workbench"))
    except Exception:  # pragma: no cover - счётчик необязателен
        return None


def _home_kpis(report: dict) -> list[dict]:
    """Шесть плиток «Вы / Другие» для Home (ACL-1827); пусто, если считать не из чего."""
    try:
        from src.analysis_agent.country_workbench import home_kpi_tiles, home_you_vs_others

        cmp_ = home_you_vs_others(report.get("countries", []), report.get("my_cm", ""))
        if not cmp_["countries_used"]:
            return []
        return home_kpi_tiles(cmp_, money=lambda value: source_display.money(value, report.get("source_info")))
    except Exception:  # pragma: no cover - плитки не должны ронять отчёт
        return []


def _sidebar_countries(report: dict, amap: dict) -> list[dict]:
    """Страны для бокового списка: сначала те, где идут деньги.

    Порядок по расходу, а не по алфавиту: алфавит ничего не говорит, а список
    из двадцати стран человек читает сверху. Подсвечены те, где страна живая —
    либо на ней есть спенд, либо её завели руками в карте аккаунтов. Второе
    важно само по себе: страну открывают до первого доллара, и до него она
    выглядела бы такой же мёртвой, как закрытая полгода назад.
    """
    placed = {
        (c.get("country") or "").strip().lower()
        for c in (amap or {}).get("countries", [])
    }
    rows = []
    for c in report.get("countries", []):
        name = (c.get("country") or "").strip()
        spend = float(c.get("my_spend") or 0)
        rows.append(
            {
                "c": c,
                "spend": spend,
                "active": spend > 0 or name.lower() in placed,
                "in_map": name.lower() in placed,
                # ACL-1827: счётчик «вы / все» FTD под названием страны.
                "ftds": _country_ftds(c),
            }
        )
    # Сначала живые — по расходу, потом остальные по алфавиту. Страна,
    # открытая вчера и ещё без доллара, стоит выше двадцати мёртвых:
    # именно её сегодня и открывают.
    rows.sort(
        key=lambda r: (not r["active"], -r["spend"], (r["c"].get("country") or "").lower())
    )
    return rows


_HISTORY_ACT_CACHE: dict[str, tuple[float, str]] = {}


def _history_act_note(entry) -> str:
    """ACL-1697: заметка, если кабинет в карте не тот, где профиль работал.

    `mlx_profiles.ad_account_id_for` читает последний кабинет из истории
    браузера профиля (файл, без сети). Расхождение с картой — не ошибка, но
    повод проверить: робот при запуске сверит открытый кабинет и остановится
    на чужом (`wrong_ad_account`). Результат кэшируется на 2 минуты —
    чтение копирует файл истории.
    """
    if not entry:
        return ""
    want = (entry.ad_account_id or "").strip()
    pid = (entry.profile_id or "").strip()
    if not want or not pid:
        return ""
    import time as _time

    now = _time.time()
    hit = _HISTORY_ACT_CACHE.get(pid)
    if hit and now - hit[0] < 120:
        seen = hit[1]
    else:
        try:
            from src.fb_ads_rpa import mlx_profiles

            seen = mlx_profiles.ad_account_id_for(pid) or ""
        except Exception:
            seen = ""
        _HISTORY_ACT_CACHE[pid] = (now, seen)
    digits = lambda v: "".join(ch for ch in str(v) if ch.isdigit())
    if not seen or digits(seen) == digits(want):
        return ""
    return (f"The most visited account in this profile's recent history is {seen}, but the map has {want}. "
            "If its Facebook user has no access to the map's account, the robot will stop "
            "with wrong_ad_account - check the ad account id on the Accounts page.")


def _account_domain_source(label: str, info: dict, targets: dict[str, str] | None) -> tuple[str, str]:
    """ACL-3112: (domain, source) in the order saved -> map/workbook -> the last successful target.

    ``source`` is ``saved``, ``map``, ``history`` or ``""``. Saved and map values still win, so an
    account that already has a domain keeps it."""
    from src.web import account_landings

    saved = account_landings.get_domain(label)
    if saved:
        return saved, "saved"
    mapped = (info.get("domain") or "").strip()
    if mapped:
        return mapped, "map"
    key = _limited_qa.history_account_key(label) if targets else ""
    found = targets.get(key, "") if key else ""
    return (found, "history") if found else ("", "")


def _lqa_last_targets() -> dict[str, str]:
    """ACL-3112: the history fallback, read once per preflight build; a failure only drops it (R1)."""
    try:
        return _limited_qa.last_targets()
    except Exception:  # noqa: BLE001 — last_targets never raises; this guards a replaced or broken import
        _lqa_log.warning("ACL-3112: the target-domain history is unavailable", exc_info=True)
        return {}


def _build_account_preflight(account_labels: list[str]) -> dict[str, dict]:
    """Return preflight info per account:
    {acc_label: {link, link_status, missing_map_fields: [str], has_map_entry}}
    """
    from src.upload_agent.build_upload_excel import get_account_info

    ref = _get_upload_ref_cached()
    map_path = get_ad_account_map_path()
    allowed = _builder_access.picker()
    account_map = load_ad_account_map(map_path) if os.path.isfile(map_path) else {}
    account_map = _opauth.scoped_projection(account_map, allowed)
    if allowed is not None:
        account_labels = [label for label in account_labels if _opauth.account_key(label) in allowed]

    result: dict[str, dict] = {}
    targets = _lqa_last_targets() if account_labels else {}
    for label in account_labels:
        info = get_account_info(ref, label, account_map=account_map)
        link = (info.get("link") or "").strip()
        excel_act_id = (info.get("ad_account_id") or "").strip()
        link_status = classify_link(link)

        # Account map completeness
        entry = resolve_account_entry(account_map, label)
        missing: list[str] = []
        prefill: dict[str, str] = {}  # pre-populate inputs from Excel values

        if not entry:
            missing = ["ad_account_id", "profile_id"]
        else:
            if not (entry.ad_account_id or "").strip():
                missing.append("ad_account_id")
            if not (entry.profile_id or "").strip():
                missing.append("profile_id")

        # page_name is optional (used only by the visual ad preview, not the
        # real publish flow) — tracked separately so a missing value doesn't
        # trip the "⚠ missing: ..." header badge that signals a broken account.
        page_name = (entry.page_name if entry else "") or ""

        # Pre-fill ad_account_id from Excel if it's missing from the map
        if "ad_account_id" in missing and excel_act_id:
            prefill["ad_account_id"] = excel_act_id

        grant = allowed[_opauth.account_key(label)] if allowed is not None else None
        revision = grant.assignment if grant and grant.owner != grant.actor else ""
        if revision:
            from src.web import account_landings
            domain = account_landings.get_domain("web:" + revision)
            domain_source = "saved" if domain else ""
        else:
            domain, domain_source = _account_domain_source(label, info, targets)
        # ACL-3225: the map row's own link per country ({country_key: url}); the template picks its block's one.
        links = dict(getattr(entry, "tracking_links", None) or {}) if entry else {}
        links_status = {key: classify_link(url) for key, url in links.items()}
        # D7 (§7a.12): the account-level state counts a country link, or an account saved only per
        # country would show "Needs setup" for good.
        account_link_status = link_status
        if link_status != "tracking" and "tracking" in links_status.values():
            link_status = "tracking"
        result[label] = {
            "workspace_revision": revision,
            "link": link,
            "link_status": link_status,
            "account_link_status": account_link_status,  # the legacy link's own status (a block falls back to it)
            "links": links,
            "links_status": links_status,
            # review S1: the per-country cell exists but cannot be read; the block warns (it uses the account link)
            "links_unreadable": bool(getattr(entry, "tracking_links_unreadable", False)) if entry else False,
            "missing_map_fields": missing,
            "has_map_entry": entry is not None,
            "prefill": prefill,
            "page_name": page_name,
            "ad_account_note": _history_act_note(entry),
            # Корневой домен аккаунта (карта машины, затем таблица Accounts): подставляется в Generate.
            # ACL-3112: then the account's last successful Limited_QA target; the source names which.
            "domain": domain,
            "domain_source": domain_source,
            # ACL-3075: the same account under two names whose rows disagree — shown, not settled.
            "alias_conflict": alias_conflict(account_map, label),
        }
    return result


def _sync_team_library_in_background(*kinds: str) -> None:
    """Обновить копии общей библиотеки в своих потоках — событие, не таймер.

    ACL-1380: отрисовка читает копию на машине, обновление идёт рядом: свежие
    правки коллег видны со следующего показа. ACL-2668 (решение владельца
    17.11): обновление только по событиям — загрузка страницы и её Refresh,
    открытие выбора в билдере; 15-секундного порога больше нет, каждое событие
    идёт в GitHub. Пока прошлое обновление вида ещё ждёт ответа, второе не
    запускается.
    """
    from src.analysis_agent import team_library as tl

    for kind in kinds or _LIBRARY_SYNC_KINDS:
        try:
            tl.pull_in_background(kind, _library_puller(kind))
        except Exception:
            pass


#: Kinds refreshed on page load. ACL-3115: saved text sets are read only when the picker opens.
_LIBRARY_SYNC_KINDS = ("targets", "ad_texts", "form_templates")


def _library_puller(kind: str):
    """The registry's own pull for `kind`; an unknown kind fails at once (ACL-3115),
    never silently falling through to another registry."""
    if kind not in ("targets", "ad_texts", "form_templates", "ad_text_sets"):
        raise ValueError(f"unknown team library kind: {kind!r}")

    def run() -> None:
        # Импорт реестра подписывает его копию на свежие данные (on_update).
        if kind == "targets":
            from src.analysis_agent import targeting_registry as reg
        elif kind == "ad_texts":
            from src.analysis_agent import ad_text_registry as reg
        elif kind == "ad_text_sets":
            from src.analysis_agent import ad_text_sets as reg
        else:
            from src.fb_api import form_templates as reg
        reg.pull(force=True)
    return run


def _load_sheet_targets() -> list[dict]:
    """The team targeting library from the machine's read copy (no network)."""
    from src.analysis_agent import targeting_registry as tr
    # Страница (и её Refresh) и /api/ref-data строят билдер: всё, что в нём
    # выбирается из библиотеки, обновляется рядом, не задерживая ответ.
    _sync_team_library_in_background()
    return [{"code": t.name, "label": t.name, "fb_interest": t.rpa_interests()}
            for t in tr.all_targets()]


def _targets_ready() -> bool:
    """False: the shared library has never been read here, so an absent target proves nothing yet."""
    from src.analysis_agent import team_library as tl
    return not tl.configured() or bool(tl.status("targets").get("synced_at"))


def _load_ref_options() -> dict:
    ready = _targets_ready()        # asked before the list: a sync that ends in between only costs one extra read
    return {**_read_ref_options(), "targetings_ready": ready}


def _read_ref_options() -> dict:
    """Load Upload FB.xlsx and return structured options for campaign builder dropdowns.

    Result is cached by file mtime to avoid slow xlsx re-reads on every request.
    Targetings come only from the Target library: the build resolves a target through
    `targeting_registry.resolve_interests`, so anything else would be dropped there.
    """
    global _ref_opts_cache, _ref_opts_mtime
    excel_path = get_upload_fb_excel_path()
    library = _load_sheet_targets()
    empty: dict = {"ad_copies": [], "image_files": [], "video_files": [], "targetings": []}
    if not os.path.isfile(excel_path):
        result = {**empty, "targetings": library}
        return result
    try:
        mtime = os.path.getmtime(excel_path)
    except OSError:
        return {**empty, "targetings": library}
    if _ref_opts_cache is not None and mtime == _ref_opts_mtime:
        return {**_ref_opts_cache, "targetings": library}
    try:
        ref = load_reference_data(excel_path)
    except Exception:
        return {**empty, "targetings": library}
    ad_copies = sorted(ref.get("ad_copy") or {})
    # Списки файлов из книги здесь больше не собираются: билдер ищет креативы
    # в `/api/creatives`, который рекурсивно обходит папку, и экселевские
    # `image_files`/`video_files` не читал никто. Ключи остаются пустыми
    # списками — их формат входит в ответ, и убирать его отдельным решением.
    image_files: list = []
    video_files: list = []
    result = {
        "ad_copies": ad_copies,
        "image_files": image_files,
        "video_files": video_files,
        "targetings": library,
    }
    _ref_opts_cache = result
    _ref_opts_mtime = mtime
    return result


def _builder_buyer_scope() -> dict:
    """{name, suffix}: чьи черновики у страницы и как называть её ключи localStorage.

    Суффикс пустой у байера по умолчанию: его ключи остаются прежними, и
    существующие черновики в браузере не теряются."""
    from src.web import builder_drafts as _bd
    from src.web.buyer import get_selected_cm

    name = (get_selected_cm() or "").strip()
    suffix = _bd._suffix(name)
    from config import signed_in

    # ACL-3603: another person's page never shares browser drafts with this one, and cannot save into their files.
    person = signed_in.tag()
    return {"name": name, "suffix": suffix + (f".{person}" if person else ""), **({"person": person} if person else {})}


def _page_of_somebody_else(person: object) -> "JSONResponse | None":
    from config import signed_in

    if signed_in.tag() == (person if isinstance(person, str) else ""):
        return None
    return JSONResponse({"ok": False, "error": "Another person is signed in now, so nothing was saved. Reload the page."},
                        status_code=409, headers={"X-ACL-Person-Changed": "1"})


def _page_person() -> str:
    from config import signed_in

    return signed_in.tag()


templates.env.globals["page_person"] = _page_person


def _drop_other_buyers_builder_rows(report: dict) -> None:
    """ACL-2780: в билдере только аккаунты выбранного байера.

    Строки из отчёта (`open_recs`, `account_rows`) могут принадлежать другому
    байеру той же машины: убираем их из этой отрисовки (отчёт уже скопирован).
    ACL-3601: на Desktop остаются только аккаунты из списка Accounts (`_own_desktop_accounts`): тот, кого знают лишь
    общий лист или статистика, предлагается в Add."""
    from src.web import account_buyer as _ab
    from src.web.buyer import get_selected_cm

    allowed = _opauth.picker_grants()
    if allowed is not None:
        home = _builder_access.Home(allowed)      # ACL-3514: один раз на отрисовку, не на каждую страну
        for country in report.get("countries", []):
            recs = country.get("open_recs")
            if isinstance(recs, dict):
                country["open_recs"] = {k: v for k, v in recs.items()
                                        if _opauth.account_key(k) in allowed
                                        and not home.off(k, country.get("country", ""))}
            rows = country.get("account_rows")
            if isinstance(rows, list):
                country["account_rows"] = [r for r in rows if isinstance(r, dict) and _opauth.account_key(r.get("account_label") or r.get("account") or "") in allowed]
        _builder_access.add_to_builder(report, _country_code, home)
        return
    selected = (get_selected_cm() or "").strip()
    tag_map = _ab.tags()
    own = _own_desktop_accounts()
    for country in report.get("countries", []):
        recs = country.get("open_recs")
        if isinstance(recs, dict):
            country["open_recs"] = {k: v for k, v in recs.items() if _ab.is_visible(k, selected, tag_map) and own(k)}
        rows = country.get("account_rows")
        if isinstance(rows, list):
            country["account_rows"] = [
                r for r in rows
                if not isinstance(r, dict)
                or (_ab.is_visible(r.get("account_label") or r.get("account") or "", selected, tag_map)
                    and own(r.get("account_label") or r.get("account") or ""))]


def _own_desktop_accounts():
    """ACL-3601: is this account in the person's list on Desktop: connected here or put into a country, not removed."""
    from src.web import account_links, user_accounts

    path = get_ad_account_map_path()
    entries = load_ad_account_map(path) if os.path.isfile(path) else {}
    who = _account_identities(None)
    linked = {who(account) for account, _country in account_links.all_pairs("country")}
    removed = user_accounts.removed_keys()

    def own(label: str) -> bool:
        if user_accounts.is_removed(label, removed) \
                or user_accounts.is_removed(map_name_for(entries, label) or label, removed):
            return False
        return resolve_account_entry(entries, label) is not None or who(label) in linked
    return own


def _drop_builder_hidden_rows(report: dict) -> int:
    """ACL-3178: accounts the buyer removed from the Builder of a country leave its `open_recs`.

    Only the Builder list: the country overview (`account_rows`), the account map and
    the Accounts tab keep the account. Called after `_add_linked_accounts_to_builder`
    on both Builder render paths (page and `/builder-panel`), on the report copy.
    An unreadable list hides nothing."""
    from src.web import builder_hidden
    from src.web.buyer import get_selected_cm

    try:
        hidden = builder_hidden.load(get_selected_cm())
        if not hidden:
            return 0
        filtered = []
        for country in report.get("countries", []):
            name = (country.get("country") or "").strip()
            recs = country.get("open_recs")
            if not name or not isinstance(recs, dict):
                continue
            filtered.append((country, {k: v for k, v in recs.items()
                                       if not builder_hidden.is_hidden(None, name, k, hidden)}))
    except Exception:  # noqa: BLE001 - a broken view setting must not take the Builder down
        logging.getLogger(__name__).exception("ACL-3178: builder hidden list not applied; showing every account")
        return 0
    dropped = 0
    for country, keep in filtered:
        dropped += len(country["open_recs"]) - len(keep)
        country["open_recs"] = keep
    return dropped


def _builder_dedupe_key(label) -> str:
    """ACL-3075: one builder card per account per country — names equal by an explicit
    rule (`FacebookMKTOBFM034` = `KLD_BFM_034`) are one account; other names by case only."""
    from src.analysis_agent.account_names import account_key, rule_split

    return account_key(label) if rule_split(label) else str(label).casefold()


def _add_linked_accounts_to_builder(report: dict) -> int:
    """Аккаунт, привязанный к стране на дешборде, виден и в её билдере.

    Список аккаунтов для билдера строился из книги статистики — то есть из
    того, что попало в отчёт. Аккаунт, подключённый здесь и в книге
    отсутствующий, в билдере не появлялся вовсе: в карте страны он есть, со
    спендом, статусом и кнопкой Read, а собрать на нём кампанию негде. Ровно
    этот случай — новый тестовый аккаунт, которого в рабочей книге и не должно
    быть.

    Билдер отвечает на «что запускаем», а не на «что попало в отчёт», поэтому
    источник тут — связи аккаунтов со странами. Они же давно умеют держать один
    аккаунт в нескольких странах; до сих пор этим нельзя было пользоваться,
    потому что в билдере аккаунт был виден только там, где его знает книга.

    Рекомендаций у добавленных нет и быть не может: их считают по числам,
    которых нет. Пустой список — это и значит «карточек нет, собирайте вручную»,
    и билдер такую страницу уже умеет показывать.
    """
    from src.web import account_links

    allowed = _opauth.picker_grants()
    if allowed is None:
        account_links.seed_from_account_map()
    from src.web import account_buyer as _ab

    _tags = _ab.tags()
    by_key: dict[str, list[str]] = {}
    for stored in account_links.all_values("country"):
        by_key.setdefault(stored.casefold(), []).extend(
            a for a in account_links.accounts_for("country", stored)
            if (_ab.is_visible(a, tag_map=_tags) if allowed is None else _opauth.account_key(a) in allowed)
        )

    # A newly linked country can have no statistics at all, including no report
    # section. Give it the same empty sections the dashboard already renders.
    countries = report.setdefault("countries", [])
    known = {key for c in countries for key in
             {(c.get("country") or "").casefold(), _country_code(c.get("country") or "").casefold()}}
    for stored in account_links.all_values("country"):
        if stored.casefold() in known or _country_code(stored).casefold() in known:
            continue
        name = (next((n.title() for n, code in _COUNTRY_CODES.items() if code == stored.upper()), stored)
                if len(stored) == 2 else stored)
        countries.append({"country": name, "cm_comparison": [], "account_rows": [],
                          "asset_summary": [], "asset_variants": [], "variants": [],
                          "top_combos": [], "targeting": [], "creatives": [],
                          "trend": {"has_date": False}, "close_recs": {}, "open_recs": {}})
        known.update({name.casefold(), _country_code(name).casefold()})

    added = 0
    for country in report.get("countries", []):
        name = (country.get("country") or "").strip()
        if not name:
            continue
        recs = country.setdefault("open_recs", {})
        seen = {_builder_dedupe_key(k) for k in recs}
        # Страна в связях записана так, как её назвали при подключении — то
        # полным именем, то кодом. Смотрим оба написания, иначе привязка к «SA»
        # не найдёт «Saudi Arabia», и аккаунт снова пропадёт.
        for key in {name.casefold(), _country_code(name).casefold()}:
            for label in by_key.get(key, []):
                if label and _builder_dedupe_key(label) not in seen:
                    recs[label] = []
                    seen.add(_builder_dedupe_key(label))
                    added += 1
    return added


def _aggregate_key_to_query(key: Dict[str, Any]) -> str:
    """Render an aggregate_key dict as a URL query string for HTMX hx-get."""
    return urlencode({k: ("" if v is None else str(v)) for k, v in key.items()})


def _anchor_slug(text: str) -> str:
    """URL-safe slug for in-page anchors (e.g. 'Mexico' -> 'mexico')."""
    slug = re.sub(r"[^a-z0-9]+", "-", str(text or "").strip().lower())
    return slug.strip("-") or "unknown"


# Expose helpers to Jinja2 via custom filters
from urllib.parse import quote as _url_quote

templates.env.filters["agg_qs"] = _aggregate_key_to_query
templates.env.filters["anchor_slug"] = _anchor_slug


# Флаги стран (ACL-2622). Файлы лежат в static/flags/<iso2>.svg (flag-icons, MIT);
# строка без файла просто остаётся без флага — страница от этого не ломается.
_FLAGS_DIR = Path(__file__).parent / "static" / "flags"


def _flag_code_map() -> dict[str, str]:
    """{имя страны в нижнем регистре: iso2} только для стран, у которых есть файл флага."""
    have = {p.stem for p in _FLAGS_DIR.glob("*.svg")} if _FLAGS_DIR.is_dir() else set()
    out = {name: code.lower() for name, code in _COUNTRY_CODES.items() if code.lower() in have}
    out.update({code: code for code in have if len(code) == 2})
    return out


_FLAG_CODES = _flag_code_map()


def _flag_code(name: object) -> str:
    """'Kuwait' / 'KW' / 'kw' -> 'kw'; неизвестное или без файла -> ''."""
    return _FLAG_CODES.get(str(name or "").strip().lower(), "")


templates.env.filters["flag_code"] = _flag_code


def _ct_own_accounts(amap, role: str = ""):
    """ACL-3627: the accounts of the map for the Company traffic feed.

    ACL-3636: and who the person is, so that the feed shows them before the traffic is read."""
    from src.web import company_traffic
    from src.web.buyer import viewer_cm

    out = company_traffic.own_accounts(amap)
    me = viewer_cm()                    # the person, not the buyer picked in the header
    out["me"] = {"key": me.strip().casefold(), "name": me} if me else None
    out["lead"] = role == "team_lead"
    for row in out["items"] + out.get("countries", []):
        row["slug"] = _anchor_slug(row["country"])     # ACL-3636: the id of the country's Builder block and Manage
    return out


templates.env.filters["ct_own_accounts"] = _ct_own_accounts
templates.env.globals["flag_codes"] = _FLAG_CODES


def _campaign_table_api() -> bool:
    """ACL-2063: saved structure is available regardless of the read backend.

    This retained template predicate selects the view only. Real reads and
    commands continue to enforce their API-backend/loopback guards.
    """
    return True


templates.env.globals["campaign_table_api"] = _campaign_table_api


def _web_storage_ns() -> str:
    """ACL-3217: localStorage key prefix of this web-mode employee (a hash, never the email); empty on the desktop."""
    from src.web.web_child import user_namespace

    return user_namespace()


templates.env.globals["web_storage_ns"] = _web_storage_ns
from src.web import source_display
templates.env.filters["fmt_usd"] = source_display.source_money
templates.env.filters["fmt_currency"] = fmt_currency
templates.env.filters["fmt_summary_amount"] = fmt_summary_amount
# ACL-1652: шесть метрик одним кодом. Макросы `_metrics.html` берут отсюда и
# заголовки, и ячейки — таблицы не могут разойтись друг с другом.
templates.env.globals["source_comparison_cell"] = source_display.comparison_cell
templates.env.globals["source_comparison_info"] = source_display.comparison_info
templates.env.globals["metric_values"] = source_display.metric_values
# ACL-110: «было X и изменение» под значением, когда включено сравнение периодов.
templates.env.globals["metric_compare"] = source_display.metric_compare
templates.env.globals["value_compare"] = source_display.value_compare
templates.env.globals["compare_state"] = period_compare.state_for
# Owner, 2026-10-07: the "Copy for group" button and its hint under a red account
# status are hidden for now. True brings them back (template: _account_map_country.html).
SHOW_COPY_FOR_GROUP = False
templates.env.globals["SHOW_COPY_FOR_GROUP"] = SHOW_COPY_FOR_GROUP
# ACL-3019: the sidebar shows LP duplication only while its config (DEV or PROD, ACL-3189) is complete.
from src.web import builder_access as _builder_access
templates.env.globals["shared_builder_enabled"] = _builder_access.enabled
templates.env.globals["builder_country_codes"] = _COUNTRY_CODES


def _account_identities(allowed):
    """ACL-3526: which names are one account: by the person's scope in Web, by this machine's map on Desktop."""
    from src.web.available_accounts import identities

    if allowed is not None:
        return identities(allowed)
    path = get_ad_account_map_path()
    entries = load_ad_account_map(path) if os.path.isfile(path) else {}
    return identities({_opauth.account_key(name): {"ad_account_id": entry.ad_account_id, "profile_id": entry.profile_id}
                       for name, entry in entries.items()})


#: ACL-3526: the Hub did not answer. Never answer with an empty list instead: a client would take it for the truth.
ACCOUNTS_UNAVAILABLE = "Accounts can't be loaded, try again."


def _web_role(request=None) -> str:
    """ACL-3526: whose view the page is. "" on Desktop; in Web the role the gateway set, an unknown one counts as buyer.

    Display only: what a person may do is decided by the server checks, not by this value
    (`/multilogin-signin` also reads it, behind the guard that already refused an unknown role, ACL-3600).
    """
    if not _web_child.is_web_child():
        return ""
    headers = getattr(request, "headers", None) if isinstance(request, Request) else None
    role = str((headers or {}).get("x-acl-web-role") or "").strip().lower()
    return role if role in {"admin", "team_lead"} else "buyer"


def _place_countries(countries=()) -> dict[str, list[list[str]]]:
    """ACL-3526: [value to send, name to show] for "Put in country" in Available accounts.

    A country on Home goes under its stored key ("CL" shown as "Chile"), once even if it is stored in two spellings;
    the other known countries follow under one name each.
    """
    home: dict[str, list[str]] = {}
    for mc in countries or []:
        if mc.get("key") and not mc.get("virtual"):
            home.setdefault(country_key(mc["key"]), [mc["key"], mc.get("country") or mc["key"]])
    names: dict[str, str] = {}
    for name, code in _COUNTRY_CODES.items():
        if code not in home:
            names.setdefault(code, name.title().replace(" And ", " and "))
    return {"home": list(home.values()), "all": [[name, name] for name in sorted(names.values())]}


templates.env.globals["web_role"] = _web_role
templates.env.globals["place_countries"] = _place_countries
templates.env.globals["limited_qa_web"] = lambda: _lqa_scope.web_child.is_web_child()
templates.env.globals["limited_qa_enabled"] = lambda: _limited_qa.availability()["enabled"]
# ACL-3177: the Keitaro link block follows Keitaro's own config, never LP duplication's.
templates.env.globals["keitaro_enabled"] = lambda: _keitaro.is_configured()
templates.env.globals["METRIC_HEADERS"] = metric_columns.METRIC_HEADERS
templates.env.globals["HOME_ACCOUNT_HEADERS"] = metric_columns.HOME_ACCOUNT_HEADERS
templates.env.filters["urlencode"] = lambda s: _url_quote(str(s), safe="")
templates.env.filters["creative_type"] = lambda name: parse_creative_from_ad_title(name)[0]
templates.env.filters["creative_id"] = lambda name: parse_creative_from_ad_title(name)[1]


def _geo_language(country_name: str) -> str:
    """Язык аудитории по стране — умолчание поля в билдере.

    Правило берётся у того же кода, что применяет его при заливке, а не
    переписывается в шаблоне: два списка стран разошлись бы, и разошлись бы
    молча — на экране стояло бы одно, в Ads Manager набралось другое.

    Пусто — законный ответ для стран вне GCC и LatAm: угадывать за человека
    язык мы не будем, поле останется пустым и подсвеченным.
    """
    try:
        from src.fb_ads_rpa.enrich_draft import _geo_language_for_country

        return _geo_language_for_country(_country_code(country_name))
    except Exception:
        return ""


templates.env.filters["geo_language"] = _geo_language
# ACL-3225: the country key of a builder block (the browser compares it, never country names)
templates.env.filters["country_key"] = _limited_qa.country_key

# Drill fragment column counts per section — keep in sync with report.html
# table headers. The detail <td colspan> must match the parent table's
# column count or the layout breaks.
_NCOLS_BY_SECTION = {
    # ACL-1652: шесть метрик в каждой таблице, поэтому и числа новые.
    "cm_comparison": 10,  # CM, Spend, Leads, FTDs, CPL, CPA, CR, Net, ROI, (drill col)
    "trend": 10,          # offer, device, interest, creative, six metrics
    "top_combos": 7,      # combo, six metrics
    "targeting": 7,       # target, six metrics
    "creatives": 8,       # creative, text, six metrics
    "optimization": 8,    # adset, six metrics, reason
}

app = FastAPI(title="Adopy Campaign Manager")


@app.exception_handler(_lqa_scope.ScopeDenied)
async def _limited_qa_scope_error(request: Request, exc: _lqa_scope.ScopeDenied) -> JSONResponse:
    return JSONResponse({"error": exc.detail}, status_code=exc.status_code)


BUSY_DATA_MESSAGE = "ACL data is busy right now. Try again in a moment."


def _is_busy(exc: Exception) -> bool:
    """Занятый файл, а не другая причина. Маршрут со своим `except` отдаёт такое общему ответу."""
    return isinstance(exc, BusyFileError) or (isinstance(exc, PendingSaveError)
                                              and isinstance(exc.__cause__, PermissionError))


#: Куски страницы: их ответ встаёт в HTML, а не разбирается как JSON.
_BUSY_HTML_PATHS = ("/builder-panel", "/account-map/available")


@app.exception_handler(BusyFileError)
@app.exception_handler(PendingSaveError)
async def _busy_data(request: Request, exc: Exception):
    """ACL-3752: файл аккаунтов так и остался занят - короткий ответ вместо голой 500."""
    if not _is_busy(exc):
        raise exc                   # очередь не записалась по другой причине: это не «занято»
    if request.url.path in _BUSY_HTML_PATHS:
        return HTMLResponse(f'<p class="empty-hint">{BUSY_DATA_MESSAGE}</p>', status_code=503)
    if request.method == "GET" and "text/html" in request.headers.get("accept", ""):
        return HTMLResponse(f'<!doctype html><meta charset="utf-8"><title>ACL</title><p>{BUSY_DATA_MESSAGE}</p>',
                            status_code=503)
    return JSONResponse({"ok": False, "error": BUSY_DATA_MESSAGE, "code": "busy"}, status_code=503)


# Предел тела проверяется до чтения (ACL-1356, аудит S04). Прослойка
# добавлена раньше local_dashboard_boundary, значит, стоит внутри неё:
# отказ 413 тоже получает защитные заголовки.
app.add_middleware(RequestBodyLimit, default_max_body=DEFAULT_MAX_BODY, route_max_body=ROUTE_MAX_BODY)
# SafeStaticFiles не пускает UNC, буквы дисков и абсолютные пути к файловой
# системе (CVE-2026-48818: исходящий SMB/NTLM на Windows).
app.mount("/static", SafeStaticFiles(directory=str(_STATIC_DIR)), name="static")


#: ``_limited_qa_public``'s default: the configured environment is read on the way out.
_LQA_ENV_UNREAD = object()


def _lqa_check_environment() -> str | None:
    """ACL-3102 review F1: the environment whose requests this machine checks; None when LP duplication is off."""
    state = _limited_qa.availability()
    return state["environment"] if state["enabled"] else None


def _limited_qa_public(record: dict, environment: Any = _LQA_ENV_UNREAD) -> dict:
    """Browser-safe view: no webhook token, idempotency key, or replay payload.

    ``environment`` is the configured one (None: unreadable config), when the caller already read it."""
    hidden = {"payload", "idempotency_key", "token", "web_binding"}
    try:
        if environment is _LQA_ENV_UNREAD:
            environment = _lqa_check_environment()
        record = _lqa_landing_view(record, environment)
    except Exception:  # noqa: BLE001 — ACL-3102: a bad stored check never breaks the list, status or Keitaro routes
        _lqa_log.exception("Limited_QA %s: the landing check could not be shown", record.get("request_id"))
        record = {**record, "landing_check": {"state": "error", "checked_at": None, "attempts": 0, "auto": False,
                                             "next_at": None, "results": []}}
    # ACL-3100: the Jira link is checked again on the way out (rows saved before the check).
    public = {key: value for key, value in _limited_qa.public_jira(record).items() if key not in hidden}
    # ACL-3225: the browser compares this string, never country names
    public["country_key"] = _limited_qa.country_key(record.get("country"))
    return public


# ── ACL-3102: does the landing n8n reports as done really open? ──
#
# Checked only for finished (succeeded/mixed) requests with result URLs, in its own two-thread pool, never
# in the event loop: the status route starts a check when one is due and answers at once ("checking"); the
# next poll reads the saved result. One check per request at a time, at most one start per 30 s (kept in
# memory too, so a failed save keeps the throttle), automatic for 30 min after ACL first saw the request
# ready, then only from "Check again". ``ACL_LQA_LANDING_CHECK=0`` turns it off (tests default to off).
_LQA_LANDING_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="acl-lqa-landing")
_LQA_LANDING_LOCK = threading.Lock()
_lqa_landing_inflight: dict[str, Any] = {}
_lqa_landing_started: dict[str, datetime] = {}
_lqa_landing_last: dict[str, datetime] = {}
#: a result the history could not take (disk, lock): shown from memory until a newer one is saved
_lqa_landing_unsaved: dict[str, dict] = {}
#: a check still running this long after it started is shown as timed out (its thread cannot be stopped)
_LQA_LANDING_STALE_S = _landing_check.BUDGET_S + 15
_LQA_LANDING_REASONS = frozenset({"unsafe_url", "outside_domain", "dns", "timeout", "network", "internal", "ssl",
                                  "redirect_elsewhere", "redirect_unsafe", "too_many_redirects", "bad_redirect"})


def _lqa_now() -> datetime:
    return datetime.now(timezone.utc)


def _lqa_landing_on() -> bool:
    from src.web import web_child
    return not web_child.is_web_child() and os.environ.get("ACL_LQA_LANDING_CHECK", "1").strip() != "0"


def _lqa_landing_result(value: Any) -> dict | None:
    """One stored per-URL result, re-checked on the way out (the history file is not trusted)."""
    if not isinstance(value, dict) or value.get("state") not in _landing_check.STATES:
        return None
    status = value.get("http_status")
    host = value.get("location_host")
    cdn = value.get("cdn") if isinstance(value.get("cdn"), dict) else {}
    cache_status = cdn.get("cache_status")
    age = cdn.get("age")
    return {
        "url": value.get("url") if isinstance(value.get("url"), str) and len(value["url"]) <= 2048 else None,
        "state": value["state"],
        "http_status": status if isinstance(status, int) and not isinstance(status, bool) and 100 <= status <= 599 else None,
        "reason": value["reason"] if isinstance(value.get("reason"), str) and value["reason"] in _LQA_LANDING_REASONS else None,
        "location_host": host if isinstance(host, str) and _landing_check._HOST_RE.fullmatch(host) else None,
        "cdn": {"cache_status": cache_status if isinstance(cache_status, str)
                and _landing_check._CACHE_STATUS_RE.fullmatch(cache_status) else None,
                "age": age if isinstance(age, int) and not isinstance(age, bool) and 0 <= age <= 10 ** 7 else None},
    }


def _lqa_landing_view(record: dict, environment: str | None) -> dict:
    """The public ``landing_check`` of a finished request: what was found, and whether the page should poll.

    ACL-3102 review F1: a request of the other environment (or any request while the configuration cannot be
    read) is never checked here — the status route returns before a check starts — so it carries no
    ``landing_check`` at all: no "checking", no 30 s polling, no "Check again" that would be refused."""
    if not _lqa_landing_on() or environment is None or _limited_qa.row_environment(record) != environment:
        return {key: value for key, value in record.items() if key != "landing_check"}
    if not _landing_check.ready(record):
        return record
    rid = record.get("request_id")
    now = _lqa_now()
    stored = record.get("landing_check") if isinstance(record.get("landing_check"), dict) else {}
    unsaved = _lqa_landing_unsaved.get(rid)
    if unsaved and str(unsaved.get("checked_at") or "") > str(stored.get("checked_at") or ""):
        stored = unsaved
        record = {**record, "landing_check": unsaved}
    state = stored.get("state")
    auto = _landing_check.auto(record, now)
    started = _lqa_landing_started.get(rid)
    if rid in _lqa_landing_inflight and started and (now - started).total_seconds() > _LQA_LANDING_STALE_S:
        # the thread is stuck past its budget: say so instead of "checking" forever (B3: no second check meanwhile)
        state, auto = "error", False
        stored = {**stored, "results": [{"url": None, "state": "error", "reason": "timeout"}]}
    elif rid in _lqa_landing_inflight:
        state = "checking"
    elif not stored:
        state = "checking" if auto else "not_checked"
    elif state not in _landing_check.STATES:
        state = "error"
    attempts = stored.get("attempts")
    results = stored.get("results") if isinstance(stored.get("results"), list) else []
    view = {
        "state": state,
        "checked_at": stored.get("checked_at") if isinstance(stored.get("checked_at"), str) else None,
        "attempts": attempts if isinstance(attempts, int) and not isinstance(attempts, bool) and attempts >= 0 else 0,
        "results": [r for r in (_lqa_landing_result(item) for item in results[:_landing_check.MAX_URLS]) if r],
        "auto": auto,
        "next_at": _landing_check.next_at(record, now, last_attempt=_lqa_landing_last.get(rid)),
    }
    return {**record, "landing_check": view}


def _lqa_landing_run_for(person: str, *args) -> None:
    """ACL-3603: the result goes to the history of the person whose request it is, whoever is signed in by then."""
    from config import signed_in

    with signed_in.person_scope(person):
        _lqa_landing_run(*args)


def _lqa_landing_run(rid: str, urls: list, domain: Any) -> None:
    try:
        results = _landing_check.check_urls(urls, domain)
        check = {"state": _landing_check.aggregate(results), "results": results}
    except Exception:  # noqa: BLE001 — check_urls never raises; a bug here must not break anything else
        _lqa_log.exception("Limited_QA %s: landing check failed", rid)
        check = {"state": "error", "reason": "internal", "results": []}
    check["checked_at"] = _lqa_now().isoformat()
    _lqa_log.info("Limited_QA %s: landing check %s %s", rid, check["state"],
                  [(r.get("http_status"), r.get("reason")) for r in check["results"]])
    try:
        saved = _limited_qa.save_landing_check(rid, check)
    except Exception:  # noqa: BLE001 — the in-memory throttle still holds; the result is shown from memory
        _lqa_log.exception("Limited_QA %s: the landing check could not be saved", rid)
        _lqa_landing_unsaved[rid] = check
        return
    if saved is None:
        _lqa_log.warning("Limited_QA %s: the landing check was not saved (the request left the history)", rid)
        return
    _lqa_landing_unsaved.pop(rid, None)


def _lqa_landing_done(rid: str, future: Any) -> None:
    with _LQA_LANDING_LOCK:
        if _lqa_landing_inflight.get(rid) is future:
            del _lqa_landing_inflight[rid]
            _lqa_landing_started.pop(rid, None)
    if not future.cancelled() and future.exception() is not None:
        _lqa_log.error("Limited_QA %s: the landing check thread failed", rid, exc_info=future.exception())


def _lqa_landing_start_safely(record: dict) -> None:
    """The status route's call: a failure to start a check is logged and never fails the route."""
    try:
        _lqa_landing_start(record)
    except Exception:  # noqa: BLE001 — e.g. the pool is shut down; the request is still shown
        _lqa_log.exception("Limited_QA %s: the landing check could not be started", record.get("request_id"))


def _lqa_landing_start(record: dict, *, manual: bool = False) -> bool:
    """Start a check when one is due; never waits for it. True when one is running for this request."""
    if not _lqa_landing_on() or not _landing_check.ready(record):
        return False
    from config import signed_in as _signed_in

    rid = record["request_id"]
    now = _lqa_now()
    with _LQA_LANDING_LOCK:
        if rid in _lqa_landing_inflight:
            return True
        if not _landing_check.due(record, now, manual=manual, last_attempt=_lqa_landing_last.get(rid)):
            return False
        future = _LQA_LANDING_POOL.submit(_lqa_landing_run_for, _signed_in.current(), rid,
                                          list(record["result_urls"]), record.get("target_domain"))
        _lqa_landing_last[rid] = now  # only a check that really started counts for the 30 s limit
        _lqa_landing_inflight[rid] = future
        _lqa_landing_started[rid] = now
    future.add_done_callback(functools.partial(_lqa_landing_done, rid))
    return True


#: ACL-3189 review F6: the configuration a submit/resend already checked; the client sends with
#: exactly that one, so a list or token that changes in between cannot turn a refusal into "unknown".
_LQA_CONFIG: contextvars.ContextVar = contextvars.ContextVar("lqa_config", default=None)


def _limited_qa_client() -> _limited_qa.LimitedQaClient:
    return _limited_qa.LimitedQaClient(_LQA_CONFIG.get() or _limited_qa.load_config())


def _limited_qa_known_cms() -> list[str]:
    """ACL-3019: the CMs ACM already shows — the stats CM column (/api/buyers)."""
    from src.web.buyer import known_cms

    _report, df, _warnings = get_cached_report()
    return known_cms(df)


# ── Limited_QA reads off the event loop, n8n status read at most once per 10 s (ACL-3081) ──
#
# The history file and its machine lock are read in their own pool, never in the event loop
# and never in the shared ``asyncio.to_thread`` pool that Keitaro, JCloud and Check plan use.
# n8n is read in a separate two-thread pool, so a hung n8n holds at most two threads.
# However many panels and tabs poll one request, n8n is asked at most once per
# ``_LQA_STATUS_TTL_S``: concurrent polls share one call, and a recent answer or
# ``LimitedQaUpstreamError`` is reused. The n8n contract asks for 15–30 s between polls.
_LQA_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="acl-lqa")
_LQA_UPSTREAM_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="acl-lqa-n8n")
# ACL-3177 (A1): an n8n intake POST may hang for ~38 s. Sends and resends get their own two threads, so a
# hung intake holds neither the shared asyncio.to_thread pool nor the status reads; the Keitaro routes and
# the link store run in their own pool too (R7).
_LQA_SUBMIT_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="acl-lqa-send")
_KT_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="acl-keitaro")
_LQA_STATUS_TTL_S = 10.0
_LQA_STATUS_KEEP_S = 60.0
_lqa_status_cache: dict[str, tuple[float, Any]] = {}
_lqa_status_inflight: dict[tuple[int, str], asyncio.Future] = {}
# Bumped by a submit/resend: an n8n read started before it never refills the cache.
_lqa_status_generation: dict[str, int] = {}
_lqa_log = logging.getLogger(__name__ + ".limited_qa")


def _lqa_clock() -> float:
    import time as _time
    return _time.monotonic()


async def _in_lqa_pool(fn, /, *args):
    loop = asyncio.get_running_loop()
    ctx = contextvars.copy_context()
    return await loop.run_in_executor(_LQA_POOL, functools.partial(ctx.run, fn, *args))


async def _in_pool(pool, fn, /, *args):
    loop = asyncio.get_running_loop()
    ctx = contextvars.copy_context()
    return await loop.run_in_executor(pool, functools.partial(ctx.run, fn, *args))


def _lqa_forget_status(request_id: str) -> None:
    """A fresh submit/resend must not be overwritten by an n8n answer or error read before it.

    Also detaches a read still in flight: polls after this start a new n8n call, and the old
    read's answer is not remembered.
    """
    rid = str(request_id or "").lower()
    _lqa_status_generation[rid] = _lqa_status_generation.get(rid, 0) + 1
    _lqa_status_cache.pop(rid, None)
    for key in [k for k in _lqa_status_inflight if k[1] == rid]:
        _lqa_status_inflight.pop(key, None)


def _lqa_remember_status(rid: str, value: Any) -> None:
    now = _lqa_clock()
    for key in [k for k, (at, _v) in _lqa_status_cache.items() if now - at > _LQA_STATUS_KEEP_S]:
        _lqa_status_cache.pop(key, None)
    _lqa_status_cache[rid] = (now, value)


def _lqa_cached_status(value: Any) -> dict:
    if isinstance(value, _limited_qa.LimitedQaUpstreamError):
        raise _limited_qa.LimitedQaUpstreamError(
            str(value), ambiguous=value.ambiguous, status_code=value.status_code)
    return dict(value)


async def _lqa_read_status(rid: str, key: tuple[int, str]) -> dict:
    loop = asyncio.get_running_loop()
    generation = _lqa_status_generation.get(rid, 0)

    def remember(value: Any) -> None:
        if _lqa_status_generation.get(rid, 0) == generation:
            _lqa_remember_status(rid, value)

    try:
        try:
            def read_scoped_status():
                _lqa_scope.verify_request_id(rid)
                return _limited_qa_client().status(rid)
            value = await loop.run_in_executor(_LQA_UPSTREAM_POOL, read_scoped_status)
        except _limited_qa.LimitedQaUpstreamError as exc:
            cause = type(exc.__cause__).__name__ if exc.__cause__ is not None else "answer"
            _lqa_log.warning("Limited_QA status of %s could not be read from the automation (%s): %s",
                             rid, cause, exc)  # ACL-3177 (R9): the class, never the URL or the token
            remember(exc)
            raise
        if not isinstance(value, dict):
            exc = _limited_qa.LimitedQaUpstreamError(
                f"{_limited_qa.automation_name()} returned an unreadable status.")
            _lqa_log.warning("Limited_QA status of %s is not a JSON object: %r", rid, type(value).__name__)
            remember(exc)
            raise exc
        remember(value)
        return value
    finally:
        if _lqa_status_inflight.get(key) is asyncio.current_task():
            _lqa_status_inflight.pop(key, None)


def _lqa_read_done(rid: str, future: asyncio.Future) -> None:
    """Consumes the shared read's outcome; a real bug is logged even when every poll was cancelled."""
    if future.cancelled():
        return
    exc = future.exception()
    if exc is not None and not isinstance(exc, _limited_qa.LimitedQaError):
        _lqa_log.error("Limited_QA status read of %s failed unexpectedly", rid, exc_info=exc)


async def _lqa_status_upstream(request_id: str) -> dict:
    """The n8n status of one request: at most one n8n call per 10 s, shared by concurrent polls.

    Only ``LimitedQaUpstreamError`` is reused as an answer; any other error (configuration,
    a bug) is raised to its caller and not remembered. Cancelling one poll does not cancel
    the shared call for the others.
    """
    rid = str(request_id or "").lower()
    hit = _lqa_status_cache.get(rid)
    if hit is not None and _lqa_clock() - hit[0] < _LQA_STATUS_TTL_S:
        return _lqa_cached_status(hit[1])
    key = (id(asyncio.get_running_loop()), rid)
    shared = _lqa_status_inflight.get(key)
    if shared is None:
        shared = asyncio.ensure_future(_lqa_read_status(rid, key))
        # Every waiter may have been cancelled: the outcome is still consumed (and a bug logged).
        shared.add_done_callback(functools.partial(_lqa_read_done, rid))
        _lqa_status_inflight[key] = shared
    return dict(await asyncio.shield(shared))


@app.get("/limited-qa", response_class=HTMLResponse)
async def limited_qa_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "limited_qa.html",
        {"request": request, "integration": _limited_qa.availability()},
    )


@app.get("/api/limited-qa/managers")
async def limited_qa_managers(account: str = "", revision: str = "") -> JSONResponse:
    grant = await _in_lqa_pool(_lqa_scope.manager_scope, account, revision)
    if grant is None:
        return JSONResponse({"error": "This manager list is for named Web sessions."}, status_code=403)
    label = grant[0]
    return JSONResponse({"buyers": [label], "selected": label, "default": label})


@app.get("/api/limited-qa/requests")
async def limited_qa_requests() -> JSONResponse:
    state = _limited_qa.availability()
    if not state["enabled"]:
        return JSONResponse({"error": state["reason"]}, status_code=503)
    # ACL-3148: buyer_code/buyer_name for the "Show" filter, mapped in the pool (code_for reads a file)
    rows = await _in_lqa_pool(lambda: _limited_qa.with_buyers(_lqa_scope.list_visible(_limited_qa.list_requests())))
    return JSONResponse({"requests": [
        _limited_qa_public(_lqa_with_estimate(_lqa_other_env_view(row, state["environment"]), rows),
                           state["environment"])
        for row in rows]})


def _lqa_other_env_view(record: dict, environment: str) -> dict:
    """ACL-3189 (R3, M17): a request sent to the other environment is never polled or resent. A finished one
    is shown as stored; one left unfinished (in progress or unconfirmed) is shown as finished without a
    result, with why, so neither page spins or offers a Retry that cannot work. Pressing "Create landing
    pages" again sends a new request to this environment. The stored row is not changed."""
    sent_to = _limited_qa.row_environment(record)
    if sent_to == environment or record.get("status") not in ("accepted", "running", "paused", "unknown"):
        return record
    return {**record, "status": "failed", "terminal": True, "other_environment": True,
            "error": (f"This request was sent to the {_limited_qa.environment_title(sent_to)} automation; "
                      "its status is no longer checked here. Create the landing pages again to send a new "
                      "request.")}


def _lqa_with_estimate(record: dict, rows: Any) -> dict:
    """The estimate is decoration: if it fails the request is still listed, sent or polled, without it."""
    try:
        return _limited_qa.with_estimate(record, rows)
    except Exception:  # noqa: BLE001 — logged; never blocks Generate, Retry or Keitaro
        _lqa_log.exception("Limited_QA estimate failed for %s", record.get("request_id"))
        return {**record, "estimate": None} if record.get("status") in ("accepted", "running", "paused") else record


async def _limited_qa_answer(record: dict) -> dict:
    """ACL-3081: the browser view of a just sent request, with "usually …" from this machine's history.

    It runs after the request was sent and saved: a failed history read only drops the estimate.
    """
    await _in_lqa_pool(_lqa_scope.verify, record)
    try:
        rows = await _in_lqa_pool(lambda: _lqa_scope.list_visible(_limited_qa.list_requests()))
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 — logged; the sent request is still reported as sent
        _lqa_log.exception("Limited_QA history could not be read for the estimate of %s", record.get("request_id"))
        rows = []
    return _limited_qa_public(_lqa_with_estimate(record, rows))


@app.post("/api/limited-qa/requests")
async def limited_qa_submit(request: Request) -> JSONResponse:
    config_token = None
    try:
        raw = await request.json()
        config = _limited_qa.load_config()  # fail closed before reading the stats
        config_token = _LQA_CONFIG.set(config)
        grant = await _in_lqa_pool(_lqa_scope.authorize, str(raw.get("facebook_account") or "")) if isinstance(raw, dict) else None
        try:
            if grant is not None:
                _lqa_scope.check_revision(grant[2], raw.pop("workspace_revision", ""))
                if str(raw.get("requester_id") or "") not in (grant[0], grant[1]):
                    raise _lqa_scope.ScopeDenied(403, "Choose your approved Campaign Manager.")
                raw = {**raw, "requester_id": grant[0]}
                known = [grant[0]]
            else:
                known = await asyncio.to_thread(_limited_qa_known_cms)
        except HTTPException:
            raise
        except Exception:  # noqa: BLE001
            return JSONResponse({"error": "Campaign Managers are not loaded yet. Try again in a moment."}, status_code=503)
        label = _limited_qa.normalize_submission(raw, known_requesters=known, environment=config.environment)
        provider_account = label["facebook_account"]
        if grant is not None:
            # Keep the exact authorized display name for polling, retries and ownership.
            # Only the provider receives the normalized name without the Facebook prefix.
            if raw["facebook_account"] != grant[2][1]:
                raise _lqa_scope.ScopeDenied(403, "The account label must match its current assignment.")
            label = {**label, "facebook_account": grant[2][1]}
        # ACL-3100: n8n gets the BI account name; the record keeps the dashboard label (busy
        # guard, the panel's own requests, Keitaro). ``payload`` is exactly what was sent, and
        # Retry resends it unchanged.
        payload = {**label, "facebook_account": _limited_qa.n8n_account_name(provider_account)}
        if payload["facebook_account"] != label["facebook_account"]:
            _lqa_log.info("Limited_QA %s: n8n gets account %r", label["request_id"], payload["facebook_account"])
        now = datetime.now(timezone.utc).isoformat()
        record = {
            **label,
            "payload": payload,
            "status": "accepted",
            "dispatch_state": "pending",
            "result_urls": [],
            "result_items": [],
            "error": None,
            "created_at": now,
            "updated_at": now,
            "completed_at": None,
        }
        if grant is not None:
            record["web_binding"] = grant[2]
        if config.environment != "dev":
            # ACL-3189: PROD rows are tagged (DEV rows stay as they were) and keep the CM name, because
            # the Keitaro manager is found by name when a PROD requester_id is not a known form (R6).
            record["environment"] = config.environment
            record["requester_name"] = _limited_qa.requester_name(label["requester_id"], config.environment)
        # ACL-3073: a repeated press continues the original request instead of sending a copy.
        original, duplicate = await _in_lqa_pool(_limited_qa.reserve_submission, record)
        if duplicate:
            await _in_lqa_pool(_lqa_scope.verify, original)
            resend_error = None
            if original.get("status") == "unknown":
                try:
                    original = await _limited_qa_resend(original)
                except _limited_qa.LimitedQaUpstreamError as exc:
                    resend_error = str(exc)  # still unknown: shown to the buyer, Retry stays
            body = {**await _limited_qa_answer(original), "duplicate_of_existing": True}
            if resend_error:
                body["resend_error"] = resend_error
            return JSONResponse(body)
        try:
            client = _limited_qa_client()
            def submit_scoped():
                _lqa_scope.verify(record)
                return client.submit(payload)
            upstream = await _in_pool(_LQA_SUBMIT_POOL, submit_scoped)
        except HTTPException:
            record["status"] = "failed"
            record["error"] = "The account assignment is no longer authorized."
            _limited_qa.save_request(record)
            raise
        except _limited_qa.LimitedQaUpstreamError:
            raise
        except BaseException as exc:
            # ACL-3073 review D1: whatever stopped the submit (cancelled handler, unexpected
            # error), the saved record must not stay "accepted" and hold the account.
            record["status"] = "unknown"
            record["error"] = "The automation did not confirm this request. Press Retry to send it again."
            record["updated_at"] = datetime.now(timezone.utc).isoformat()
            _limited_qa.save_request(record)
            if not isinstance(exc, Exception):
                raise  # cancellation / shutdown: the record is already safe
            logging.getLogger(__name__).exception("Limited_QA submit failed unexpectedly")
            return JSONResponse(_limited_qa_public(record), status_code=202)
        record = _limited_qa.merge_status(record, upstream)
        record["sent_at"] = record["updated_at"] = datetime.now(timezone.utc).isoformat()
        _limited_qa.save_request(record)
        _lqa_forget_status(record["request_id"])
        return JSONResponse(await _limited_qa_answer(record), status_code=202)
    except _limited_qa.LimitedQaBusyError as exc:
        return JSONResponse({"error": str(exc), "busy": True}, status_code=409)
    except _limited_qa.LimitedQaOtherEnvironmentError as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    except _limited_qa.LimitedQaValidationError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except _limited_qa.LimitedQaConfigError as exc:
        return JSONResponse({"error": str(exc)}, status_code=503)
    except _limited_qa.LimitedQaUpstreamError as exc:
        if "record" in locals():
            record["status"] = "unknown" if exc.ambiguous else "failed"
            record["error"] = str(exc)
            record["updated_at"] = datetime.now(timezone.utc).isoformat()
            _limited_qa.save_request(record)
            if exc.ambiguous:
                return JSONResponse(_limited_qa_public(record), status_code=202)
        return JSONResponse({"error": str(exc)}, status_code=exc.status_code)
    finally:
        if config_token is not None:
            _LQA_CONFIG.reset(config_token)


@app.get("/api/limited-qa/requests/{request_id}")
async def limited_qa_status(request_id: str) -> JSONResponse:
    try:
        local, rows = await _in_lqa_pool(_limited_qa.request_and_history, request_id)
        if local is None:
            return JSONResponse({"error": "Request not found."}, status_code=404)
        await _in_lqa_pool(_lqa_scope.verify, local)
        rows = await _in_lqa_pool(_lqa_scope.list_visible, rows)
        environment = _limited_qa.load_config().environment
        if _limited_qa.row_environment(local) != environment:
            # ACL-3189 (R3): the other environment does not know this ID; no upstream call.
            return JSONResponse(_limited_qa_public(_lqa_other_env_view(local, environment), environment))
        if local.get("status") in _limited_qa._TERMINAL:
            # ACL-3102 (B7, R7): a finished request never changes back; n8n is not asked and nothing is
            # written here — only a due landing check is started (it saves its own result).
            _lqa_landing_start_safely(local)
            return JSONResponse(_limited_qa_public(_lqa_with_estimate(local, rows), environment))
        upstream = await _lqa_status_upstream(local["request_id"])
        await _in_lqa_pool(_lqa_scope.verify, local)
        record = _limited_qa.merge_status(local, upstream)
        record["sent_at"] = record.get("sent_at") or datetime.now(timezone.utc).isoformat()  # the automation knows it
        if _lqa_landing_on() and _landing_check.ready(record) and not record.get("ready_seen_at"):
            record["ready_seen_at"] = _lqa_now().isoformat()  # ACL-3102 (B5): ACL's own clock for the window
        await _in_lqa_pool(_limited_qa.save_request, record)
        _lqa_landing_start_safely(record)
        return JSONResponse(_limited_qa_public(_lqa_with_estimate(record, rows), environment))
    except _limited_qa.LimitedQaValidationError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except _limited_qa.LimitedQaConfigError as exc:
        return JSONResponse({"error": str(exc)}, status_code=503)
    except _limited_qa.LimitedQaUpstreamError as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status_code)


_KEITARO_ERRORS = (_keitaro.ValidationError, _keitaro.KeitaroError,
                   _limited_qa.LimitedQaValidationError, _limited_qa.LimitedQaConfigError)


def _keitaro_error(exc: Exception) -> JSONResponse:
    if isinstance(exc, (_keitaro.ValidationError, _limited_qa.LimitedQaValidationError)):
        status = 400
    elif isinstance(exc, (_keitaro.NotConfigured, _limited_qa.LimitedQaConfigError)):
        status = 503
    else:
        status = 502
    return JSONResponse({"error": str(exc)}, status_code=status)


@app.get("/api/keitaro/domains")
async def keitaro_domains(requester_id: str = "", all: str = "", account: str = "", revision: str = "") -> JSONResponse:  # noqa: A002 — the query name
    """ACL-3045: active tracking domains of the manager's Keitaro group.

    ACL-3111 [Q8-A]: ``all=1`` lists every active non-admin domain, the manager's team first."""
    try:
        # ACL-3177 (R2): gated only by Keitaro's own config (NotConfigured -> 503 naming Keitaro)
        if (grant := await _in_pool(_KT_POOL, _lqa_scope.manager_scope, account, revision)) is not None:
            if requester_id != grant[2]:
                raise _lqa_scope.ScopeDenied(403, "Choose your approved Campaign Manager.")
            _lqa_scope.require_tracking(grant[2])
            domains = await _in_pool(_KT_POOL, _keitaro.list_tracking_domains, grant[2])
            if await _in_pool(_KT_POOL, _lqa_scope.manager_scope, account, revision) != grant:
                raise _lqa_scope.ScopeDenied(403, "The selected workspace changed.")
        elif all == "1":
            domains = await _in_pool(_KT_POOL, functools.partial(_keitaro.list_tracking_domains, scope="all"),
                                     requester_id)
        else:
            domains = await _in_pool(_KT_POOL, _keitaro.list_tracking_domains, requester_id)
        return JSONResponse({"domains": domains})
    except _KEITARO_ERRORS as exc:
        return _keitaro_error(exc)


@app.get("/api/keitaro/managers")
def keitaro_managers(requester_id: str = "", account: str = "", revision: str = "") -> JSONResponse:
    """ACL-3111: the Keitaro managers, Logged as and the record's requester as codes.

    Local only (R2): no Keitaro call, no key, no Limited_QA config."""
    from src.web.buyer import get_selected_cm

    grant = _lqa_scope.manager_scope(account, revision)
    if grant is not None:
        label, _, code = grant
        _lqa_scope.require_tracking(code)
        return JSONResponse({"managers": [{**row, "name": label} for row in _keitaro.managers() if row["id"] == code],
                             "logged_as": code, "requester": code})
    try:
        logged_as = get_selected_cm()
    except Exception as exc:  # noqa: BLE001 — the list still works; the browser falls back to the requester
        _lqa_log.warning("ACL-3111: Logged as could not be read for the Keitaro managers (%s)", exc, exc_info=True)
        logged_as = ""
    return JSONResponse({"managers": _keitaro.managers(), "logged_as": _keitaro.code_for(logged_as),
                         "requester": _keitaro.code_for(requester_id)})


@app.post("/api/limited-qa/requests/{request_id}/landing-check")
async def limited_qa_landing_check(request_id: str) -> JSONResponse:
    """ACL-3102: "Check again" — a manual landing check, still at most one per 30 s."""
    try:
        local = await _in_lqa_pool(_limited_qa.get_request, request_id)
    except _limited_qa.LimitedQaValidationError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    if local is None:
        return JSONResponse({"error": "Request not found."}, status_code=404)
    await _in_lqa_pool(_lqa_scope.verify, local)
    if not _lqa_landing_on():
        return JSONResponse({"error": "The landing check is turned off on this machine."}, status_code=409)
    if not _landing_check.ready(local):
        return JSONResponse({"error": "Only a finished request with landing pages can be checked."},
                            status_code=409)
    try:
        environment = _limited_qa.load_config().environment
    except _limited_qa.LimitedQaConfigError as exc:
        return JSONResponse({"error": str(exc)}, status_code=503)
    if _limited_qa.row_environment(local) != environment:
        # ACL-3189 (R3): a request of the other environment is shown as stored; it is not checked here.
        return JSONResponse({"error": "This request was sent to the other automation; it is not checked here."},
                            status_code=409)
    try:
        running = _lqa_landing_start(local, manual=True)
    except Exception:  # noqa: BLE001 — logged; the buyer is told, nothing else breaks
        _lqa_log.exception("Limited_QA %s: the landing check could not be started", local.get("request_id"))
        return JSONResponse({"error": "The page could not be checked now. Try again later."}, status_code=503)
    view = _limited_qa_public(local, environment)
    if not running and (view.get("landing_check") or {}).get("state") == "ok":
        # review S2: a stale page asked about a request already found ok — nothing to check, nothing refused
        return JSONResponse(view)
    if not running:
        # throttled (at most one check per 30 s): say when, instead of a silent no-op
        return JSONResponse({**view, "error": "The page was checked less than 30 s ago. Check again in a moment.",
                             "throttled": True}, status_code=429)
    return JSONResponse(view)


@app.post("/api/limited-qa/requests/{request_id}/tracking-link")
async def limited_qa_tracking_link(request_id: str, request: Request) -> JSONResponse:
    """ACL-3045: Keitaro offers and campaign for the created landing pages."""
    try:
        data = await request.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return JSONResponse({"error": "A JSON request is required."}, status_code=400)
    try:
        # ACL-3177 (R2): the stored record is enough; LP duplication need not be configured any more
        from src.web import web_child
        if web_child.is_web_child():
            raise _lqa_scope.ScopeDenied(403, "Use the scoped Builder tracking link action.")
        record = await _in_pool(
            _KT_POOL, _limited_qa.create_tracking_link, request_id, data.get("brand"), data.get("domain_id"),
            data.get("requester_id"))
    except _KEITARO_ERRORS as exc:
        return _keitaro_error(exc)
    return JSONResponse(_limited_qa_public(record))


def _keitaro_link_and_record(data: dict) -> dict:
    """ACL-3177: one link core for typed URLs and a Generate record's landings."""
    revision = data.pop("workspace_revision", "")
    binding = _lqa_scope.validate_link(data)
    _lqa_scope.check_revision(binding, revision)
    if binding is not None:
        _lqa_scope.validate_domain(data, binding)
        created = _keitaro_links.create_link(data, web_binding=binding)
        _lqa_scope.validate_link(data, binding)
    else:
        created = _keitaro_links.create_link(data)
    if created.get("source") == "generated" and created.get("request_id"):
        try:
            _limited_qa.attach_link(created["request_id"], created)
        except Exception as exc:  # noqa: BLE001 — the link store has it; the record copy is display only
            _lqa_log.warning("ACL-3177: the link was not copied to request %s (%s)",
                             created["request_id"], type(exc).__name__)
    return created


@app.post("/api/keitaro/tracking-link")
async def keitaro_tracking_link(request: Request) -> JSONResponse:
    """ACL-3177: a Keitaro tracking link from typed landing URLs or a ready Generate record's URLs.

    Never needs LP duplication: works when it is not configured, unconfirmed, failed or n8n is down."""
    try:
        data = await request.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return JSONResponse({"error": "A JSON request is required."}, status_code=400)
    try:
        return JSONResponse(await _in_pool(_KT_POOL, _keitaro_link_and_record, data))
    except _keitaro_links.LinkNameTaken as exc:
        # ACL-3225 (D6): the saved link is kept; the buyer changes the asset or the old campaign
        return JSONResponse({"error": str(exc), "name_taken": True}, status_code=409)
    except _keitaro_links.LinkMaybeExists as exc:
        return JSONResponse({"error": str(exc), "can_force": True}, status_code=409)
    except _keitaro_links.LinkBusy as exc:
        return JSONResponse({"error": str(exc), "busy": True}, status_code=409)
    except _KEITARO_ERRORS as exc:
        return _keitaro_error(exc)


def _lqa_same_environment(local: dict) -> _limited_qa.LimitedQaConfig:
    """ACL-3189 (R3): the configuration, or 409 for a request sent to the other environment
    (its stored idempotency key and requester belong there)."""
    config = _limited_qa.load_config()
    sent_to = _limited_qa.row_environment(local)
    if sent_to != config.environment:
        raise _limited_qa.LimitedQaOtherEnvironmentError(
            f"This request was sent to the {_limited_qa.environment_title(sent_to)} automation and cannot be "
            f"resent to {_limited_qa.environment_title(config.environment)}.")
    return config


async def _limited_qa_resend(local: dict) -> dict:
    """Send an ``unknown`` request again with its own request ID and idempotency key."""
    config = _lqa_same_environment(local)
    payload = _limited_qa.normalize_submission(
        local.get("payload") or local,
        request_id=local["request_id"],
        idempotency_key=local.get("idempotency_key"),
        environment=config.environment,
    )
    config_token = _LQA_CONFIG.set(config)
    try:
        client = _limited_qa_client()
    finally:
        _LQA_CONFIG.reset(config_token)
    def resend_scoped():
        _lqa_scope.verify(local)
        return client.submit(payload)
    upstream = await _in_pool(_LQA_SUBMIT_POOL, resend_scoped)
    record = _limited_qa.merge_status(local, upstream)
    record["payload"] = payload
    record["idempotency_key"] = payload["idempotency_key"]
    record["sent_at"] = record["updated_at"] = datetime.now(timezone.utc).isoformat()
    _limited_qa.save_request(record)
    _lqa_forget_status(record["request_id"])
    return record


@app.post("/api/limited-qa/requests/{request_id}/retry")
async def limited_qa_retry(request_id: str) -> JSONResponse:
    try:
        local = _limited_qa.get_request(request_id)
        if local is None:
            return JSONResponse({"error": "Request not found."}, status_code=404)
        await _in_lqa_pool(_lqa_scope.verify, local)
        _lqa_same_environment(local)
        if local.get("status") != "unknown":
            return JSONResponse({"error": "Only an unknown request can be retried."}, status_code=409)
        record = await _limited_qa_resend(local)
        return JSONResponse(await _limited_qa_answer(record), status_code=202)
    except _limited_qa.LimitedQaOtherEnvironmentError as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    except _limited_qa.LimitedQaValidationError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except _limited_qa.LimitedQaConfigError as exc:
        return JSONResponse({"error": str(exc)}, status_code=503)
    except _limited_qa.LimitedQaUpstreamError as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status_code)


# ── Отчёт — не в цикле событий (ACL-1399) ───────────────────────────────
#
# Сервер однопоточный по циклу событий: всё, что обработчик `async def`
# делает синхронно, держит ВСЕ запросы. Холодная сборка отчёта шла прямо в
# GET / — минуту после перезапуска не отвечали ни /health, ни очередь
# публикаций, и Publish со страницы падал «Failed to fetch» (30.09).
#
# Всё, что читает отчёт, уходит в свой пул потоков. Свой, а не общий
# `asyncio.to_thread`: десяток запросов страницы, ждущих одну холодную сборку,
# не должен занять потоки, нужные отмене и запуску публикации.
_REPORT_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="acl-report")


async def _in_report_pool(fn, /, *args, **kwargs):
    loop = asyncio.get_running_loop()
    ctx = contextvars.copy_context()
    return await loop.run_in_executor(_REPORT_POOL, functools.partial(ctx.run, fn, *args, **kwargs))


def _off_loop(fn):
    """Синхронный обработчик → async, исполняемый в пуле отчёта.

    Подпись остаётся прежней (FastAPI читает её через __wrapped__), а сам
    обработчик по-прежнему можно вызвать как корутину.
    """
    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        return await _in_report_pool(fn, *args, **kwargs)

    return wrapper

_MIME_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _is_loopback_host(value: str | None) -> bool:
    """Accept localhost names and literal loopback IPs, including [::1]."""
    if not value:
        return False
    try:
        host = urlsplit(f"//{value}").hostname
    except Exception:
        return False
    if not host:
        return False
    host = host.rstrip(".").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _is_loopback_url(value: str | None) -> bool:
    if not value:
        return False
    try:
        return _is_loopback_host(urlsplit(value).netloc)
    except Exception:
        return False


def _secure_headers(response: Response, *, keep_cache_control: bool = False) -> Response:
    # ACL-1615: превью креатива кэшируется браузером (его Cache-Control
    # выставляет сам маршрут); всё остальное по-прежнему no-store.
    if not (keep_cache_control and "cache-control" in response.headers):
        response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; "
        "script-src 'self' 'unsafe-inline' https://unpkg.com; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
        "media-src 'self' blob:; connect-src 'self'; "
        # ACL-2878: окно предпросмотра лендинга в билдере грузит чужую https-страницу;
        # без frame-src её режет default-src 'self'. Сам iframe в песочнице без allow-same-origin.
        "frame-src https:"
    )
    return response


#: ACL-3603: countries and removed accounts are part of the person's list in the Hub.
_SAVED_IN_HUB = frozenset({"/account-links", "/account-map-remove", "/api/builder-hidden"})


#: ACL-3603: the page sends whose page it is with every request (`_page_person.html`).
_PAGE_PERSON_HEADER = "x-acl-person"
#: Requests a page of anybody may send: they are about the computer or about whoever is signed in at that moment.
_ANYBODYS = frozenset({"/api/connections/sign-in", "/api/connections/check", "/api/user-accounts/sync"})
#: ACL-3603: every route that adds or changes accounts. Without a sign-in there is no list to change. The search, the
#: Multilogin connection and the sign-in itself are not here: they come before it.
_NEEDS_A_PERSON = frozenset({
    "/account-map-patch", "/account-map-remove", "/account-links", "/account-link-patch", "/api/builder-hidden", "/api/account-notes", "/api/user-assign/local-preview",
    "/api/user-assign/local-add", "/api/user-assign/local-ready", "/api/user-assign/send", "/api/user-assign/remove",
    "/mlx-profile-open", "/account-probe/ad-account", "/api/user-assign/local-offered"})
SIGN_IN_FIRST = "Sign in with Google to add accounts."


def _sign_in_first() -> JSONResponse:
    from src.web import user_accounts

    if user_accounts.hub_did_not_answer():
        return JSONResponse({"ok": False, "sign_in_required": True, "error": user_accounts.NO_HUB}, status_code=403,
                            headers={"X-ACL-Sign-In": "hub"})
    return JSONResponse({"ok": False, "sign_in_required": True, "error": SIGN_IN_FIRST}, status_code=403,
                        headers={"X-ACL-Sign-In": "1"})


@app.middleware("http")
async def local_dashboard_boundary(request: Request, call_next):
    """Reject DNS-rebinding hosts and cross-site browser mutations."""
    if not _is_loopback_host(request.headers.get("host")):
        return _secure_headers(
            JSONResponse({"error": "Local dashboard host required"}, status_code=400)
        )

    if request.method.upper() not in {"GET", "HEAD", "OPTIONS"}:
        origin = request.headers.get("origin")
        referer = request.headers.get("referer")
        fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
        origin_ok = not origin or _is_loopback_url(origin)
        referer_ok = not referer or _is_loopback_url(referer)
        if fetch_site == "cross-site" or not origin_ok or not referer_ok:
            return _secure_headers(
                JSONResponse({"error": "Cross-site request blocked"}, status_code=403)
            )

    from config import signed_in

    # ACL-3603: a request is about the person who was signed in when it arrived, also if that changes meanwhile.
    # A sign-in itself and the sync are about whoever is signed in at each moment.
    path = request.url.path
    follows = path.startswith("/api/connections/") or path == "/api/user-accounts/sync"
    person = signed_in.signed_in()
    with signed_in.person_scope(None if follows else person or ("" if signed_in.tag() else None)):
        # Every change, also through a route added later, is refused when the page shows somebody else's accounts.
        # A page without the mark is of an older version: it shows the settings folder.
        if (request.method.upper() not in {"GET", "HEAD", "OPTIONS"} and path not in _ANYBODYS
                and not _web_child.is_web_child()
                and (refused := _page_of_somebody_else(request.headers.get(_PAGE_PERSON_HEADER))) is not None):
            return _secure_headers(refused)
        if request.method.upper() == "POST" and path in _NEEDS_A_PERSON and signed_in.must_sign_in():
            return _secure_headers(_sign_in_first())
        response = await call_next(request)
    if (request.method.upper() == "POST" and request.url.path in _SAVED_IN_HUB and response.status_code == 200):
        from src.web import user_accounts

        user_accounts.sync_soon()
    keep = (
        request.url.path == "/creative-file"
        and request.method.upper() in {"GET", "HEAD"}
        and response.status_code in (200, 206, 304)
    )
    if request.url.path == "/api/operational-events" and response.status_code == 200:
        keep = True
    return _secure_headers(response, keep_cache_control=keep)


# ACL-3098: ребёнок веб-режима (шлюз запустил его с ACL_WEB_CHILD_SECRET) — охрана снаружи
# local_dashboard_boundary. Без этой переменной ничего не добавляется.
from src.web import web_child as _web_child  # noqa: E402

_web_child.install(app)
from src.web import buyer_hold_api as _buyer_hold_api  # noqa: E402  ACL-3173

# Plain routes on the app (not an included router), like every other dashboard route: the route
# checks of ACL-3183 and the guard list read `app.routes` directly.
app.router.routes.extend(_buyer_hold_api.router.routes)


@app.get("/favicon.ico", include_in_schema=False)
async def favicon() -> FileResponse:
    if _FAVICON_ICO.is_file():
        return FileResponse(_FAVICON_ICO, media_type="image/x-icon")
    return FileResponse(_FAVICON, media_type="image/svg+xml")


# Multilogin refuses anything above 100 with a plain "limit invalid" 400 — and
# the panel asked for 200, so profile listing has been answering "no profiles
# found" for every workspace, whatever the token. A workspace with more than a
# hundred profiles then needs paging rather than a bigger page.
_MLX_PAGE = 100
_MLX_MAX_PROFILES = 2000


def _mlx_extract_profiles(body: dict) -> list[dict]:
    data = body.get("data") or {}
    raw = data.get("profiles") if isinstance(data, dict) else data
    if not raw and isinstance(data, dict):
        raw = data.get("items") or data.get("list") or []
    return [
        {
            "profile_id": p.get("profile_id") or p.get("uuid") or p.get("id") or "",
            "folder_id": p.get("folder_id") or p.get("folderID") or "",
            "name": p.get("name") or p.get("profile_name") or "",
        }
        for p in (raw if isinstance(raw, list) else [])
        if (p.get("profile_id") or p.get("uuid") or p.get("id"))
    ]


#: Сколько раз повторять сбойную страницу и сколько ждать между попытками.
#: Восемнадцать запросов подряд — это восемнадцать возможностей споткнуться,
#: и Multilogin спотыкается: три подряд полных загрузки на живом рабочем
#: пространстве дали две по 1759 профилей и один отказ 501.
_MLX_TRIES = 3
_MLX_RETRY_PAUSE_S = 0.8


def _mlx_worth_retrying(status: int) -> bool:
    """Стоит ли повторять этот отказ.

    5xx и 429 — про «сейчас не вышло»: со второй попытки обычно выходит.
    401 и 403 — про токен: он не станет живым оттого, что мы спросим ещё раз,
    а повтор лишь оттянет честный ответ на пару секунд.
    """
    return status >= 500 or status == 429


def _mlx_search_all(requests_mod, headers: dict, search_text: str) -> tuple[list[dict], str]:
    """Every profile the token can see, paged. Returns (profiles, error).

    Страницы тянутся по сотне, и в рабочем пространстве владельца их
    восемнадцать. Раньше единственный сбой на любой из них обрушивал всю
    загрузку: человек видел красное «Multilogin refused» — то есть слышал
    «отказано в доступе» там, где случился разовый сбой, — и лечил это
    нажатием Reload, о чём на экране не говорилось ни слова.
    """
    import time as _time

    found: list[dict] = []
    offset = 0
    while offset < _MLX_MAX_PROFILES:
        r = None
        last = ""
        for attempt in range(_MLX_TRIES):
            if attempt:
                _time.sleep(_MLX_RETRY_PAUSE_S)
            try:
                r = requests_mod.post(
                    f"{MLX_API_BASE}/profile/search",
                    headers=headers,
                    json={"limit": _MLX_PAGE, "offset": offset, "search_text": search_text},
                    timeout=20,
                )
            except Exception as exc:
                # Обрыв связи — из того же рода, что и 5xx: повторяем.
                r, last = None, f"{type(exc).__name__}: {exc}"[:200]
                continue
            if r.status_code == 200 or not _mlx_worth_retrying(r.status_code):
                break
        if r is None:
            return found, f"no answer after {_MLX_TRIES} tries" + (f": {last}" if last else "")
        if r.status_code != 200:
            detail = ""
            try:
                detail = ((r.json().get("status") or {}).get("message") or "").strip()
            except Exception:
                detail = (r.text or "")[:200]
            tries = f" after {_MLX_TRIES} tries" if _mlx_worth_retrying(r.status_code) else ""
            return found, f"HTTP {r.status_code}{tries}" + (f": {detail}" if detail else "")
        page = _mlx_extract_profiles(r.json())
        found.extend(page)
        if len(page) < _MLX_PAGE:
            break
        offset += _MLX_PAGE
    return found, ""


MLX_API_BASE = "https://api.multilogin.com"


def _installed_release() -> dict[str, str]:
    """Never let the header break the report if git is unavailable."""
    try:
        from src.web import acl_update

        return acl_update.installed()
    except Exception:  # pragma: no cover - defensive
        return {"sha": "", "short": "", "tag": ""}


def _release_badge() -> dict:
    """Значок версии шапки (ACL-2638). Шапка не должна ломать отчёт."""
    try:
        from src.web import acl_update

        return acl_update.release_badge()
    except Exception:  # pragma: no cover - defensive
        return {"channel": "source", "known": False, "text": "release unknown",
                "tooltip": "The latest release could not be determined: status unavailable.",
                "why": "status unavailable"}


def mlx_instance_labels() -> dict[str, str]:
    """Human names for the two Multilogin accounts.

    "Instance A" and "Instance B" name a slot in a config file, not anything a
    campaign manager can recognise — and picking the wrong one is not a typo, it
    is a whole day: on 2026-09-03 the token for the Inhouse account was renewed
    with the KLD account's password, and every error along the way named
    something else (no token, no rights, expired plan).

    The slot ids stay A and B: they are written in ad_account_map.csv on every
    machine and in the environment keys. Only the labels change, so nothing has
    to be migrated and an old checkout keeps working.
    """
    return {
        "A": (os.environ.get("ACL_MLX_LABEL_A") or "").strip() or "Inhouse",
        "B": (os.environ.get("ACL_MLX_LABEL_B") or "").strip() or "KLD",
    }


@app.get("/health", include_in_schema=False)
async def health() -> JSONResponse:
    """Fast identity check for the Windows launcher; never loads workbooks.

    `version` lets the update helper tell the new release from the old one.
    `config` says whose dashboard this is: the launcher attaches only to its
    own, and anything else on the port means it takes another (ACL-1309).
    """
    # ACL-1399: первый вопрос о версии — это git (~3 с на загруженной
    # машине). /health — то, чем лаунчер проверяет, жив ли сервер: версию
    # читает один фоновый поток, а ответ ждёт её не дольше доли секунды и
    # дальше уходит без неё — следующий ответ её уже знает.
    known = _installed_release_event()
    if not known.is_set():
        await asyncio.to_thread(known.wait, 0.3)
    # Прочитана — повторный вызов берёт её из кэша acl_update мгновенно.
    release = _installed_release() if known.is_set() else {"tag": ""}
    from config.paths import config_identity

    return JSONResponse({"app": "ACL", "ok": True, "version": (release or {}).get("tag", ""),
                         "config": config_identity()})


_INSTALLED: dict = {"event": None}
_INSTALLED_LOCK = threading.Lock()


def _installed_release_event() -> threading.Event:
    """Событие «версия прочитана»; первый вызов запускает чтение — одно."""
    with _INSTALLED_LOCK:
        event = _INSTALLED["event"]
        if event is not None:
            return event
        event = _INSTALLED["event"] = threading.Event()

    def run() -> None:
        try:
            _installed_release()
        finally:
            event.set()

    threading.Thread(target=run, name="acl-installed-release", daemon=True).start()
    return event


def _warm_installed_release() -> None:
    """Прочитать версию в фоне (git), чтобы первый /health её уже знал."""
    _installed_release_event()


def _warm_control_paths() -> None:
    """Первые вызовы управляющих ответов — до первого запроса, в фоне.

    Первый снимок очереди профилей импортирует psutil, первая версия — git.
    Под холодной сборкой отчёта (GIL занят разбором книги) это секунды на
    ровном месте — ровно тогда, когда страница впервые спрашивает очередь.
    """
    _warm_installed_release()

    def slots() -> None:
        try:
            from src.web.publish_jobs import slots_snapshot

            slots_snapshot()
        except Exception:  # noqa: BLE001 — прогрев необязателен
            pass

    threading.Thread(target=slots, name="acl-warm-slots", daemon=True).start()


@app.on_event("startup")
async def _warm_on_startup() -> None:
    # ACL-3124: bare Keitaro links saved here get the Facebook query - first, before anything writes the map.
    try:
        from src.web import tracking_link_repair

        tracking_link_repair.run_once()
    except Exception:  # noqa: BLE001 - the repair must never stop the dashboard
        logging.getLogger(__name__).warning("ACL-3124: saved tracking links were not repaired", exc_info=True)
    # ACL-3062: one account, one map row - join rows equal by a name rule before anything reads the map
    # (the refresh queue and the profile heal below). Synchronous like the repair above: it ends before the
    # first request, and it only touches a few small machine files.
    try:
        from src.web import account_collapse

        account_collapse.run_once()
    except Exception:  # noqa: BLE001 - the join must never stop the dashboard; it is retried next start
        logging.getLogger(__name__).warning("ACL-3062: rule-equal map rows were not joined", exc_info=True)
    _warm_control_paths()
    # ACL-1816: подписки Rules на новую книгу и на чтение описи (только с бэкендом api)
    try:
        from src.web import campaign_commands, rules_runtime

        if not _web_child.is_web_child() and campaign_commands.api_enabled():
            rules_runtime.install()
    except Exception:  # noqa: BLE001 - Rules не должны мешать старту дешборда
        logging.getLogger(__name__).exception("Rules could not subscribe to triggers")
    # ACL-2306: pick up rotated team connection settings (silent, no sign-in popups).
    def _refresh_connections() -> None:
        from src.analysis_agent import connection_settings

        connection_settings.refresh_on_start()

    threading.Thread(target=_refresh_connections, name="acl-connection-refresh", daemon=True).start()
    # ACL-2347: фоновая отправка общего журнала действий (молчит без адреса и токена).
    try:
        from src.acl_event_log import start_shipper

        start_shipper()
    except Exception:  # noqa: BLE001 - журнал не должен мешать старту дешборда
        logging.getLogger(__name__).debug("Event log shipper did not start", exc_info=True)
    # ACL-3532: записи о публикациях, не дошедшие до хаба до перезапуска.
    from src.web import build_records

    build_records.start()
    from src.analysis_agent import account_refresh, campaign_inventory

    if not _web_child.is_web_child() and campaign_inventory.backend_ready():
        account_refresh.queue().start()
    # ACL-3052: аккаунты, добавленные списком под книжным именем, получают свой профиль KLD_BFL_… (один раз)
    # ссылку держим: asyncio хранит задачи слабо, без неё сборщик мусора может прервать лечение посреди работы
    if not _web_child.is_web_child():
        _HEAL_TASKS.add(task := asyncio.get_running_loop().create_task(_heal_rule_profiles_once()))
        task.add_done_callback(_HEAL_TASKS.discard)


_HEAL_TASKS: "set[asyncio.Task]" = set()


async def _heal_rule_profiles_once() -> None:
    """ACL-3052: один раз при старте — профиль из каталога Multilogin для строк карты без профиля, чьё название
    подпадает под правило имён. Профили не открываются, Meta не читается; сбой не мешает дешборду."""
    import csv as _csv

    from src.web import bulk_ready

    log = logging.getLogger(__name__)
    try:
        path = Path(get_ad_account_map_path())
        if not path.is_file():
            return
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = list(_csv.DictReader(f))
        linked = await bulk_ready.heal_rule_profiles(rows, _bulk_ready_steps())
        if linked:
            log.info("ACL-3052: linked Multilogin profiles by the name rule: %s", ", ".join(sorted(linked)))
    except Exception:  # noqa: BLE001 — лечение необязательно, старт дешборда важнее
        log.warning("ACL-3052: profile heal by the name rule did not run", exc_info=True)


@app.on_event("shutdown")
def _stop_account_refresh() -> None:
    from src.analysis_agent import account_refresh

    account_refresh.stop_queue()


@app.get("/acl/update/check")
async def acl_update_check(request: Request) -> JSONResponse:
    """Is a newer promoted release waiting? Answers the header's Update button.

    Reached on every page load, so it must never raise and never block for long:
    a machine with no network still has a dashboard to run.
    """
    from starlette.concurrency import run_in_threadpool
    from src.web import acl_update

    skip_fetch = (request.query_params.get("fetch") or "1").strip().lower() in {"0", "false", "no"}
    try:
        if getattr(sys, "frozen", False):
            # Установленный ACL.exe: выпуски GitHub, не git (ACL-1240).
            from src.web import release_updates
            force = (request.query_params.get("force") or "").strip().lower() in {"1", "true", "yes"}
            state = await run_in_threadpool(release_updates.check, force=force)
        else:
            # `git fetch` ждёт сеть до двух минут — не в цикле событий (ACL-1399).
            state = await run_in_threadpool(acl_update.check, fetch=not skip_fetch)
        # ACL-2668 №11: обновление, ждущее конца публикации, видно и после
        # перезагрузки страницы — состояние на сервере, не в странице.
        from src.web import update_queue
        return JSONResponse({**state, "queued": update_queue.status()})
    except Exception as exc:  # pragma: no cover - defensive
        return JSONResponse(
            {"ok": False, "available": False, "note": f"Update check failed: {exc}"}
        )


@app.post("/acl/update/apply")
async def acl_update_apply() -> JSONResponse:
    """Hand the update to the launcher and stop, so it can restart us into it.

    Every refusal below is a case where clicking would have produced a dashboard
    that does not come back: no supervising launcher, or a candidate the
    launcher would reject anyway. A campaign job in flight is not a refusal
    (ACL-2668 №11): the update is queued and starts by itself when it ends.
    """
    from src.web import acl_update
    from src.web.publish_jobs import active_job_count

    if getattr(sys, "frozen", False):
        return await _apply_release_update(active_job_count)

    if not acl_update.is_supervised():
        return JSONResponse(
            {
                "ok": False,
                "error": "ACM was not started from its desktop shortcut, so nothing "
                         "would bring it back. Start it from the desktop shortcut "
                         "and try again.",
            },
            status_code=409,
        )

    from src.web import publish_jobs, update_queue

    if update_queue.is_waiting():
        return _queued_update_response()

    acl_update.forget_cache()
    state = acl_update.check(fetch=True, use_cache=False)
    if not state.get("available"):
        return JSONResponse(
            {"ok": False, "error": state.get("note") or "No promoted release to install."},
            status_code=400,
        )

    candidate = state.get("candidate") or {}
    target = candidate.get("tag") or candidate.get("short") or ""

    def start() -> None:
        acl_update.request_restart(target=target)
        acl_update.schedule_exit()

    if publish_jobs.reserve_update():
        try:
            start()
        except BaseException:
            publish_jobs.release_update()
            raise
        return JSONResponse({"ok": True, "target": target})
    # ACL-2668 №11: идёт публикация — не отказ, а очередь до её конца.
    update_queue.queue(target, reserve=publish_jobs.reserve_update, start=start,
                       cancel=publish_jobs.release_update)
    return _queued_update_response()


def _queued_update_response() -> JSONResponse:
    """Ответ кнопке: обновление ждёт конца публикации и начнётся само."""
    from src.web import update_queue

    queued = update_queue.status()
    return JSONResponse({"ok": True, "queued": True, "target": queued.get("target", ""),
                         "message": update_queue.WAITING_TEXT})


async def _apply_release_update(active_jobs) -> JSONResponse:
    """Serialize the download and reserve an idle runtime before restarting.

    ACL-2668 №11: идёт публикация — обновление встаёт в очередь и начинается
    само после неё (`update_queue`); чтение аккаунта обновление не держит —
    рестарт его обрывает, очередь чтений после рестарта ставит его заново.
    `active_jobs` оставлен ради прежней сигнатуры: занятость решает
    `reserve_update()` под замком заданий, иначе задание, начатое между
    проверкой и рестартом, оборвалось бы.
    """
    from starlette.concurrency import run_in_threadpool
    from src.web import acl_update, release_updates, publish_jobs, update_queue

    if update_queue.is_waiting():
        return _queued_update_response()
    if not release_updates.apply_lock.acquire(blocking=False):
        return JSONResponse({"ok": False, "error": "An update is already in progress."}, status_code=409)
    handed_off = reserved = False
    try:
        setup, manifest = await run_in_threadpool(release_updates.download)

        def start() -> None:
            release_updates.start_helper(setup, manifest)
            acl_update.schedule_exit()

        def cancel() -> None:
            publish_jobs.release_update()
            release_updates.apply_lock.release()

        if publish_jobs.reserve_update():
            reserved = True
            start()
            handed_off = True
            return JSONResponse({"ok": True, "target": manifest["version"]})
        # Замок обновления переходит ожидающему потоку: второй установки не будет.
        update_queue.queue(manifest["version"], reserve=publish_jobs.reserve_update,
                           start=start, cancel=cancel)
        handed_off = True
        return _queued_update_response()
    except (release_updates.UpdateError, OSError, ValueError, TypeError, KeyError) as exc:
        message = str(exc) if isinstance(exc, release_updates.UpdateError) else "The update could not be prepared. ACM is still running."
        return JSONResponse({"ok": False, "error": message}, status_code=400)
    finally:
        # A successful handoff deliberately keeps the reservations until exit.
        if not handed_off:
            if reserved:
                publish_jobs.release_update()
            release_updates.apply_lock.release()


def _period_owner(report: dict) -> dict | None:
    """Whose emptiness a chosen period is, when it is the manager's alone (ACL-106).

    Read from the already-built period report, never from the workbook frame:
    this runs on every render. `countries` is built from every manager's rows
    in the period, so no countries means nobody has rows (the existing
    workbook notice owns that case). Countries with no `is_me` row in any
    `cm_comparison` mean other managers have rows and this one has none.
    Rows without a CM name are nobody's and do not count as others' rows.
    """
    cm = str(report.get("my_cm") or "").strip().lower()
    if not cm or not (report.get("period_from") or report.get("period_to")):
        return None
    countries = report.get("countries") or []
    other_rows = 0
    for country in countries:
        for row in country.get("cm_comparison") or []:
            name = str(row.get("cm") or "").strip()
            if name.lower() in ("", "nan", "none"):
                continue
            if row.get("is_me") or name.lower() == cm:
                return None
            other_rows += 1
    if not other_rows:
        return None
    return {"kind": "manager", "manager": str(report.get("my_cm")).strip(), "other_cms": other_rows}


def _enrich_country_overview(report: Dict[str, Any]) -> None:
    """Ensure per-country my_totals / my_spend for home overview (cached reports)."""
    for country in report.get("countries", []):
        if "my_totals" not in country:
            country["my_totals"] = _my_cm_totals(country.get("cm_comparison", []))
        if "my_spend" not in country:
            country["my_spend"] = country["my_totals"]["spend"]


def _build_compare(
    base_report: dict, df, date_from: str, date_to: str, span: str,
    compare: str, cmp_from: str, cmp_to: str,
) -> tuple["period_compare.PeriodCompare | None", str]:
    """Отчёт и карта аккаунтов за сравниваемый период (ACL-110).

    Считаются тем же кодом, что и страница: `report_for_period` и
    `_build_account_map_view`. Сломанное сравнение не должно ронять страницу —
    она остаётся обычной, а причина показывается в шапке.
    """
    info, note = period_compare.resolve_compare(
        compare, cmp_from, cmp_to, date_from, date_to, span)
    if info is None:
        return None, note
    try:
        from copy import deepcopy

        # Копия: отчёт за период лежит в общем кэше, а его параллельно копирует
        # основной путь страницы.
        prev = deepcopy(report_for_period(base_report, df, info["date_from"], info["date_to"]))
        _enrich_country_overview(prev)
        # span="all": чтения с аккаунтов сравнению не нужны, только книжные числа.
        prev_amap = _build_account_map_view(prev, df, info["date_from"], info["date_to"], "all", compare_only=True)
        return period_compare.PeriodCompare(info, prev, prev_amap), ""
    except Exception:
        return None, "Could not calculate the earlier period; showing the selected period only."


def _no_data_message(exc: BaseException) -> str:
    """ACL-2607: why there is no stats data, in terms safe to show (no host, user or password)."""
    return bi_stats.redact(str(exc))


def _needs_bi_sign_in(exc: BaseException) -> bool:
    """A computer with no BI connection and no saved statistics (fresh install, or an update from
    a computer that never collected BI days): the one step it needs is the Google sign-in, not an
    error page. ACL-3094: the signal is the exception type, never its text."""
    from src.analysis_agent.morning_service import StatsNotConnected

    return isinstance(exc, StatsNotConnected)


def _after_connections_change() -> None:
    """ACL-2607: new connection settings mean a failed load may work now - drop the remembered
    failure and the stale BI revision so the next request rebuilds, no restart."""
    from src.web.cache import forget_background_error

    forget_background_error()
    if bi_stats.bi_enabled():
        try:
            bi_stats.refresh_revision(force=True)
        except Exception:  # noqa: BLE001 - the next page load decides
            pass
        # Start building now, so the page that opens after sign-in is already on its way.
        try:
            _start_warm("", "", "")
        except Exception:  # noqa: BLE001 - the next page load starts it anyway
            pass


def _eager_builder_ids() -> list[str]:
    """Страны (как `cid` страницы), у которых в сохранённых черновиках есть кампании (ACL-2672).

    Их билдер рисуется на странице сразу: дерево в ящике, «Publish all» и счётчики
    читают формы со страницы, и страна с черновиками не должна оказаться «пустой»
    только потому, что её не открывали. Остальным достаточно строк аккаунтов.
    Ключ формы в `keep` — `<cid>|<аккаунт>`."""
    from src.web import builder_drafts as _bd

    try:
        data = ((_bd.load().get("keep") or {}).get("data")) or {}
    except Exception:  # noqa: BLE001 - нечитаемые черновики не должны ронять страницу
        return []
    forms = data.get("forms") if isinstance(data, dict) else None
    out: set[str] = set()
    for key, entry in (forms.items() if isinstance(forms, dict) else []):
        if isinstance(entry, dict) and entry.get("campaigns"):
            out.add(str(key).split("|", 1)[0])
    return sorted(out)


def _render_builder_panel(country: dict, *, report: dict, compare, account_preflight: dict,
                          draft_status: dict, upload_errors: dict | None = None) -> str:
    """Тело билдера одной страны — тот же блок `builder_panel`, что стоит на странице (ACL-2672)."""
    tpl = templates.env.get_template("report.html")
    ctx = tpl.new_context({
        "c": country,
        "cid": _anchor_slug(country.get("country", "")),
        "report": report,
        "is_fallback_mode": bool(report.get("is_fallback_mode")),
        "compare": compare,
        "account_preflight": account_preflight,
        "draft_status": draft_status,
        "upload_errors": upload_errors or {},
        "lazy_builders": False,
    })
    return "".join(tpl.blocks["builder_panel"](ctx))


def _render_report(
    request: Request,
    *,
    upload_errors: dict[str, dict[str, list[str]]] | None = None,
    date_from: str = "",
    date_to: str = "",
    span: str = "",
    compare: str = "",
    cmp_from: str = "",
    cmp_to: str = "",
) -> HTMLResponse:
    try:
        report, _df, warnings = get_cached_report()
    except FileNotFoundError as e:
        if _needs_bi_sign_in(e):
            from src.analysis_agent import connection_settings as cs

            return templates.TemplateResponse(
                request,
                "error.html",
                {"request": request, "title": "Connect statistics", "onboarding": True,
                 "auto_sign_in": cs.has_google_token()},
                status_code=200,
            )
        # ACL-2607: first run with no stats data - the page offers the Connections
        # sign-in, because that is how a fresh computer gets its BI credentials.
        return templates.TemplateResponse(
            request,
            "error.html",
            {"request": request, "title": "No data file", "message": _no_data_message(e),
             "connect": True},
            status_code=200,
        )
    except ValueError as e:
        return templates.TemplateResponse(
            request,
            "error.html",
            {"request": request, "title": "Statistics format problem", "message": str(e)},
            status_code=200,
        )

    # Период выбирается один раз на всю страницу: карта аккаунтов, обзор
    # стран и рекомендации должны говорить об одних и тех же днях. Раньше он
    # менял только карту, и две секции рядом отвечали на разные вопросы,
    # выглядя одинаково достоверно.
    date_from, date_to = resolve_period(_df, date_from.strip(), date_to.strip(), span.strip())
    # Стартовые цели не зависят от выбранных дней — те же страны, что
    # сохранит первая правка (_goal_countries_now).
    goal_seed = _my_goal_countries(report)
    base_report = report
    try:
        report = report_for_period(report, _df, date_from, date_to)
    except PeriodReportError as exc:
        return templates.TemplateResponse(
            request,
            "error.html",
            {"request": request, "title": "Period calculation failed", "message": str(exc)},
            status_code=503,
        )

    # Period reports are cached. Local links belong to this render, otherwise
    # removed accounts remain in the cached builder on subsequent requests.
    from copy import deepcopy
    report = deepcopy(report)
    # До сборки списка аккаунтов ниже: добавленные должны получить и проверку
    # готовности, и строку в билдере, а не одно из двух.
    _add_linked_accounts_to_builder(report)
    _drop_other_buyers_builder_rows(report)
    _drop_builder_hidden_rows(report)
    _enrich_country_overview(report)
    period_cmp, compare_note = _build_compare(
        base_report, _df, date_from, date_to, span.strip(),
        compare.strip(), cmp_from.strip(), cmp_to.strip())
    ref_opts = _load_ref_options()

    # Collect all account labels from open_recs across all countries
    all_account_labels: list[str] = []
    for c in report.get("countries", []):
        for label in (c.get("open_recs") or {}).keys():
            if label not in all_account_labels:
                all_account_labels.append(label)

    account_preflight = _build_account_preflight(all_account_labels)
    draft_status = _load_draft_status()
    # Один раз: карту читают и шаблон, и боковой список стран.
    _account_map_view = _build_account_map_view(report, _df, date_from, date_to, span)
    # ACL-3248: снимки своих назначенных аккаунтов на хаб — в фоне, страница их не ждёт; без ключа ничего.
    try:
        from src.web import account_snapshot

        if not _account_map_view.get("accounts_unavailable"):   # ACL-3526: пустая карта без Hub — не снимок
            account_snapshot.schedule(_account_map_view, _df)
    except Exception:  # noqa: BLE001 - отправка снимков никогда не ломает Home
        logging.getLogger(__name__).exception("Account snapshots could not start.")

    # {country_slug: {account_alias: account_label}} — lets client JS resolve the
    # "Account Alias" strings shown in Combos/CM-drill rows to the accordion key
    # (account_label) the Campaign Builder actually keys its UI on.
    account_alias_map: dict[str, dict[str, str]] = {}
    for c in report.get("countries", []):
        cid = _anchor_slug(c.get("country", ""))
        alias_map: dict[str, str] = {}
        for acc in c.get("account_rows") or []:
            alias = acc.get("alias")
            label = acc.get("account_label")
            if alias and label:
                alias_map[alias] = label
        account_alias_map[cid] = alias_map

    goals_view = _build_goals_view(report, goal_seed)
    return templates.TemplateResponse(
        request,
        "report.html",
        {
            "request": request,
            "report": report,
            "warnings": warnings,
            "built_at": cache_built_at(),
            "upload_errors": upload_errors or {},
            "ref_options": ref_opts,
            "ref_options_json": ref_opts,
            "account_preflight": account_preflight,
            "account_preflight_json": account_preflight,
            "account_alias_map_json": account_alias_map,
            # ACL-2780: байер, чьи черновики билдера показывает страница.
            "builder_buyer": _builder_buyer_scope(),
            # ACL-2672: билдер страны строится при первом открытии; сразу целиком — только
            # у стран, где на сервере уже лежат черновики.
            "lazy_builders": True,
            "eager_builder_ids": _eager_builder_ids(),
            "draft_status": draft_status,
            "mlx_labels": mlx_instance_labels(),
            "installed_release": _installed_release(),
            "release_badge": _release_badge(),
            "account_map": _account_map_view,
            "accounts_revision": _account_map_view.get("accounts_revision", ""),
            "sidebar_countries": _sidebar_countries(report, _account_map_view),
            # ACL-1827: плитки «Вы / Другие» над картой аккаунтов на Home.
            "home_kpis": _home_kpis(report),
            "period": {"date_from": date_from, "date_to": date_to, "span": span},
            # ACL-110: сравнение с другим периодом (None — не включено).
            "compare": period_cmp,
            "compare_note": compare_note,
            # Только проверенное: сырое значение из адреса попало бы в разметку календаря.
            "compare_pick": ({"mode": period_cmp.mode, "date_from": period_cmp.date_from,
                              "date_to": period_cmp.date_to} if period_cmp else {}),
            "period_owner": _period_owner(report),
            "goals": goals_view,
            # ACL-1799: цель страны (My Goals) для Country Workbench — отдельным
            # числом, не смешанным с порогом из benchmarks и результатом пиров.
            "cw_goals": _workbench_goals(goals_view),
            # ACL-1761: кнопка «Check plan (no writes)» в билдере — только при api.
            "fb_backend": _fb_backend(),
            # ACL-1819: общая таблица правил pre-flight audit (та же, что у сервера).
            "preflight_rules_json": _preflight_rules(),
            # ACL-1443: пояс и валюта кабинетов из кэша чтений (без вызовов Meta) для полей Lifetime.
            "account_facts_json": _account_facts_for_page(),
            # ACL-1448: пояс команды (Израиль), в котором билдер принимает Start/End и сетку Lifetime.
            "team_timezone": _team_timezone(),
            # ACL-1807: допустимые Meta цели/CTA/destination из реестра (только ga).
            "meta_caps_json": _meta_capabilities(),
        },
    )


def _facts_of_reading(reading) -> dict:
    """Пояс и валюта кабинета из кэшированного чтения; пустой словарь, если пояса нет (ACL-1443)."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from src.fb_api.creator import ZERO_DECIMAL

    zone_name = str(getattr(reading, "timezone", "") or "").strip()
    if not zone_name:
        return {}
    try:
        offset = datetime.now(ZoneInfo(zone_name)).utcoffset().total_seconds() / 3600
    except Exception:  # noqa: BLE001 - незнакомое имя пояса: пояс не известен
        return {}
    currency = str(getattr(reading, "currency_code", "") or "").strip().upper()
    return {"currency": currency, "timezone_name": zone_name, "timezone_offset_hours_utc": offset,
            "zero_decimal": currency in ZERO_DECIMAL}


def _team_timezone() -> str:
    from src.fb_api.team_time import team_timezone

    return team_timezone()


def _account_facts_for_page() -> dict:
    """{метка аккаунта: факты}; нет факта - нет ключа. Только кэш, Meta не трогаем."""
    try:
        from src.analysis_agent import account_spend

        found = {label: _facts_of_reading(r) for label, r in account_spend.latest_readings().items()}
        return {k: v for k, v in found.items() if v}
    except Exception:  # noqa: BLE001 - страница не должна падать из-за кэша
        return {}


def _meta_capabilities() -> dict:
    """Допустимые значения из реестра правил Meta; сбой реестра форму не ломает."""
    try:
        from src.campaign_bridge import meta_rules

        return meta_rules.capabilities()
    except Exception:
        import logging

        logging.getLogger(__name__).exception("Meta rules capabilities unavailable; builder is not restricted by them")
        return {}


def _preflight_rules() -> dict:
    from src.fb_api import preflight_rules

    return preflight_rules.export_rules()


def _fb_backend() -> str:
    try:
        from src.web import publish_api

        return publish_api.backend()
    except Exception:  # pragma: no cover - кнопка не важнее страницы
        return "api"




def _account_status(account: str) -> dict:
    """Последнее известное состояние кабинета, прочитанное с него самого."""
    try:
        from src.analysis_agent import account_spend

        return account_spend.get_status(account)
    except Exception:  # pragma: no cover - карта важнее одной колонки
        return {}


def _account_tail(name: str) -> str:
    """Последние три знака имени — то, чем аккаунты различают на слух.

    Книга знает аккаунт как `FacebookMKTOBFLX84`, Multilogin — как
    `KLD_BFL_X84`. Общего у них ровно хвост, и именно им человек называет
    аккаунт вслух: «икс восемьдесят четыре». Поиск профиля на этой же странице
    давно устроен так же — «last letters: X84».
    """
    import re as _re

    core = _re.sub(r"[^A-Za-z0-9]", "", name or "")
    return core[-3:].upper() if len(core) >= 3 else ""


#: ACL-1824: id рекламного кабинета в конце подписи — не короче 8 цифр.
#: Короткий числовой хвост (`Acme_123`) — часть имени, а не id кабинета.
_ID_SUFFIX_MIN_DIGITS = 8
_ID_SUFFIX_RE = re.compile(r"^(?P<alias>.+?)_(?P<digits>\d{%d,})$" % _ID_SUFFIX_MIN_DIGITS)


def _rows_counted_once(rows: list) -> list:
    """Строки страны для итогов: один алиас книги — один раз.

    ACL-1824: `Facebook_5265_<id>` и `Facebook_5265` оба сводятся к одному
    алиасу книги и показывают одни и те же числа. Строки остаются обе, а в
    итог страны идёт только одна — предпочтительно та, что названа алиасом.
    """
    seen: dict = {}
    for r in rows:
        if not r.get("has_data"):
            continue
        key = _account_key(r.get("workbook_alias") or r.get("account"))
        cur = seen.get(key)
        if cur is None or (cur.get("workbook_alias") and not r.get("workbook_alias")):
            seen[key] = r
    keep = {id(r) for r in seen.values()}
    return [r for r in rows if not r.get("has_data") or id(r) in keep]


def _alias_without_id_suffix(label: str, known) -> str:
    """Имя из книги для подписи `<имя>_<id кабинета>` — или пусто.

    Берётся только единственное имя: два разных алиаса в книге — это не
    «выберем первое», а отказ, как и у хвостовой догадки.

    ACL-1377: книга пишет то же имя и без подчёркиваний — `Facebook6540` для
    `Facebook_6540_<id>`. Сжатый ключ (только буквы и цифры) — второй шаг,
    после точного: если книга знает имя с подчёркиванием, берётся оно.
    """
    m = _ID_SUFFIX_RE.match((label or "").strip())
    if not m:
        return ""
    want = _account_key(m.group("alias"))
    if not want:
        return ""
    hits = {str(a).strip() for a in known if _account_key(a) == want}
    if not hits:
        compact = _compact_account_key(m.group("alias"))
        if compact:
            hits = {str(a).strip() for a in known if _compact_account_key(a) == compact}
    return next(iter(hits)) if len(hits) == 1 else ""


def _compact_account_key(name) -> str:
    """`account_key` без разделителей: `Facebook_6540` и `Facebook6540` равны (ACL-1377)."""
    key = _account_key(name)
    if re.match(r"rule\d+:", key):
        return ""  # ключ по явному правилу имён не сжимаем: rule1:0x и rule10:x разные
    return re.sub(r"[^0-9a-z]", "", key)


def _is_facebook_label(name) -> bool:
    """Имя Facebook-аккаунта: `Facebook…` в книге или `KLD_…` из Multilogin."""
    n = str(name or "").strip().casefold()
    return n.startswith("facebook") or n.startswith("kld_")


def _alias_by_tail(label: str, known: dict) -> str:
    """Имя из книги для подключённого аккаунта — или пусто.

    Совпадение принимается только единственное. Два имени с одним хвостом —
    это не «выберем первое»: подставленное наугад число выглядит точно так же,
    как правильное, и проверить его человеку будет нечем.
    """
    # Явное правило имён побеждает догадку по хвосту и не считается догадкой.
    from src.analysis_agent.account_names import exact_alias, has_own_name

    exact = exact_alias(label, known)
    if exact:
        return exact
    if has_own_name(label, known):
        return ""  # своё имя в книге есть — альтернатива не нужна
    # ACL-2863: хвост — только от собственного имени (первое слово, без
    # пометки « - Имя Фамилия»), и в нём обязана быть цифра: хвост из одних
    # букв — это чьё-то имя или бренд, а не номер аккаунта.
    from src.analysis_agent.analyze_fb_stats import normalize_account_alias

    # Имя уже в стиле книги (`FacebookDoc446 - …`) — догадка по хвосту не нужна
    # и ошибается: цепляет чужую серию (Doc405 → FacebookMKTO1405). Хвостом
    # пользуются только имена Multilogin (`KLD_…`); суффикс id — как прежде.
    if str(label or "").strip().casefold().startswith("facebook"):
        return _alias_without_id_suffix(label, known)
    tail = _account_tail(normalize_account_alias(label))
    if not tail or not any(ch.isdigit() for ch in tail):
        return ""
    label_is_fb = _is_facebook_label(label)
    # Само имя из кандидатов исключается: свой хвост у него, разумеется,
    # единственный, и аккаунт «совпадал» сам с собой — на экране появлялась
    # подпись «= KLD_BFL_X01», объясняющая ровно ничего.
    hits = [
        a for a in known
        if _account_tail(a) == tail and a.casefold() != (label or "").casefold()
        # ACL-2863: Facebook-аккаунт не берёт числа чужой платформы (Taboola_…).
        and (not label_is_fb or _is_facebook_label(a))
    ]
    if hits:
        return hits[0] if len(hits) == 1 else ""
    # ACL-1824: суффикс id — только последняя попытка; прежнее совпадение
    # по хвосту и отказ при его неоднозначности сохраняют приоритет.
    return _alias_without_id_suffix(label, known)


#: ACL-1729: индекс алиасов книги по странам — один слот на одну книгу.
#: Держим сильную ссылку на df, поэтому совпадение по `is` надёжно (id() мог бы
#: переиспользоваться); новая книга из кэша отчёта сбрасывает индекс.
_ALIAS_INDEX: dict = {"df": None, "rules": None, "by_country": {}}
_ALIAS_INDEX_LOCK = threading.Lock()


def _account_key(name) -> str:
    from src.analysis_agent.account_names import account_key

    return account_key(name)


def _country_alias_index(df, country: str):
    """{"names": отсортированные алиасы, "keys": множество account_key} или None.

    None — в книге нет строк этой страны (как `sub.empty` раньше).
    """
    # Ключи зависят от правил имён: правка config/account_name_rules.json
    # (горячая перезагрузка ACL-1653) обязана сбросить и индекс.
    from src.analysis_agent import account_names

    account_names._snapshot()
    rules_stamp = account_names._CACHE["stamp"]
    with _ALIAS_INDEX_LOCK:
        if _ALIAS_INDEX["df"] is not df or _ALIAS_INDEX["rules"] != rules_stamp:
            _ALIAS_INDEX["df"] = df
            _ALIAS_INDEX["rules"] = rules_stamp
            _ALIAS_INDEX["by_country"] = {}
        cache = _ALIAS_INDEX["by_country"]
        if country in cache:
            return cache[country]
    sub = df[df["Country Final"] == country] if "Country Final" in df.columns else df
    if sub.empty:
        idx = None
    else:
        col = sub["Account Alias"]
        names = sorted({str(a).strip() for a in col.dropna().unique() if str(a).strip()})
        keys = {_account_key(v) for v in col.fillna("").astype(str).unique()}
        idx = {"names": names, "keys": keys}
    with _ALIAS_INDEX_LOCK:
        if _ALIAS_INDEX["df"] is df and _ALIAS_INDEX["rules"] == rules_stamp:
            _ALIAS_INDEX["by_country"][country] = idx
    return idx


def workbook_alias_for(df, country: str, label: str) -> str:
    """Имя, под которым книга знает подключённый аккаунт.

    Подключённый носит имя из Multilogin (`KLD_BFL_X01`), книга — своё
    (`FacebookMKTOBFLX01`). Общего у них только хвост.

    Одно место на обе надобности — числа в карте и раскрытие объявлений под
    строкой. Пока перевод имени жил только в карте, числа находились, а
    раскрытие приходило пустым: строка показывала $1,795 и говорила, что
    объявлений нет. Разошедшиеся способы отвечать на один вопрос — это не две
    ошибки, а одна, повторённая дважды.
    """
    if df is None or not label:
        return label
    try:
        # ACL-1729: имена и ключи книги по стране считаются один раз на книгу,
        # а не на каждый аккаунт (раньше — проход по ~2M ячеек на вызов).
        idx = _country_alias_index(df, country)
        if idx is None:
            return label
        names = idx["names"]
        # Явное правило имён: если в книге аккаунт записан под другим префиксом
        # (FacebookMKTOBFLB98 для KLD_BFL_B98), отдаём настоящее имя из книги —
        # оно точное, а не догадка.
        from src.analysis_agent.account_names import exact_alias

        exact = exact_alias(label, names)  # "" если своё имя в книге есть
        if exact:
            return exact
        if _account_key(label) in idx["keys"]:
            return label
        return _alias_by_tail(label, names) or label
    except Exception:  # pragma: no cover - перевод имени не должен ронять страницу
        return label


def _workbook_has_account(df, country: str, label: str) -> bool:
    if df is None or "Account Alias" not in df.columns:
        return False
    idx = _country_alias_index(df, country)
    if idx is None:
        return False
    return _account_key(workbook_alias_for(df, country, label)) in idx["keys"]


def _country_code(name: str) -> str:
    """Return 2-letter ISO code for a country name, or uppercase 2-char fallback."""
    if not name:
        return ""
    s = name.strip()
    if len(s) == 2 and s.isupper():
        return s
    return _COUNTRY_CODES.get(s.lower(), s.upper()[:2])


def _abbrev_asset(s: str) -> str:
    """3-letter asset abbreviation.

    1 word  → first 3 chars          ('Amazon' → 'Ama')
    2 words → first 2 of w1 + 1 of w2 ('Aramco Form' → 'ArF')
    3+ words→ first letter of each    ('Zahab AI Form' → 'ZAF')
    """
    words = s.strip().split()
    if not words:
        return ""
    if len(words) == 1:
        return words[0][:3]
    if len(words) == 2:
        return words[0][:2] + words[1][:1]
    return "".join(w[0] for w in words[:3])


def _typed_texts_from_form(form, pfx: str) -> dict | None:
    """ACL-3080: тексты режима Type объявления или None (режим Library, как раньше).

    Списки независимы, по порядку полей 1..N, без пустых строк. Больше 5 строк уходят в слот
    целиком: план откажет вслух (`up to 5 ... per ad`), молча ничего не обрезается.
    """
    if (form.get(pfx + "text_mode") or "").strip() != "typed":
        return None

    def lines(kind: str) -> list[str]:
        # Every numbered field: lines over the limit reach the plan, which refuses them by name.
        numbered = re.compile(re.escape(pfx + kind) + r"(\d+)$")
        found = sorted((int(m.group(1)), key) for key in form.keys() if (m := numbered.match(str(key))))
        out = []
        for _n, key in found:
            value = (form.get(key) or "").strip()
            if value:
                out.append(value)
        return out

    return {"name": (form.get(pfx + "tname") or "").strip(), "bodies": lines("tbody"),
            "headlines": lines("thead"), "descriptions": lines("tdesc")}


def _builder_forms(form) -> dict[str, dict]:
    """ACL-3532: карточки билдера, как их ввели, по итоговым именам кампаний; сбой публикацию не останавливает."""
    try:
        from src.web import build_records

        cards: dict[str, int] = {}
        _parse_build_upload_form(form, cards)
        return build_records.forms_from_post(form, cards)
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).debug("Builder cards were not read for the build record", exc_info=True)
        return {}


def _parse_build_upload_form(form, cards: dict[str, int] | None = None) -> tuple[str, str, list[dict]]:
    """Parse campaign builder form.

    `cards`, when given, receives {final campaign name: number N of its `camp_N_*` fields}.

    Each campaign card may contain multiple ad rows (camp_N_ad_M_*).
    All ads from the same campaign share the same name → group into one CampaignDraft.
    """
    from datetime import date as _date

    country = (form.get("country") or "").strip()
    account_label = (form.get("account_label") or "").strip()
    tracking_link = (form.get("tracking_link") or "").strip()
    try:
        camp_count = int(form.get("camp_count") or 0)
    except (TypeError, ValueError):
        camp_count = 0

    slots: list[dict] = []
    ddmm = _date.today().strftime("%d.%m")
    country_val = _country_code(country)

    def _set_fields(idx: int, k: int) -> dict:
        """Поля уровня набора. Набор 0 живёт под прежними именами `camp_N_*`, остальные -
        под `camp_N_adset_K_*` (ACL-1768); значения читаются одинаково."""
        pfx = f"camp_{idx}_" if k == 0 else f"camp_{idx}_adset_{k}_"
        # ACL-1775: место конверсии набора; нет поля (RPA, старая страница) - сайт.
        destination = (form.get(pfx + "destination") or "website").strip().lower()
        # ACL-1767 (только API-бэкенд): поля набора. Пусто = ключа в слоте нет, и
        # прежние черновики не меняются ни байтом. Незнакомое значение уходит как есть,
        # а план откажет вслух, молча в умолчание оно не превращается.
        gender_val = (form.get(pfx + "gender") or "").strip().lower()
        if gender_val == "all":
            gender_val = ""
        device_val = (form.get(pfx + "device") or "").strip().lower()
        if device_val == "all":
            device_val = ""
        placements = None
        raw_placements = form.get(pfx + "placements")
        if raw_placements:
            try:
                placements = json.loads(raw_placements)
                if placements is None:
                    placements = {"mode": "invalid"}
            except (TypeError, ValueError):
                placements = {"mode": "invalid"}  # незнакомое значение не становится умолчанием
        return {
            "placements": placements,
            "targeting": (form.get(pfx + "targeting") or "").strip(),
            "os": (form.get(pfx + "os") or "All").strip(),
            "age": (form.get(pfx + "age") or "35").strip(),
            # Пусто — это ответ, а не пропуск: язык сняли намеренно, и правило по
            # стране подставится при обогащении только если поле не трогали.
            "language": (form.get(pfx + "language") or "").strip(),
            "language_provided": (pfx + "language") in form,
            "destination": destination,
            "gender": gender_val,
            "device": device_val,
            "os_min": (form.get(pfx + "os_min") or "").strip(),
            "start_time": (form.get(pfx + "start_time") or "").strip(),
            "languages": [x.strip() for x in (form.get(pfx + "languages") or "").split(",") if x.strip()],
            "adset_name": (form.get(f"camp_{idx}_adset_{k}_name") or "").strip(),
            "pixel": (form.get(f"camp_{idx}_adset_{k}_pixel") or "").strip(),
        }

    camp_spans: list[tuple[str, int, int, list[str]]] = []
    card_at: dict[int, int] = {}                   # первый слот кампании -> номер её карточки
    for idx in range(camp_count):
        asset_val = _abbrev_asset((form.get(f"camp_{idx}_asset") or "").strip())
        budget    = (form.get(f"camp_{idx}_budget") or "").strip()
        name      = (form.get(f"camp_{idx}_name") or "").strip()
        camp_link = (form.get(f"camp_{idx}_tracking_link") or "").strip()    # ACL-3535: the campaign's own link
        first_set = _set_fields(idx, 0)
        targeting, os_val, age_val = first_set["targeting"], first_set["os"], first_set["age"]

        try:
            ad_count = int(form.get(f"camp_{idx}_ad_count") or 1)
        except (TypeError, ValueError):
            ad_count = 1
        # ACL-1768: сколько наборов; нет поля (старая страница, RPA) - один.
        try:
            adset_count = max(1, int(form.get(f"camp_{idx}_adset_count") or 1))
        except (TypeError, ValueError):
            adset_count = 1
        # Ошибки формы этой кампании: уходят в слот и становятся ошибками черновика (отказ вслух).
        form_errors: list[str] = []
        first_slot = len(slots)
        # ACL-1443 (только API-бэкенд): lifetime-бюджет, срок и расписание кампании. Нет поля или пусто - daily,
        # и слоты остаются прежними ни байтом. ACL-1448: время и сетка - по поясу команды (Израиль), в пояс
        # кабинета их переводит бэкенд при плане и сборке.
        budget_type = (form.get(f"camp_{idx}_budget_type") or "").strip().lower()
        if budget_type not in ("", "daily", "lifetime"):
            form_errors.append(f"Unknown budget type {budget_type!r} (use Daily or Lifetime)")
        life_start = (form.get(f"camp_{idx}_start_time") or "").strip()
        life_end = (form.get(f"camp_{idx}_end_time") or "").strip()
        schedule: list = []
        raw_schedule = (form.get(f"camp_{idx}_schedule") or "").strip()
        if raw_schedule:
            try:
                parsed = json.loads(raw_schedule)
                if not isinstance(parsed, list):
                    raise ValueError("not a list")
                schedule = parsed
            except (TypeError, ValueError):
                form_errors.append("The ad schedule could not be read; clear it or set it again")
        # ACL-3023: байер правил сетку руками - план не приводит её к норме 15:00-02:00 каждый день.
        schedule_by_hand = (form.get(f"camp_{idx}_schedule_hand") or "").strip() == "1"

        # Build auto-name from campaign-level fields if not set
        if not name:
            # Use first ad's creative type for name
            first_ctype = (form.get(f"camp_{idx}_ad_0_creative_type") or "Image").strip()
            name = "_".join(p for p in [country_val, asset_val, os_val, first_ctype, targeting, age_val, ddmm] if p)
        if not name:
            continue

        # Объявление -> набор: `camp_N_ad_M_adset`; нет поля - набор 0.
        ads_by_set: dict[int, list[int]] = {k: [] for k in range(adset_count)}
        for a_idx in range(ad_count):
            # Нет ключа - набор 0 (старые формы); есть, но не целое в [0, число наборов) - отказ,
            # объявление не угадывается в набор 0 и новый набор не придумывается.
            key = f"camp_{idx}_ad_{a_idx}_adset"
            if key not in form:
                k = 0
            else:
                from src.fb_ads_rpa.build_draft import bad_adset_message, parse_adset_index
                raw_k = form.get(key)
                k = parse_adset_index(raw_k, adset_count)
                if k is None:
                    form_errors.append(bad_adset_message(a_idx + 1, raw_k))
                    continue
            ads_by_set.setdefault(k, []).append(a_idx)

        for k in sorted(ads_by_set):
            sf = first_set if k == 0 else _set_fields(idx, k)
            destination = sf["destination"]
            # Набор без объявлений не пропадает молча: слот без объявления, план откажет вслух.
            ad_idxs = ads_by_set[k] or [None]
            for a_idx in ad_idxs:
                slot = {
                    "name": name,
                    "targeting": sf["targeting"],
                    "os": sf["os"],
                    "age": sf["age"],
                    "budget": budget,
                    "asset": asset_val,
                    "tracking_link": camp_link or tracking_link,
                    "tracking_link_provided": bool(camp_link) or "tracking_link" in form,
                    "language": sf["language"],
                    "language_provided": sf["language_provided"],
                }
                if a_idx is None:
                    slot.update({"creative_type": "Image", "creative_id": "", "creative_file": "",
                                 "copy": "", "no_ad": True})
                else:
                    creative_type = (form.get(f"camp_{idx}_ad_{a_idx}_creative_type") or "Image").strip()
                    creative_file = (form.get(f"camp_{idx}_ad_{a_idx}_creative_file") or "").strip()
                    copy          = (form.get(f"camp_{idx}_ad_{a_idx}_copy") or "").strip()
                    # ACL-1344: необязательный второй вариант основного текста —
                    # название записи библиотеки текстов, как у `copy`.
                    copy2         = (form.get(f"camp_{idx}_ad_{a_idx}_copy2") or "").strip()
                    # Legacy single-ad fallback (forms submitted before multi-ad upgrade)
                    if not creative_file and a_idx == 0:
                        creative_file = (form.get(f"camp_{idx}_creative_file") or "").strip()
                    if not copy and a_idx == 0:
                        copy = (form.get(f"camp_{idx}_copy") or "").strip()
                    slot.update({
                        "creative_type": creative_type,
                        "creative_id": (form.get(f"camp_{idx}_creative_id") or "").strip(),
                        "creative_file": creative_file,
                        "copy": copy,
                    })
                    # ACL-1774 (только API-бэкенд): тексты 3-5 и вертикальный файл Stories/Reels.
                    copy_more = [(form.get(f"camp_{idx}_ad_{a_idx}_copy{n}") or "").strip()
                                 for n in (3, 4, 5)]
                    while copy_more and not copy_more[-1]:
                        copy_more.pop()
                    # ACL-3080: режим Type - тексты набраны в карточке; поля библиотеки игнорируются.
                    typed = _typed_texts_from_form(form, f"camp_{idx}_ad_{a_idx}_")
                    if typed is not None:
                        slot["copy"] = ""
                        copy2, copy_more = "", []
                        slot["typed_texts"] = typed
                    file_vertical = (form.get(f"camp_{idx}_ad_{a_idx}_creative_file_vertical") or "").strip()
                    # Ключ — только у объявлений со вторым текстом: остальные слоты
                    # (и записанные из них задания) остаются прежними.
                    if copy2:
                        slot["copy2"] = copy2
                    if copy_more:
                        slot["copy_more"] = copy_more
                    if file_vertical:
                        slot["creative_file_vertical"] = file_vertical
                    cta_val = (form.get(f"camp_{idx}_ad_{a_idx}_cta") or "").strip().upper()
                    if cta_val and cta_val != "LEARN_MORE":
                        slot["cta"] = cta_val
                    if destination == "instant_form":
                        slot["lead_form_id"] = (form.get(f"camp_{idx}_ad_{a_idx}_form_id") or "").strip()
                        # ACL-1776: шаблон формы (создаёт робот при публикации); ключ есть только при выборе шаблона.
                        template = (form.get(f"camp_{idx}_ad_{a_idx}_form_template") or "").strip()
                        if template:
                            slot["lead_form_template"] = template
                # ACL-1768: ключи набора только у кампаний с несколькими наборами - слоты
                # одного набора остаются прежними ни байтом.
                if adset_count > 1 or len(ads_by_set) > 1:
                    slot["adset_index"] = k
                    slot["adset_count"] = adset_count
                # Страница - на кампании: ключ есть только когда поле пришло в форме.
                if f"camp_{idx}_page_id" in form:
                    slot["page_id"] = str(form.get(f"camp_{idx}_page_id") or "").strip()
                # Пиксель кампании (поле Pixel рядом со Страницей): пусто = Automatic, ключа нет.
                campaign_pixel = str(form.get(f"camp_{idx}_pixel_id") or "").strip()
                if campaign_pixel:
                    slot["campaign_pixel_id"] = campaign_pixel
                if sf["adset_name"]:
                    slot["adset_name"] = sf["adset_name"]
                if sf["pixel"]:
                    slot["pixel_id"] = sf["pixel"]
                # ACL-1775: Instant Form. Ключи есть только у слотов с формой; значения
                # другого назначения (сайта) не уходят вовсе.
                if destination != "website":
                    # Незнакомое назначение не превращается в сайт молча: уходит как есть,
                    # и план откажет вслух ("Unknown conversion location").
                    slot["destination"] = destination
                for key in ("gender", "languages", "device", "os_min", "start_time", "placements"):
                    if sf[key] or (key == "placements" and sf[key] is not None):
                        slot[key] = sf[key]
                # Keep missing/default fields compatible with older builder submissions.
                bid = str(form.get(f"camp_{idx}_bid_strategy") or "").strip()
                if bid and bid != "LOWEST_COST_WITHOUT_CAP":
                    slot["bid_strategy"] = bid
                    slot["target_cpa"] = str(form.get(f"camp_{idx}_target_cpa") or "").strip()
                if budget_type == "lifetime":
                    # Старт и конец общие на кампанию и главнее старта набора; пояс кабинета добавит бэкенд.
                    slot["budget_type"] = "lifetime"
                    if life_start:
                        slot["start_time"] = life_start
                    if life_end:
                        slot["end_time"] = life_end
                if schedule:
                    # Расписание есть и при daily - план откажет вслух ("needs a lifetime budget").
                    slot["schedule"] = schedule
                    if schedule_by_hand:
                        slot["schedule_by_hand"] = True
                slots.append(slot)
        camp_spans.append((name, first_slot, len(slots), form_errors))
        card_at[first_slot] = idx
    # ACL-3131 (было ACL-1768: отказ): две карточки с одним именем склеили бы наборы друг друга, а квитанция
    # имени отдала бы второй первую кампанию. Билдер сам нумерует вторую («X copy N») и сохраняет номер;
    # здесь - то же правило для старых черновиков, по порядку карточек (повтор даёт те же имена).
    from src.fb_ads_rpa.build_draft import number_twin_names, twin_warning
    built = [span for span in camp_spans if span[1] < span[2]]
    empty = [span[0] for span in camp_spans if span[1] >= span[2]]       # имена без объявлений тоже заняты
    for (name, start, end, _errs), new in zip(built, number_twin_names([span[0] for span in built], empty)):
        if new != name:
            for slot in slots[start:end]:
                slot["name"] = new
            slots[start]["form_warnings"] = [twin_warning(name, new)]
    for name, start, end, errs in camp_spans:
        if errs and start < end:
            slots[start]["form_errors"] = list(dict.fromkeys(errs))
    if cards is not None:
        cards.update({slots[start]["name"]: idx for start, idx in card_at.items() if start < len(slots)})
    # Return the ISO code, not the raw form value ("Costa Rica"). Confirmed
    # live 2026-07-30: the full name leaked into draft.country, where both
    # the GCC/LatAm language rule and the Excel Countries lookup expect
    # 2-letter codes — so draft.language came out empty and the audience
    # Language step was silently SKIPPED on every dashboard run (while CLI
    # runs, always invoked with --country CR, kept setting it). Telemetry
    # made this visible: dashboard runs had no `languages` row at all.
    return country_val or country, account_label, slots


def _page_ready(date_from: str, date_to: str, span: str) -> bool:
    """Готова ли страница без ожидания: отчёт и отчёт за её период в памяти.

    Только дешёвые проверки (stat книги, словари) — вызывается из цикла.
    """
    try:
        warm = peek_cached_report()
        if warm is None:
            return False
        report, df, _warnings = warm
        date_from, date_to = resolve_period(df, date_from.strip(), date_to.strip(), span.strip())
        if not (date_from or date_to) or df is None:
            return True
        return _period_cached(report, date_from, date_to)
    except Exception:
        return False


def _warm_page(date_from: str, date_to: str, span: str, my_cm: str) -> None:
    """Фоновая сборка ровно того, что нужно странице: отчёт и её период."""
    progress = background_progress_callback()
    report, df, _warnings = get_cached_report(my_cm=my_cm, progress=progress)
    progress("preparing")
    date_from, date_to = resolve_period(df, date_from.strip(), date_to.strip(), span.strip())
    report_for_period(report, df, date_from, date_to)


def _start_warm(date_from: str, date_to: str, span: str) -> None:
    from config import signed_in
    from src.web.buyer import get_selected_cm

    my_cm, person = get_selected_cm(), signed_in.current()

    def build() -> None:
        with signed_in.person_scope(person):     # ACL-3603: the build thread does not inherit the request's person
            _warm_page(date_from, date_to, span, my_cm)

    start_background_build(build, token=(date_from, date_to, span, my_cm))


# ── ACL-2207: the last finished page on disk ───────────────────────────
#
# The report cache lives in memory, so every restart used to cost minutes of
# "getting your dashboard ready". The page that was last rendered is kept in
# the machine config folder (src/web/report_store.py) and shown at once after
# a restart - marked "from cache" when nothing changed, OUTDATED when the code,
# the data or the number-changing settings are not the ones it was built with.
# The live report is still rebuilt in the background; once it is ready the
# in-memory path below serves it, so template edits keep their no-restart
# behaviour.
_STORE_SETTING_ENV = (
    "BI_CURRENCY", "STATS_CURRENCY", "BI_TIMEZONE", "STATS_TIMEZONE",
    "BI_DAY_BOUNDARY", "STATS_DAY_BOUNDARY",
)


def _file_stamp(path) -> list:
    try:
        st = os.stat(path)
        return [st.st_mtime_ns, st.st_size]
    except OSError:
        return []


def _store_code_key() -> dict:
    import hashlib

    release = _installed_release()
    digest = hashlib.sha256()
    try:
        for item in sorted(_TEMPLATES_DIR.rglob("*")):
            if item.is_file() and item.suffix in (".html", ".css", ".js"):
                digest.update(
                    f"{item.relative_to(_TEMPLATES_DIR).as_posix()}|{_file_stamp(item)}".encode()
                )
    except OSError:
        pass
    return {
        "version": release.get("sha") or release.get("tag") or "unknown",
        "templates": digest.hexdigest()[:16],
    }


def _store_settings_key() -> dict:
    import hashlib

    from config.paths import get_ad_account_map_path

    hidden: list[str] = []
    try:
        from src.web import user_accounts

        hidden = sorted(user_accounts.removed_keys())
    except Exception:  # noqa: BLE001 - unreadable list: the digest below still changes
        hidden = ["unreadable"]
    try:
        from src.web import builder_hidden

        hidden.append("builder:" + builder_hidden.stamp())
    except Exception:  # noqa: BLE001
        hidden.append("builder:unreadable")
    try:
        account_map = _file_stamp(get_ad_account_map_path())
    except Exception:  # noqa: BLE001
        account_map = []
    return {
        "env": {name: (os.environ.get(name) or "").strip() for name in _STORE_SETTING_ENV},
        "hidden": hashlib.sha256(chr(10).join(hidden).encode("utf-8")).hexdigest()[:16],
        "account_map": account_map,
    }


def _store_key(source) -> dict:
    return {"code": _store_code_key(), "source": source, "settings": _store_settings_key()}


def _store_inputs(date_from: str, date_to: str, span: str, compare: str,
                  cmp_from: str, cmp_to: str) -> dict:
    from config import signed_in
    from src.web.buyer import get_selected_cm

    person = signed_in.tag()
    return {
        **({"person": person} if person else {}),      # ACL-3603: a saved page belongs to one person
        "cm": get_selected_cm() or "", "date_from": date_from.strip(), "date_to": date_to.strip(),
        "span": span.strip(), "compare": compare.strip(),
        "cmp_from": cmp_from.strip(), "cmp_to": cmp_to.strip(),
    }


def _stored_page(inputs: dict):
    """The saved page for this view with what changed since, or None. Pool thread only."""
    try:
        if _web_child.is_web_child() or not report_store.enabled():
            return None
        return report_store.load(inputs, _store_key(verified_source_key()))
    except Exception:  # noqa: BLE001 - a damaged store must never block the page
        return None


def _render_and_remember(request: Request, inputs: dict, **kwargs) -> HTMLResponse:
    """Render the live page and keep it on disk if it was built from one state."""
    try:
        before = None if _web_child.is_web_child() else _store_key(entry_source_key())
    except Exception:  # noqa: BLE001
        before = None
    from src.web.buyer import rendering_cm

    with rendering_cm(inputs["cm"]):
        response = _render_report(request, **kwargs)
    try:
        template = getattr(response, "template", None)
        if (
            before is not None and response.status_code == 200
            and getattr(template, "name", "") == "report.html"
            and _store_key(entry_source_key()) == before  # the data did not move meanwhile
        ):
            body = bytes(response.body).decode("utf-8")
            threading.Thread(
                target=report_store.save, args=(inputs, before, body),
                name="acl-report-store", daemon=True,
            ).start()
    except Exception:  # noqa: BLE001 - the page is already rendered
        pass
    return response


# ACL-2668 #21: последний показанный период по менеджеру. Новые данные BI
# проверяются, когда байер сменил период или сравнение (и по Refresh), а не
# фоновым опросом раз в пять минут.
_PERIOD_FIELDS = ("date_from", "date_to", "span", "compare", "cmp_from", "cmp_to")
_LAST_PERIOD: dict[str, tuple] = {}
_LAST_PERIOD_LOCK = threading.Lock()


def _period_changed(inputs: dict) -> bool:
    """Этот запрос меняет период/сравнение относительно прошлого показа. Без сети."""
    period = tuple(inputs[name] for name in _PERIOD_FIELDS)
    with _LAST_PERIOD_LOCK:
        previous = _LAST_PERIOD.get(inputs["cm"])
        _LAST_PERIOD[inputs["cm"]] = period
    return previous is not None and previous != period


#: ACL-3514: how long the Web page waits for the Hub before it is drawn with the known accounts.
ACCOUNTS_WAIT_S = 4.0


@app.get("/", response_class=HTMLResponse)
async def index(
    request: Request, date_from: str = "", date_to: str = "", span: str = "",
    compare: str = "", cmp_from: str = "", cmp_to: str = "",
) -> HTMLResponse:
    if _builder_access.enabled() and not compare:
        # ACL-3514: Home and the Builder are drawn once, so the assignments come first. A slow Hub does not hold the page.
        try:
            await asyncio.wait_for(asyncio.shield(asyncio.to_thread(_builder_access.refresh)), ACCOUNTS_WAIT_S)
        except Exception:  # noqa: BLE001 - the page opens with what is known; the tab asks again itself
            logging.getLogger(__name__).info("ACL-3514: accounts were not refreshed before the page")
    inputs = _store_inputs(date_from, date_to, span, compare, cmp_from, cmp_to)
    if _period_changed(inputs) and bi_stats.bi_enabled():
        # Смена периода — событие байера: спросить BI о новых данных в пуле
        # (ограниченное ожидание). Новая ревизия меняет ключ, и ниже
        # страница уйдёт в фоновую пересборку, как после Refresh.
        await _in_report_pool(recheck_bi_revision)
    # ACL-1399: холодный отчёт — не держать страницу (и весь сервер) минуту,
    # а сразу ответить и собрать его в фоне. ACL-2207: отвечаем последней
    # сохранённой страницей, если она есть, а не экраном ожидания.
    if not _page_ready(date_from, date_to, span):
        failure = forget_background_error()
        # Only a stat on the loop; the key work (git, BI) happens in the pool
        # and only when there is something to show.
        stored = await _in_report_pool(_stored_page, inputs) if report_store.exists(inputs) else None
        if failure is None and rebuild_deferred() and (stored is not None or report_has_entry()):
            # ACL-2668: memory is short (the 92 % gate) - no rebuild of its own.
            # Show the saved page (or the older report in memory) and let the
            # page ask again; it rebuilds once memory is back.
            if stored is not None:
                return HTMLResponse(report_store.decorate(stored, deferred=True))
        elif failure is None:
            _start_warm(date_from, date_to, span)
            if stored is not None:
                return HTMLResponse(report_store.decorate(stored))
            return templates.TemplateResponse(request, "loading.html", {"request": request})
        if stored is not None:
            # The rebuild failed: keep the last report and say why. The next
            # load starts a new rebuild.
            return HTMLResponse(report_store.decorate(
                stored, error=bi_stats.redact(failure) or "the report could not be rebuilt."))
        # Фоновая сборка упала — рисуем страницу обычным путём: он покажет
        # ту же ошибку по-человечески (нет файла, не тот формат).
    return await _in_report_pool(
        _render_and_remember, request, inputs, date_from=date_from, date_to=date_to,
        span=span, compare=compare, cmp_from=cmp_from, cmp_to=cmp_to,
    )


@app.get("/report/status", include_in_schema=False)
async def report_status(date_from: str = "", date_to: str = "", span: str = "") -> JSONResponse:
    """Для экрана «цифры загружаются»: готово ли, идёт ли, чем кончилось.

    Отвечает сразу — ничего не собирает и не ждёт. Если ни готово, ни идёт
    (например, сборку начал другой период), запускает фоновую сборку сам.
    """
    from src.web.buyer import get_selected_cm

    token = (date_from, date_to, span, get_selected_cm())
    ready = _page_ready(date_from, date_to, span)
    state = background_build_state()
    own_build = state["token"] == token
    error = state["error"] if own_build else None
    deferred = not ready and not state["building"] and not error and rebuild_deferred()
    if not ready and not state["building"] and not error and not deferred:
        _start_warm(date_from, date_to, span)
        state = background_build_state()
        own_build = state["token"] == token
        error = state["error"] if own_build else None
    return JSONResponse({
        "ready": ready,
        "building": state["building"],
        "error": error,
        "built_at": cache_built_at(),
        "stage": "ready" if ready else state["stage"] if own_build else None,
        "waiting": not ready and state["building"] and not own_build,
        "deferred": deferred,
    })


@app.get("/details", response_class=HTMLResponse)
@_off_loop
def details(request: Request) -> HTMLResponse:
    """Return a single <tr><td colspan> fragment of underlying rows.

    HTMX swaps it as `afterend` of the clicked <tr>, so the response MUST
    be a single <tr> with one <td colspan="N"> child or the browser's
    HTML parser foster-parents it out of the table.
    """
    params = dict(request.query_params)
    section = params.pop("section", "")
    country = params.pop("country", "")
    # Раскрытие обязано резать те же дни, что и строка над ним. Пока период
    # менял только страницу, а /details читал весь файл, строка говорила про
    # выбранные шесть дней, а панель под ней — про все тридцать семь, и обе
    # выглядели одинаково достоверно. Для строки, которой в другом отрезке
    # нет, ответ вовсе приходил пустым — и это читалось как «не открывается».
    _p_from = params.pop("date_from", "")
    _p_to = params.pop("date_to", "")
    _p_span = params.pop("span", "")
    # Optional ncols override (used for nested drill-downs, e.g. ads inside CM campaigns)
    ncols_override = params.pop("ncols", None)
    _DRILL_ENABLED = {"optimization", "cm_comparison", "account"}
    if section not in _DRILL_ENABLED:
        ncols = 6
        return templates.TemplateResponse(
            request,
            "_details_fragment.html",
            {
                "request": request,
                "rows": [],
                "ncols": ncols,
                "section": section,
                "country": country,
                "message": "Drill-down not available for this section.",
            },
        )
    try:
        ncols = int(ncols_override) if ncols_override else _NCOLS_BY_SECTION.get(section, 7)
    except (TypeError, ValueError):
        ncols = _NCOLS_BY_SECTION.get(section, 7)
    try:
        _report, df, _warnings = get_cached_report()
        if section == "account" and params.get("account"):
            # Use the same full-workbook identity as the map, then slice dates.
            params["account"] = workbook_alias_for(df, country, params["account"])
        df = _filter_by_period(df, *resolve_period(df, _p_from, _p_to, _p_span))
    except (FileNotFoundError, ValueError):
        # Cache build failed — return a no-op fragment so the table layout
        # stays intact and the user is invited to fix the / page first.
        return templates.TemplateResponse(
            request,
            "_details_fragment.html",
            {
                "request": request,
                "rows": [],
                "ncols": ncols,
                "section": section,
                "country": country,
                "message": "Data unavailable. Reload the page.",
            },
        )

    rows = get_underlying_rows(df, section=section, country=country, **params)
    return templates.TemplateResponse(
        request,
        "_details_fragment.html",
        {
            "request": request,
            "rows": rows,
            "ncols": ncols,
            "section": section,
            "country": country,
            "message": "" if rows else "No matching rows.",
        },
    )


@app.get("/export/assets")
@_off_loop
def export_assets() -> Response:
    """Download an Excel file with asset summary (offer × country) for all countries."""
    import io
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, numbers
    from openpyxl.utils import get_column_letter

    try:
        report, _df, _warnings = get_cached_report()
    except (FileNotFoundError, ValueError) as e:
        return Response(content=str(e), status_code=400, media_type="text/plain")

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Assets"

    # Header style
    hdr_fill = PatternFill("solid", fgColor="1F2937")
    hdr_font = Font(bold=True, color="58A6FF", size=10)
    hdr_align = Alignment(horizontal="center", vertical="center")

    headers = ["Country", "Asset", "Leads", "Deposits", "CR %", "Player Value ($)"]
    for col_idx, h in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col_idx, value=h)
        cell.font = hdr_font
        cell.fill = hdr_fill
        cell.alignment = hdr_align

    # Data rows
    row_idx = 2
    alt_fill = PatternFill("solid", fgColor="161B22")
    num_align = Alignment(horizontal="right")

    for c in report.get("countries", []):
        country = c.get("country", "")
        for asset in c.get("asset_summary", []):
            leads = asset.get("leads", 0)
            deposits = asset.get("deposits", 0)
            cr = round(deposits / leads * 100, 1) if leads > 0 else 0.0
            net = asset.get("net", 0.0)

            fill = alt_fill if row_idx % 2 == 0 else None
            row_data = [country, asset.get("offer", ""), leads, deposits, cr, net]
            for col_idx, val in enumerate(row_data, 1):
                cell = ws.cell(row=row_idx, column=col_idx, value=val)
                if col_idx in (1, 2):
                    # ACL-1342 S10: country/offer приходят из отчёта, не от
                    # нас. Если строка начинается с '=' (например, имя офера
                    # "=1+1"), openpyxl сам решает, что это формула — ровно
                    # по этому признаку, — и Excel её посчитает. Явно
                    # помечаем ячейку текстовой, чтобы значение осталось
                    # буквальной строкой независимо от того, с чего оно
                    # начинается. Числовых столбцов (3–6) это не касается.
                    cell.data_type = "s"
                if fill:
                    cell.fill = fill
                if col_idx >= 3:
                    cell.alignment = num_align
                if col_idx == 5:
                    cell.number_format = '0.0"%"'
                if col_idx == 6:
                    cell.number_format = '#,##0.00'
            row_idx += 1

    # Column widths
    col_widths = [16, 26, 10, 12, 10, 18]
    for i, w in enumerate(col_widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w

    # Auto-filter
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{row_idx - 1}"

    # Freeze header row
    ws.freeze_panes = "A2"

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)

    from datetime import datetime as _dt
    date_str = _dt.now().strftime("%Y-%m-%d")
    filename = f"assets_{date_str}.xlsx"

    return Response(
        content=buf.read(),
        media_type=_MIME_XLSX,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _wants_json(request: Request) -> bool:
    accept = (request.headers.get("accept") or "").lower()
    if "application/json" in accept:
        return True
    return (request.query_params.get("format") or "").lower() == "json"


@app.get("/api/source-vs-account")
@_off_loop
def api_source_vs_account(date_from: str = "", date_to: str = "") -> JSONResponse:
    """ACL-103d: spend from the data source (BI / saved history) and spend read from
    the account, side by side and never merged. The difference is the signal."""
    from src.analysis_agent import bi_compare

    _report, df, _warnings = get_cached_report()
    date_from, date_to = resolve_period(df, date_from.strip(), date_to.strip(), "")
    info = bi_compare.provenance(df.attrs.get("stats_source", "archive"),
                                 bi_compare.period_rows(df, date_from, date_to))
    rows = bi_compare.compare_spend(
        bi_compare.source_spend_by_account(df, date_from, date_to),
        _live_spend(date_from, date_to) if date_from and date_to else {},
        source_context=bi_compare.source_context_by_account(df, date_from, date_to),
    )
    return JSONResponse({"ok": True, "date_from": date_from, "date_to": date_to,
                         "source": info, "rows": rows})


@app.get("/api/machine-paths")
def api_machine_paths() -> JSONResponse:
    """Where this computer keeps the Creatives folder, and the manager label."""
    from src.web import machine_paths
    return JSONResponse({"ok": True, **machine_paths.current()})


@app.post("/api/machine-paths")
async def api_save_machine_paths(request: Request) -> JSONResponse:
    """Change the Creatives folder or the manager label without editing .env.

    ACL-3094: a statistics-file path from an old open tab is ignored - nothing
    is written and the report is not rebuilt; with no other value the answer is
    400 "Nothing to change".
    """
    from src.web import machine_paths
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid JSON body"}, status_code=400)
    if not isinstance(data, dict) or any(
            k in data and not isinstance(data[k], str)
            for k in ("creatives_folder", "manager_name")):
        return JSONResponse({"ok": False, "error": "Expected text values"}, status_code=400)
    if "creatives_folder" not in data and "manager_name" not in data:
        return JSONResponse({"ok": False, "error": "Nothing to change"}, status_code=400)
    try:
        from starlette.concurrency import run_in_threadpool
        # Only by name: an old positional order would put the folder into the name.
        result = await run_in_threadpool(lambda: machine_paths.save(
            creatives_folder=data.get("creatives_folder"), manager=data.get("manager_name")))
    except machine_paths.MachinePathError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return JSONResponse({"ok": True, **result})


@app.get("/api/run-limits")
def api_run_limits() -> JSONResponse:
    """Profile ceiling, heavy-action limit and memory share of this computer (ACL-2293)."""
    from src.web import run_limits
    return JSONResponse({"ok": True, **run_limits.current()})


@app.post("/api/run-limits")
async def api_save_run_limits(request: Request) -> JSONResponse:
    """Change the run limits without a restart; applies to the next start decision."""
    from src.web import run_limits
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid JSON body"}, status_code=400)
    if not isinstance(data, dict) or set(data) - {*run_limits.FIELDS, "reset"}:
        return JSONResponse({"ok": False, "error": "Unknown setting in the request"}, status_code=400)
    if "reset" in data and not isinstance(data["reset"], bool):
        return JSONResponse({"ok": False, "error": "Expected true or false for reset"}, status_code=400)
    try:
        from starlette.concurrency import run_in_threadpool
        result = await run_in_threadpool(
            lambda: run_limits.save(data.get("ceiling"), data.get("memory_max_used_pct"),
                                    reset=bool(data.get("reset"))))
    except run_limits.RunLimitError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return JSONResponse({"ok": True, **result})


def _clean_refresh_period(date_from: str, date_to: str, span: str) -> tuple[str, str, str]:
    """Return the period only if it is well-formed, else the default one (ACL-2508).

    Dates must be empty or YYYY-MM-DD and span "" or "all" (the only values the
    page sends). Anything else is dropped as a whole, so a bad value can never
    become a cache key and evict real entries.
    """
    from datetime import date

    date_from, date_to, span = (v.strip() for v in (date_from, date_to, span))
    try:
        for d in (date_from, date_to):
            if d:
                date.fromisoformat(d)
    except ValueError:
        return "", "", ""
    if span not in ("", "all"):
        return "", "", ""
    return date_from, date_to, span


def _same_origin_referer_query(request: Request) -> dict[str, list[str]]:
    """Query of the Referer, but only when it comes from this very origin."""
    from urllib.parse import parse_qs, urlparse

    ref = urlparse(request.headers.get("referer", ""))
    own = request.url
    default_port = {"http": 80, "https": 443}
    try:
        ref_port = ref.port or default_port.get(ref.scheme)
    except ValueError:
        return {}
    own_port = own.port or default_port.get(own.scheme)
    if (ref.scheme, (ref.hostname or "").lower(), ref_port) != (own.scheme, (own.hostname or "").lower(), own_port):
        return {}
    return parse_qs(ref.query)


def _refresh_and_warm_period(date_from: str, date_to: str, span: str) -> None:
    """Force a rebuild and also compute the page's period (ACL-2508).

    The page counts as ready only when the report of its period is in memory.
    A rebuild alone left that period cold, so while a publish or a kept profile
    window was active the reload still got the saved page. Refresh is the
    person's own choice (never deferred), so it must end with a page that can
    be served fresh.
    """
    date_from, date_to, span = _clean_refresh_period(date_from, date_to, span)
    report, df, _warnings = get_cached_report(force_rebuild=True)
    try:
        date_from, date_to = resolve_period(df, date_from, date_to, span)
        report_for_period(report, df, date_from, date_to)
    except Exception:  # noqa: BLE001 - the report itself is built; the page warms it on load
        pass


@app.post("/refresh")
async def refresh(request: Request, date_from: str = "", date_to: str = "", span: str = "") -> Response:
    """Rebuild report now (reuse Excel DF if mtime unchanged), then redirect or JSON.

    Runs in a worker thread so the event loop stays responsive (Stop / other
    requests keep working during Refresh). Prefer JSON via Accept: application/json
    for the dashboard button — then the client reloads a warm cache.

    Upload FB.xlsx ref caches are left alone — they already invalidate on mtime.
    """
    # Keep the statistics DF so force_rebuild skips re-reading when the source is unchanged.
    cache_clear(keep_source_df=True)
    try:
        if not (date_from or date_to or span):
            # A saved page carries the older script, which posts without the
            # period; the page that pressed Refresh knows it.
            ref = _same_origin_referer_query(request)
            date_from, date_to, span = (ref.get(k, [""])[0] for k in ("date_from", "date_to", "span"))
        await asyncio.to_thread(lambda: _refresh_and_warm_period(date_from, date_to, span))
    except (FileNotFoundError, ValueError) as e:
        if _wants_json(request):
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
        return RedirectResponse(url="/", status_code=303)

    if _wants_json(request):
        return JSONResponse({"ok": True, "built_at": cache_built_at()})
    return RedirectResponse(url="/", status_code=303)


@app.get("/brief", response_class=HTMLResponse)
@_off_loop
def creative_brief(request: Request, creative: str = "") -> HTMLResponse:
    """Analyze a creative by name — search recursively in FB_CREATIVES_ROOT.

    If found: run full analysis and render brief.
    If not found: render upload form.
    """
    creative_name = creative.strip()
    if not creative_name:
        return templates.TemplateResponse(
            request,
            "error.html",
            {"request": request, "title": "No creative name", "message": "Pass ?creative=<name>"},
        )

    found_path = find_creative_file(creative_name)

    if found_path is None:
        # File not found — render upload form
        return templates.TemplateResponse(
            request,
            "brief.html",
            {
                "request": request,
                "creative_name": creative_name,
                "found": False,
                "brief_md": "",
                "prompt": "",
                "error": "",
            },
        )

    # File found — run analysis
    try:
        scan = scan_file(found_path)
        audience = build_audience_profile(scan["interest"], scan["country_code"])
        try:
            _, cached_df, _ = get_cached_report()
        except Exception:
            cached_df = None
        stats = correlate(scan["interest"], scan["text_segment"], scan["country_code"], df=cached_df)
        # ACL-3094: the brief tells "statistics not available" from "no matching rows".
        stats["stats_unavailable"] = cached_df is None
        vision = vision_analyze(found_path)
        result = generate_brief(scan, vision, stats, audience)
        return templates.TemplateResponse(
            request,
            "brief.html",
            {
                "request": request,
                "creative_name": creative_name,
                "found": True,
                "file_path": str(found_path),
                "brief_md": result["markdown"],
                "prompt": result["prompt"],
                "scan": scan,
                "error": "",
            },
        )
    except Exception as e:
        return templates.TemplateResponse(
            request,
            "brief.html",
            {
                "request": request,
                "creative_name": creative_name,
                "found": False,
                "brief_md": "",
                "prompt": "",
                "error": str(e),
            },
        )


@app.get("/api/ref-data")
async def api_ref_data() -> JSONResponse:
    """Return ad copies, creatives, targetings from Upload FB.xlsx for campaign builder JS."""
    return JSONResponse(_load_ref_options())


_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif"}
_VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm"}


@app.post("/api/drive-upload")
async def drive_upload(request: Request):
    from src.web.drive_builder import receive
    return await _in_report_pool(receive, request.headers, await request.body())


@app.get("/api/creatives")
@_off_loop
def api_creatives(request: Request = None) -> JSONResponse:
    """Scan FB_CREATIVES_ROOT recursively and return all creative files.

    Returns [{filename, rel_path, folder, type}] sorted by filename.
    Used by Campaign Builder for direct file search (no Excel lookup).
    """
    from src.web import drive_builder, operational_auth
    try:
        drive_builder.authorize()
    except operational_auth.Denied as exc:
        return JSONResponse({"source": "drive", "files": [], "error": str(exc)}, status_code=exc.status)
    from src.meta_campaign_agent.drive_media import DriveMediaError, catalog_rows
    from src.meta_campaign_agent.web_drive_library import web_library
    try:
        library = web_library()
        if library is not None:
            catalog = library.discover()
            return drive_builder.catalog_response({
                "files": catalog_rows(catalog), "source": "drive", "omitted": catalog.omitted,
                "unverifiable": catalog.unverifiable, **drive_builder.metadata(catalog, library),
            }, request)
    except DriveMediaError:
        return JSONResponse({"error": "Shared Drive creative library is unavailable", "source": "drive", "files": []}, status_code=503)
    from src.meta_campaign_agent import creative_folders
    root = Path(get_creatives_root())
    shared, unavailable, complete = creative_folders.listing()        # ACL-3517
    mine, drive_note, drive_state = _my_drive_rows()        # ACL-3521
    unavailable = [*unavailable, *drive_note]
    note = {"unavailable": unavailable} if unavailable else {}
    if drive_state != "off":
        note["my_drive"] = drive_state
    if not complete or mine is None:
        note["shared_loading"] = True       # the page keeps the shared files it knows
    mine = mine or []
    if not root.is_dir():
        if not shared and drive_state == "off":
            return JSONResponse({"error": f"Creatives folder not found: {root}", "files": [], **note})
        if (os.environ.get("FB_CREATIVES_ROOT") or "").strip():
            # The page keeps the main folder's files it knows: the folder is offline, the files are not deleted.
            note = {**note, "unavailable": [f"Folder not available: {root.name}", *unavailable], "main_unavailable": True}
        return JSONResponse({"files": _shared_creative_rows(shared) + mine, **note})

    files = []
    stats: dict[str, os.stat_result] = {}
    # Directory enumeration identifies file entries without a separate Path.stat
    # per entry. An unreadable size must not abort the whole picker on Windows.
    paths = (Path(folder) / name for folder, _dirs, names in os.walk(root) for name in names)
    for p in sorted(paths):
        ext = p.suffix.lower()
        if ext in _IMAGE_EXTS:
            ftype = "Image"
        elif ext in _VIDEO_EXTS:
            ftype = "Video"
        else:
            continue
        try:
            rel = p.relative_to(root)
        except ValueError:
            rel = Path(p.name)
        folder = str(rel.parent) if rel.parent != Path(".") else ""
        try:
            st = p.stat()
            size = st.st_size
        except OSError:
            st, size = None, 0
        rel_path = str(rel).replace("\\", "/")
        if st is not None:
            stats[rel_path] = st
        files.append({
            "filename": p.name,
            "rel_path": rel_path,
            "folder": folder.replace("\\", "/"),
            "type": ftype,
            # Вес виден при выборе, а не через десять минут загрузки. В той же
            # папке 10 сентября лежали файлы от 30 КБ до 1.5 ГБ, и по имени
            # они не отличались никак.
            "size_bytes": size,
        })
    _add_story_labels(files, root, stats)
    return JSONResponse({"files": files + _shared_creative_rows(shared) + mine, **note})


def _my_drive_rows() -> tuple[list[dict] | None, list[str], str]:
    """ACL-3521: (picker rows or None when not known now, notes for the person, state of the connection)."""
    from src.meta_campaign_agent import my_drive
    from src.meta_campaign_agent.drive_media import catalog_rows

    state = my_drive.state()
    if state != "on":
        if state == "connect":
            my_drive.drop_copies(my_drive.KEEP_AFTER_DISCONNECT_S)      # what a running publish still held
        return [], [], state
    catalog, problem = my_drive.listing()
    if catalog is None:
        return None, [problem], state
    notes = [problem] if problem else []
    if catalog.unverifiable:
        notes.append("Google Drive has more folders shared with you than can be listed. Some are missing here.")
    return catalog_rows(catalog), notes, state


@app.post("/api/my-drive/connect")
@_off_loop
def api_my_drive_connect() -> JSONResponse:
    """ACL-3521: the Google page where this person lets the site read their Drive."""
    from src.meta_campaign_agent import my_drive
    from src.web import drive_builder, operational_auth

    try:
        drive_builder.authorize()
        return JSONResponse({"ok": True, "url": my_drive.sign_in_url()})
    except operational_auth.Denied as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=exc.status)
    except my_drive.SignInError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)


@app.post("/api/my-drive/disconnect")
@_off_loop
def api_my_drive_disconnect() -> JSONResponse:
    from src.meta_campaign_agent import my_drive

    if my_drive.state() == "off":
        return JSONResponse({"ok": False, "error": "Google Drive is not set up on this site."}, status_code=409)
    try:
        revoked = my_drive.disconnect()
    except OSError:
        return JSONResponse({"ok": False, "error": "The saved access could not be removed. Try again."}, status_code=500)
    return JSONResponse({"ok": True, "revoked": revoked})


@app.get("/drive/callback", include_in_schema=False)
@_off_loop
def my_drive_callback(state: str = "", code: str = "", error: str = "") -> HTMLResponse:
    """Google sends the person back here, in the tab opened by Connect Google Drive."""
    import html

    from src.meta_campaign_agent import my_drive
    from src.web import drive_builder, operational_auth

    title, text, status = "Google Drive is connected", "Close this tab and go back to the Builder.", 200
    try:
        drive_builder.authorize()
        my_drive.finish_sign_in(state, code, error)
    except (operational_auth.Denied, my_drive.SignInError) as exc:
        title, text, status = "Google Drive is not connected", str(exc), 400
    return HTMLResponse("<!doctype html><html lang='en'><head><meta charset='utf-8'>"
                        f"<title>{title}</title></head><body style='font-family:system-ui,sans-serif;max-width:36em;"
                        f"margin:4em auto'><h1>{title}</h1><p>{html.escape(text)}</p></body></html>", status_code=status)


def _shared_creative_rows(shared) -> list[dict]:
    """ACL-3517: picker rows of the further folders. `selection` is the exact reference a draft keeps, as for the
    shared Drive catalog; `rel_path` is only shown."""
    rows, stats, places, shown = [], {}, {}, {}
    for item in shared:
        ext = item.path.suffix.lower()
        if ext not in _IMAGE_EXTS and ext not in _VIDEO_EXTS:
            continue
        places[item.selection], shown[item.selection] = item.path, item.folder
        if item.stat is not None:
            stats[item.selection] = item.stat
        # Pairs are made inside one real folder: until they are, `folder` is the reference's, not the name shown.
        rows.append({"filename": item.path.name, "rel_path": f"{item.folder}/{item.path.name}",
                     "folder": item.selection.rpartition("/")[0], "selection": item.selection,
                     "type": "Image" if ext in _IMAGE_EXTS else "Video",
                     "size_bytes": item.stat.st_size if item.stat is not None else 0})
    _add_story_labels(rows, Path(), stats, places)
    for row in rows:
        row["folder"] = shown[row["selection"]]
    return rows


# ACL-3104: reading pixel sizes may add at most this much to one /api/creatives call
# (plus one read in flight). Files not read in time keep the name-only label; the
# cache in media_dims fills them in on a later call.
CREATIVE_SIZE_BUDGET_S = 2.0


def _safe_size(path: Path, budget, stat: os.stat_result | None):
    """The file's size, None when unknown, or `creative_pairing.UNREAD` when the budget left it unread."""
    try:
        from src.fb_ads_rpa import creative_pairing, media_dims

        size, complete = media_dims.read_size_ex(path, budget, stat)
        return size if complete else creative_pairing.UNREAD
    except Exception:
        return None


def _add_story_labels(files: list[dict], root: Path | None = None,
                      stats: dict[str, os.stat_result] | None = None,
                      places: dict[str, Path] | None = None) -> None:
    """ACL-1426: what goes on the Vertical (story) card of each file.

    Same rules as the robot (`creative_pairing.plan`): the pair is looked up by
    creative number among the files of the same folder. The Builder shows
    `story_label` next to the ad ("Story: 2403_story.mp4" / "Story: same file,
    Original").

    ACL-3104: with `root`, a file without a _post/_story marker gets its role from
    its pixel size. Sizes are read only for files whose number and media kind occur
    twice or more in their folder, within `CREATIVE_SIZE_BUDGET_S` per call. A group
    with a file the budget left unread keeps the name-only result for this call.
    `root=None` is the name-only rule. `places` (ACL-3517): where the files of further folders are.
    """
    from src.fb_ads_rpa import creative_pairing

    by_folder: dict[str, list[str]] = {}
    for f in files:
        by_folder.setdefault(f.get("folder") or "", []).append(f["filename"])
    groups: dict[tuple[str, str, str], int] = {}
    if root is not None:
        for folder, names in by_folder.items():
            for n in names:
                try:
                    c = creative_pairing.parse(n)
                except Exception:
                    continue
                if c.number:
                    key = (folder, c.number, c.kind)
                    groups[key] = groups.get(key, 0) + 1
    budget = None
    if root is not None:
        try:
            from src.fb_ads_rpa import media_dims

            budget = media_dims.Budget(CREATIVE_SIZE_BUDGET_S)
        except Exception:
            root = None
    memo: dict[str, object] = {}
    stats = stats or {}

    def size_reader(folder: str):
        def size_of(name: str):
            rel = (folder + "/" if folder else "") + name
            if rel not in memo:
                memo[rel] = _safe_size((places or {}).get(rel) or Path(root) / rel, budget, stats.get(rel))
            return memo[rel]
        return size_of

    for f in files:
        try:
            folder = f.get("folder") or ""
            size_of = None
            if root is not None:
                c = creative_pairing.parse(f["filename"])
                if c.number and groups.get((folder, c.number, c.kind), 0) >= 2:
                    size_of = size_reader(folder)
            plan = creative_pairing.plan(f["filename"], by_folder.get(folder, []), size_of)
            f["story_label"] = plan.builder_label()
            if plan.square_file != f["filename"]:
                f["square_file"] = plan.square_file
            elif plan.replace_vertical and plan.vertical_file != f["filename"]:
                # ACL-1774: на пути API это готовая вертикальная пара к квадратному файлу -
                # конструктор подставляет её в пустое поле Stories / Reels.
                f["vertical_partner"] = (folder + "/" if folder else "") + plan.vertical_file
        except Exception:
            f["story_label"] = ""


def _ad_copy_rows() -> list[dict]:
    """Read the same local library used by RPA; only new machines import once."""
    from src.analysis_agent import ad_text_registry as ar

    return [{"ad_title": t.name, "headline": t.headline, "body": t.body,
             "description": t.description, "asset": t.asset,
             "language": t.language} for t in ar.builder_texts(force=True)]


@app.get("/api/ad-copy")
async def api_ad_copy() -> JSONResponse:
    """Тексты объявлений для билдера.

    Returns [{ad_title, headline, body, description, asset, language}].
    """
    from starlette.concurrency import run_in_threadpool

    from src.analysis_agent.ad_text_registry import AdTextError
    try:
        return JSONResponse({"rows": await run_in_threadpool(_ad_copy_rows)})
    except AdTextError as exc:
        return JSONResponse({"rows": [], "error": str(exc)}, status_code=503)


@app.get("/api/resolve-targeting")
async def api_resolve_targeting(text: str = "") -> JSONResponse:
    """Resolve a free-text interest string (e.g. 'trade') to its canonical KB
    target (e.g. 'Trading') via config/knowledge_base.json's aliases[] — used by
    the Campaign Builder's "Send to Builder" popup to fix naming mismatches
    between how a real ad set/combo was named and the dashboard's own taxonomy.
    """
    return JSONResponse(resolve_interest_alias(text))


def normalise_ad_account_id(raw: str) -> str:
    """Accept whatever the operator has in hand and return `act_<digits>`.

    The only field still typed by hand when connecting an account, and the
    thing people have in front of them is rarely the bare id — it is the Ads
    Manager URL. So take the id out of anything that contains it:

        https://adsmanager.facebook.com/adsmanager/manage/campaigns?act=1234567890123456&…
        act_1234567890123456
        1234567890123456

    Returns "" when there is no plausible id, so the caller can say so instead
    of writing a broken row.

    Replaces `act.lstrip('act_')`, which strips any leading run of the
    characters a/c/t/_ rather than the prefix — wrong for ids that happen to
    start with those characters, and no help at all with a URL.
    """
    text = (raw or "").strip()
    if not text:
        return ""
    m = re.search(r"act[=_](\d{6,})", text) or re.search(r"(?<!\d)(\d{8,})(?!\d)", text)
    return f"act_{m.group(1)}" if m else ""


@app.get("/api/buyers")
@_off_loop
def api_buyers() -> JSONResponse:
    """The campaign managers present in the stats, and who is selected here.

    The list comes from the workbook's own CM column, so a new buyer shows up
    as soon as their first row lands — nothing to configure.
    """
    from src.web.buyer import default_cm, get_selected_cm, known_cms

    try:
        _report, df, _warnings = get_cached_report()
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(exc), "buyers": []}, status_code=200)

    return JSONResponse({
        "ok": True,
        "buyers": known_cms(df),
        "selected": get_selected_cm(),
        "default": default_cm(),
    })


@app.post("/api/buyers")
async def api_select_buyer(request: Request) -> JSONResponse:
    """Switch whose dashboard is shown. Body JSON: {name}.

    Switching reuses the parsed workbook and only reassembles the report, so
    it costs seconds rather than a cold start.
    """
    from src.web.buyer import set_selected_cm

    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid JSON body"}, status_code=400)

    selected = set_selected_cm(data.get("name") or "")
    try:
        await _in_report_pool(get_cached_report, my_cm=selected)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(exc), "selected": selected}, status_code=200)
    return JSONResponse({"ok": True, "selected": selected})



def _owner_hint(owner: str, selected_cm: str) -> str:
    """ACL-1588: подсказка, когда CM в книге статистики — не выбранный байер."""
    owner = (owner or "").strip()
    if owner and selected_cm and owner != selected_cm:
        return f"owner in stats: {owner}"
    return ""


@app.get("/api/accounts-overview")
@_off_loop
def api_accounts_overview() -> JSONResponse:
    """Every account this buyer has, and whether this machine can reach it.

    Two halves that were never shown together: the shared sheet says which
    accounts exist and what state they are in; the machine-local map says how
    to reach them (ad account id, Multilogin profile). An account can be
    perfectly healthy in the sheet and unusable here because the local map has
    no profile for it — which is exactly the case the operator needs to see.
    """
    from src.analysis_agent.account_country import (
        country_from_stats,
        linked_countries,
        primary_country,
        resolve_countries,
    )
    from src.analysis_agent.analyze_fb_stats import normalize_account_alias
    from src.analysis_agent.gsheet_accounts import fetch_account_rows
    from src.fb_ads_rpa.mlx_profiles import (
        ad_account_id_for,
        folder_id_for,
        open_profiles_detailed,
        profile_name_key,
    )
    from src.web.buyer import get_selected_cm

    if _web_child.is_web_child():
        allowed = _opauth.visible_grants()
        if _opauth.unavailable(allowed):
            return JSONResponse({"ok": False, "error": ACCOUNTS_UNAVAILABLE}, status_code=503)
        path = get_ad_account_map_path()
        local = load_ad_account_map(path) if os.path.isfile(path) else {}
        rows = []
        from src.web import user_accounts as _uacc

        removed = _uacc.removed_keys()
        own = getattr(allowed, "own", set(allowed))
        for key, grant in allowed.items():
            # ACL-3601: the list is what the person added or was assigned, not the rest of a lead's team scope.
            if key not in own or _uacc.is_removed(grant.account, removed):
                continue
            entry = resolve_account_entry(local, grant.account)
            missing = getattr(allowed, "missing", {}).get(key, [])
            connected = not grant.prepare_only and not missing and _opauth.projection_matches(grant, entry)
            rows.append({"label": grant.account, "account_name": grant.account, "connected": connected,
                         "ad_account_id": grant.canonical_id, "profile_id": grant.profile_id,
                         "folder_id": grant.folder_id, "multilogin_instance": grant.instance,
                         "assignment_ref": grant.assignment, "country": str(getattr(entry, "country", "") or "") if connected else "",
                         "missing": [] if connected else missing or ["local_projection"], "local_only": False,
                         "missing_text": _opauth.missing_message(missing) if missing else "",
                         "assigned": True})
        return JSONResponse({"ok": True, "accounts": rows, "open_profiles": [],
                             "removals_waiting": _uacc.pending_removals(_uacc.me())},
                            headers={"Cache-Control": "no-store"})
    map_path = get_ad_account_map_path()
    account_map = load_ad_account_map(map_path) if os.path.isfile(map_path) else {}

    try:
        sheet_rows = fetch_account_rows()
    except Exception as exc:  # noqa: BLE001 — reported, never fatal
        return JSONResponse(
            {"ok": False, "error": f"Could not read the accounts sheet: {exc}",
             "accounts": [], "open_profiles": [], "map_path": map_path},
            status_code=200,
        )

    # Ownership comes from the STATS workbook's CM column, not from the
    # accounts sheet — that sheet has no owner column, so its whole tab is
    # attributed to one name and every buyer would see the same list.
    # Accounts that never appear in the stats keep an empty owner and stay
    # visible: hiding one would make it impossible to connect.
    owner_by_alias: dict[str, str] = {}
    try:
        _r, stats_df, _w = get_cached_report()
        if stats_df is not None and {"Account Alias", "CM"} <= set(stats_df.columns):
            pairs = stats_df[["Account Alias", "CM"]].fillna("").astype(str)
            counts: dict[str, dict[str, int]] = {}
            for alias, cm in pairs.itertuples(index=False):
                key, name = normalize_account_alias(alias), cm.strip()
                if not key or not name:
                    continue
                counts.setdefault(key, {})[name] = counts.setdefault(key, {}).get(name, 0) + 1
            # A handful of accounts changed hands and carry two managers; the
            # one with more rows is the current owner.
            owner_by_alias = {k: max(v, key=v.get) for k, v in counts.items()}
    except Exception:
        owner_by_alias = {}

    # Which country an account belongs to. Three sources, and the order between
    # them matters more than any of them:
    #
    #   1. the country SECTION of the accounts sheet — the operator maintains
    #      it, and it is the only statement of intent we have;
    #   2. operator links, when the sheet has no country;
    #   3. recent stats, by latest date, fill the remaining gaps and break ties;
    # Never the suffix in the account label or the legacy map column.
    #
    # The suffix ("… CL ML", "… PA Amz") looks authoritative and is not: it is
    # typed by hand, sometimes wrong, and accounts move between countries while
    # the name stays. Reading a country off it produced seven "mismatches" out
    # of twenty-four accounts on 2026-08-30 — every one of them the label being
    # stale, not the account being wrong.
    #
    # Latest date rather than most frequent, because an account that moved has
    # more history in the country it LEFT. FacebookElf303 has 46 Chile rows and
    # 4 Panama, and the newest day is mostly Panama: counting rows answers
    # "where has it been", and the question is "where is it now".
    # Country per account. The rule and its reasons live in
    # analysis_agent/account_country.py — the short version: the sheet's country
    # section wins, recent stats fill the gaps, and the suffix in the label is
    # never a source.
    country_by_alias: dict[str, str] = {}
    try:
        _r2, stats_df2, _w2 = get_cached_report()
        if stats_df2 is not None and {"Account Alias", "Country"} <= set(stats_df2.columns):
            has_date = "Date" in stats_df2.columns
            wanted = ["Account Alias", "Country"] + (["Date"] if has_date else [])
            frame = stats_df2[wanted]
            if has_date:
                frame = frame.sort_values("Date", kind="stable")
            country_by_alias = country_from_stats(list(frame.itertuples(index=False)))
    except Exception:
        country_by_alias = {}
    # Третий источник: то, что оператор соединил руками на дешборде.
    #
    # До 16.09 обзор его не читал вовсе, и аккаунт, подключённый к стране на
    # этом же экране, мог показываться как «страны нет». Дальше он падал в
    # «Available accounts», где у строки нет ни ячейки спенда, ни кнопки Read —
    # то есть прочитать его было нельзя никак. Так вёл себя Doc19: связь на
    # диске была, обзор её не спрашивал (ACL-1196).
    _links = None
    try:
        from src.web import account_links as _links

        by_link = linked_countries(_links.all_pairs("country"))
    except Exception:
        by_link = {}

    _resolved = resolve_countries(country_by_alias, sheet_rows, by_link)
    country_by_alias = primary_country(_resolved)

    selected_cm = (get_selected_cm() or "").strip()
    from src.web import account_buyer as _ab

    _tags = _ab.tags()
    open_detail = open_profiles_detailed()
    open_ids = [p["profile_id"] for p in open_detail]
    # Profiles already spoken for, so the picker can say so instead of letting
    # one profile be attached to two accounts.
    taken = {
        (getattr(e, "profile_id", "") or "").strip(): label
        for label, e in account_map.items()
        if (getattr(e, "profile_id", "") or "").strip()
    }

    accounts = []
    other_owner_labels: list[str] = []
    represented: set[str] = set()
    from src.web import user_accounts as _uacc

    removed = _uacc.removed_keys()
    # ACL-3601: put into a country is the person's too, with a map row or without (the same rule as the Builder).
    who = _account_identities(None)
    placed = [name for name, _country in _links.all_pairs("country")] if _links is not None else []
    placed_keys = {who(name) for name in placed}
    for row in sheet_rows:
        label = (row.get("account_label") or row.get("alias") or "").strip()
        entry = resolve_account_entry(account_map, label) if label else None
        # ACL-3601: an account the sheet alone knows (or a removed one) is not the person's own: it is offered
        # under Add.
        if (entry is None and (not label or who(label) not in placed_keys)) or _uacc.is_removed(label, removed) \
                or _uacc.is_removed(map_name_for(account_map, label) or label, removed):
            other_owner_labels.append(label)
            if entry is not None:
                name = map_name_for(account_map, label)
                # ACL-3720: the sheet spells the removed twin; the row of the other one stays on the screen.
                if _uacc.EXACT + _uacc._exact(label) not in removed or _uacc.is_removed(name, removed):
                    represented.add(name)
            continue
        # Connected under another buyer: not on this buyer's screen.
        if not _ab.is_visible(label, selected_cm, _tags):
            continue
        ad_id = (getattr(entry, "ad_account_id", "") or "").strip() if entry else ""
        profile_id = (getattr(entry, "profile_id", "") or "").strip() if entry else ""
        missing = [n for n, v in (("ad_account_id", ad_id), ("profile_id", profile_id)) if not v]
        owner = owner_by_alias.get(normalize_account_alias(label), "")
        # ACL-1588: кто назван CM в книге статистики, не прячет аккаунт, который
        # подключён на этой машине. Чужой аккаунт без строки в карте тут не
        # показываем (его место — подсказки для подключения), но он остаётся
        # доступным для поиска.
        accounts.append({
            "label": label,
            "owner": owner,
            "owner_hint": _owner_hint(owner, selected_cm),
            "country_name": country_by_alias.get(normalize_account_alias(label), ""),
            # An account can belong to two countries at once — five of fourteen
            # do. Showing only one hides the other, and the hidden one is a
            # market someone might build a campaign for.
            "countries": _resolved.get(normalize_account_alias(label), {}).get("countries", []),
            "country_ambiguous": _resolved.get(normalize_account_alias(label), {}).get("ambiguous", False),
            "country": country_by_alias.get(normalize_account_alias(label), ""),
            "stock": row.get("stock") or "",
            "status": row.get("account_status") or "",
            "label_key": profile_name_key((label or "").split(" ")[0]),
            "ad_account_id": ad_id,
            "profile_id": profile_id,
            "profile_open": profile_id in open_ids,
            "missing": missing,
            "connected": not missing,
        })
        # ACL-3062: the map row this sheet label stands for (own name or the rule-equal one, never a substring
        # guess) is already on screen: `FacebookMKTOBFM901` and its row `KLD_BFM_901` are one account.
        if entry is not None:
            represented.add(map_name_for(account_map, label))
    # Accounts this machine knows but the sheet does not. Someone added them
    # here on purpose — leaving them out would make them impossible to see,
    # edit or disconnect from the only screen that manages the map.
    listed = {a["label"] for a in accounts}
    # ACL-3601: an account put into a country that neither the sheet nor the map names.
    placed_only: dict = {}
    known_here = {who(n) for n in [*listed, *account_map]}
    for name in placed:
        if who(name) not in known_here:
            placed_only.setdefault(who(name), name)
    for label, entry in [*account_map.items(), *((name, None) for name in placed_only.values())]:
        label = (label or "").strip()
        if not label or label in listed or label in represented or _uacc.is_removed(label, removed):
            continue
        if not _ab.is_visible(label, selected_cm, _tags):
            continue
        owner = owner_by_alias.get(normalize_account_alias(label), "")
        # ACL-1588: подключён здесь — виден всегда, чьим бы ни назвала его книга.
        ad_id = (getattr(entry, "ad_account_id", "") or "").strip()
        profile_id = (getattr(entry, "profile_id", "") or "").strip()
        missing = [n for n, v in (("ad_account_id", ad_id), ("profile_id", profile_id)) if not v]
        accounts.append({
            "label": label,
            "owner": owner,
            "owner_hint": _owner_hint(owner, selected_cm),
            "country_name": country_by_alias.get(normalize_account_alias(label), ""),
            # An account can belong to two countries at once — five of fourteen
            # do. Showing only one hides the other, and the hidden one is a
            # market someone might build a campaign for.
            "countries": _resolved.get(normalize_account_alias(label), {}).get("countries", []),
            "country_ambiguous": _resolved.get(normalize_account_alias(label), {}).get("ambiguous", False),
            "country": country_by_alias.get(normalize_account_alias(label), ""),
            "stock": "",
            "status": "",
            "label_key": profile_name_key((label or "").split(" ")[0]),
            "ad_account_id": ad_id,
            "profile_id": profile_id,
            "profile_open": profile_id in open_ids,
            "missing": missing,
            "connected": not missing,
            "local_only": True,
        })

    # Suggest a profile for rows that have none: "KLD_BFL_W27" and
    # "FacebookMKTOBFLW27 SV Ait" are plainly the same account, and matching
    # them saves the operator from choosing among identical-looking ids.
    # Only when exactly ONE open profile matches — two accounts can share a
    # key ("FacebookElf191 SA" / "FacebookElf191 PE"), and guessing there
    # would attach a campaign to the wrong browser.
    by_key: dict[str, list[str]] = {}
    for p in open_detail:
        k = profile_name_key(p.get("name") or "")
        if k:
            by_key.setdefault(k, []).append(p["profile_id"])
    for a in accounts:
        a["suggested_profile"] = ""
        if a["profile_id"]:
            continue
        k = profile_name_key((a["label"] or "").split(" ")[0])
        hits = by_key.get(k, []) if k else []
        if len(hits) == 1:
            a["suggested_profile"] = hits[0]

    accounts.sort(key=lambda a: (a["connected"], a["label"].lower()))

    # Accounts this buyer actually runs (they appear in the stats) but which
    # are neither in the sheet tab nor in this machine's map. These are the
    # names worth suggesting when adding by hand: typing a label that matches
    # nothing joins to nothing, which is how the map and the sheet drifted
    # apart in the first place.
    listed_norm = {normalize_account_alias(a["label"]) for a in accounts}
    suggestions = sorted(
        {
            alias
            for alias, owner in owner_by_alias.items()
            if alias and alias not in listed_norm
        }
        # ACL-1588: подсказки для подключения — все аккаунты, а не только
        # выбранного байера: любой менеджер может подключить любой аккаунт.
        | {normalize_account_alias(l) for l in other_owner_labels
           if normalize_account_alias(l) and normalize_account_alias(l) not in listed_norm}
    )

    unsaved = _uacc.unsaved_names()
    for acc in accounts:
        acc["not_saved"] = _uacc._name_key(acc.get("label", "")) in unsaved

    return JSONResponse({
        "ok": True,
        "map_path": map_path,
        "accounts": accounts,
        "removals_waiting": _uacc.pending_removals(_uacc.me()),
        "suggestions": suggestions,
        "open_profiles": [
            {
                "profile_id": p["profile_id"],
                # The Multilogin profile NAME, as Multilogin itself reports it.
                # A dropdown of bare UUIDs told the operator nothing, and the
                # older way of getting a name — off the browser window title —
                # gave nothing at all for names containing a space.
                "name": p.get("name") or "",
                "key": profile_name_key(p.get("name") or ""),
                # Multilogin's own answer, falling back to the profile's path
                # on disk. Either way the operator never has to find or type it.
                "folder_id": p.get("folder_id") or folder_id_for(p["profile_id"]),
                # The ad account this profile actually works in, read from its
                # own browser history — the last field a person had to copy.
                "ad_account_id": ad_account_id_for(p["profile_id"]),
                "taken_by": taken.get(p["profile_id"], ""),
            }
            for p in open_detail
        ],
    })


# ── ACL-2900: назначение аккаунтов пользователю через хаб ───────────────────
# Ключ владельца (ACL_HUB_OWNER_KEY) остаётся на сервере: браузер ходит сюда,
# а отсюда — в хаб. Без ключа маршруты отказывают, а блок на странице не рисуется.

def _user_assign_guard() -> "JSONResponse | None":
    from src.web import user_assign as _ua

    if not _ua.enabled():
        return JSONResponse({"ok": False, "error": _ua.DISABLED_MESSAGE}, status_code=403)
    return None


def _user_assign_resolve(text: str, local: bool = False) -> list[dict]:
    """Строки столбца → состояния. Источники: карта владельца и общий список.

    ACL-3012: `local` — блок «Add accounts to my map» у байера: только карта этой машины, общий список не читаем."""
    from src.web import user_assign as _ua

    map_path = get_ad_account_map_path()
    account_map = load_ad_account_map(map_path) if os.path.isfile(map_path) else {}
    labels: list[str] = []
    try:
        if local:
            raise LookupError("local mode reads this machine's map only")
        from src.analysis_agent.gsheet_accounts import fetch_account_rows

        for row in fetch_account_rows():
            label = (row.get("account_label") or row.get("alias") or "").strip()
            if label:
                labels.append(label)
    except Exception:  # noqa: BLE001 — общий список необязателен, карта владельца важнее
        labels = []
    try:
        from src.web import account_links as _links

        link_countries = _links.all_values("country")
    except Exception:  # noqa: BLE001 — без связей берём написание из карты
        link_countries = []
    results = _ua.resolve_lines(_ua.parse_lines(text), account_map, labels, normalise=normalise_ad_account_id,
                                link_countries=link_countries)
    return _ua.local_view(results) if local else results


def _user_assign_enabled() -> bool:
    from src.web import user_assign as _ua

    return _ua.enabled()


templates.env.globals["user_assign_enabled"] = _user_assign_enabled


@app.get("/api/user-assign/users")
async def api_user_assign_users() -> JSONResponse:
    from src.web import user_assign as _ua

    if (denied := _user_assign_guard()) is not None:
        return denied
    try:
        users = await _in_report_pool(_ua.HubClient().users)
    except _ua.HubError as exc:
        return JSONResponse({"ok": False, "error": str(exc), "users": []})
    return JSONResponse({"ok": True, "users": [
        {"email": u.get("email", ""), "name": u.get("name", ""), "role": u.get("role", ""),
         "disabled": bool(u.get("disabled")), "active_accounts": u.get("active_accounts", 0)}
        for u in users]})


@app.post("/api/user-assign/preview")
async def api_user_assign_preview(request: Request) -> JSONResponse:
    if (denied := _user_assign_guard()) is not None:
        return denied
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid JSON body"}, status_code=400)
    results = await _in_report_pool(_user_assign_resolve, str(data.get("text") or ""))
    return JSONResponse({"ok": True, "results": results})


class _JsonBody:
    """Тело запроса для вызова обработчика напрямую (ACL-2945): только `await request.json()`.

    ACL-3245: такие вызовы (Add, синхронизация готовности) в хаб из account_map_patch не шлют — Add шлёт сам."""

    hub_sync = False

    def __init__(self, data: dict):
        self._data = data

    async def json(self) -> dict:
        return self._data


def _user_assign_target(client, buyer: str, email_hint: str) -> "tuple[str, dict | None]":
    """(почта юзера хаба, None) или ("", ответ для страницы), если почты нет / имя неоднозначно.

    ACL-2920: байер берётся из «Logged as» страницы, отдельного выбора пользователя больше нет."""
    from src.web import user_assign as _ua

    try:
        return _ua.find_user_email(client, buyer, email_hint), None
    except _ua.NeedEmail as need:
        text = (f"Several hub users are named {buyer}. Type the right email below." if need.ambiguous
                else f"{buyer} has no hub user yet. Enter the buyer's email once.")
        return "", {"ok": False, "need_email": True, "buyer": buyer, "error": text}
    except _ua.HubError as exc:
        return "", {"ok": False, "error": str(exc)}


@app.get("/api/user-assign/accounts")
async def api_user_assign_accounts(buyer: str = "") -> JSONResponse:
    """Аккаунты выбранного в «Logged as» байера, как они назначены в хабе (активные и снятые)."""
    from src.web import user_assign as _ua

    if (denied := _user_assign_guard()) is not None:
        return denied
    buyer = " ".join(buyer.split())
    if not buyer:
        return JSONResponse({"ok": False, "error": "No buyer is selected."}, status_code=400)
    client = _ua.HubClient()
    email, problem = await _in_report_pool(_user_assign_target, client, buyer, "")
    if problem is not None:
        return JSONResponse({**problem, "accounts": []})
    try:
        rows = await _in_report_pool(client.assignments, email)
    except _ua.HubError as exc:
        if exc.status == 404:
            # Почта известна (введена руками), а юзера в хабе ещё нет: он создастся при первом назначении.
            return JSONResponse({"ok": True, "buyer": buyer, "user_email": email, "accounts": [], "new_user": True})
        return JSONResponse({"ok": False, "error": str(exc), "accounts": []})
    return JSONResponse({"ok": True, "buyer": buyer, "user_email": email, "accounts": _ua.account_view(rows)})


@app.post("/api/user-assign/buyer-email")
async def api_user_assign_buyer_email(request: Request) -> JSONResponse:
    """ACL-2924: запомнить (или заменить) почту байера из «Logged as» на этой машине."""
    from src.web import user_assign as _ua

    if (denied := _user_assign_guard()) is not None:
        return denied
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid JSON body"}, status_code=400)
    buyer = " ".join(str(data.get("buyer") or "").split())
    email = _ua.clean_email(data.get("user_email") or "")
    if not buyer:
        return JSONResponse({"ok": False, "error": "No buyer is selected."}, status_code=400)
    if not email:
        return JSONResponse({"ok": False, "error": "That does not look like an email address."}, status_code=400)
    if not _ua.remember_buyer(buyer, email):
        return JSONResponse({"ok": False, "error": "Could not save the email on this computer."})
    return JSONResponse({"ok": True, "buyer": buyer, "user_email": email})


async def _user_assign_add_to_map(results: list[dict]) -> list[str]:
    """ACL-2945 / ACL-3012: аккаунты «название, страна», которых нет в карте, попадают в карту этой машины
    (тот же /account-map-patch, что и при ручном добавлении) и в страну на Home. Общий код для хаба и локального режима."""
    added: list[str] = []
    for r in results:
        if r.get("state") != "add":
            continue
        patch = {"account_name": r["account_name"], "country": r.get("country", "")}
        if r["row"].get("ad_account_id"):
            patch["ad_account_id"] = r["row"]["ad_account_id"]
        resp = await account_map_patch(_JsonBody(patch))
        body = json.loads(resp.body)
        if resp.status_code == 200 and body.get("ok"):
            added.append(r["account_name"])
            # Страница Home строит страны из связей (account_links), а колонка country в карте — одно значение
            # для робота: без связи аккаунт остаётся в Available accounts. Ставим обе.
            try:
                from src.web import account_links as _links
                from src.web.buyer import get_selected_cm

                _links.link(r["account_name"], "country", r.get("country", ""), buyer=get_selected_cm())
            except Exception:  # noqa: BLE001 — связь не должна ронять назначение; аккаунт уже в карте, строка получит пометку
                r["note"] = f"added to the map, not placed under {r.get('country', '')}"
        else:
            r.update(state="not_found", row=None, error=body.get("error") or "Could not add the account to the map.")
    for r in results:
        r["added"] = r.get("state") == "add" and r.get("account_name") in added
    return added


@app.post("/api/user-assign/local-preview")
async def api_user_assign_local_preview(request: Request) -> JSONResponse:
    """ACL-3012: Check в блоке «Add accounts to my map» — только эта машина, хаб не трогаем."""
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid JSON body"}, status_code=400)
    results = await _in_report_pool(_user_assign_resolve, str(data.get("text") or ""), True)
    return JSONResponse({"ok": True, "results": results})


def _local_add_hub_rows(results: list[dict]) -> list[dict]:
    """ACL-3245: строки для хаба — ровно добавляемые аккаунты: имя, страна и кабинет, если он указан."""
    rows = []
    for r in results:
        if r.get("state") != "add":
            continue
        row = {"account_name": r["account_name"], "country": r.get("country", "")}
        # Web: the ad account is bound afterwards, where the Hub checks that nobody else uses it.
        if (r.get("row") or {}).get("ad_account_id") and not _web_child.is_web_child():
            row["ad_account_id"] = r["row"]["ad_account_id"]
        rows.append(row)
    return rows


def _local_add_apply_hub(results: list[dict], answer: dict) -> None:
    """ACL-3245: ответ хаба на строки Add. taken — не в карту, «Already at <имя>»; остальное — в карту как раньше,
    с пометкой hub: sent | pending | refused. Нет ключа или хаб не ответил — pending (строки ждут в очереди)."""
    from src.web.user_accounts import _name_key

    status = answer.get("status")
    for r in results:
        if r.get("state") != "add":
            continue
        if status != "ok":
            r["hub"] = "refused" if status == "refused" else "pending"
            continue
        res = answer["results"].get(_name_key(r["account_name"])) or {}
        if res.get("status") == "taken":
            by_name = str(res.get("by_name") or "").strip()
            similar = str(res.get("similar_to") or "")
            r.update(state="taken", by_name=by_name or None, row=None,
                     error=f"An account named {similar} already exists. A new name cannot differ from it only by spaces "
                           "or letter case." if similar
                     else f"{by_name or 'Another person'} has a different account with this name or profile."
                     if _web_child.is_web_child()
                     else f"Already at {by_name or 'another buyer'}")
        elif res.get("status") in ("added", "already_mine"):
            r["hub"] = "sent"
            if res.get("shared"):
                r["shared_with"] = str(res.get("by_name") or "").strip() or "another person"
        else:
            r["hub"] = "pending"        # retry или строки нет в ответе: дошлём при следующей синхронизации


def _local_add_hub_summary(results: list[dict], answer: dict) -> dict:
    """Итог для страницы: hub = sent | pending | refused | none и одна фраза, если что-то не дошло."""
    from config import signed_in

    added = [r for r in results if r.get("added")]
    pending = [r for r in added if r.get("hub") == "pending"]
    refused = [r for r in added if r.get("hub") == "refused"]
    lost = [r for r in added if r.get("hub") == "not_queued"]
    if lost:
        return {"hub": "not_queued", "hub_message": f"{len(lost)} added to this computer only: the hub did not take "
                f"them and ACL could not save them to send later ({answer.get('queue_error') or 'disk error'}). "
                "Add them again when this is fixed."}
    if refused:
        return {"hub": "refused", "hub_message": f"{len(refused)} added to this computer only: the hub refused them "
                f"({answer.get('error') or 'no reason given'})."}
    if pending:
        n = len(pending)
        it = "it" if n == 1 else "them"
        if answer.get("status") == "no_key":
            why = "you are not signed in to the hub on this computer"
            when = f"ACL sends {it} after you sign in." if signed_in.current() or _web_child.is_web_child() \
                else f"Add {it} again after you sign in."
        else:
            why = answer.get("error") or "the hub did not confirm them"
            when = f"ACL sends {it} again on the next sync."
        return {"hub": "pending",
                "hub_message": f"{n} {'account is' if n == 1 else 'accounts are'} not in the hub yet: {why}. {when}"}
    return {"hub": "sent" if any(r.get("hub") == "sent" for r in added) else "none"}


@app.post("/api/user-assign/local-add")
async def api_user_assign_local_add(request: Request) -> JSONResponse:
    """ACL-3012: Add в блоке «Add accounts to my map»: строки разбираются заново на сервере, новые аккаунты
    пишутся в карту этой машины и в страну на Home.

    ACL-3245: если на машине есть ключ юзера хаба, новые строки сначала уходят в хаб одним вызовом
    (POST /v1/my-accounts/add). Занятые другим байером в карту не пишутся. Хаб не ответил — строки пишутся
    в карту и ждут в очереди до следующей синхронизации. Без ключа запись в карту как раньше, а строки
    ждут в очереди до входа в хаб."""
    from src.web import user_accounts as _uacc

    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid JSON body"}, status_code=400)
    if not await _in_report_pool(_uacc.local_map_available):
        return JSONResponse({"ok": False, "error": "This account map is unavailable for the active Google session."},
                            status_code=409)
    mark = next(_uacc._order)       # ACL-3733: before the rows are resolved
    results = await _in_report_pool(_user_assign_resolve, str(data.get("text") or ""), True)
    hub_rows = _local_add_hub_rows(results)
    answer = {"status": "no_key"}
    if hub_rows:
        try:
            answer = await _in_report_pool(_uacc.read_at, mark, _uacc.add_to_hub, hub_rows)
        except Exception:  # noqa: BLE001 — сбой хаба не роняет Add: строки пишем и откладываем
            logging.getLogger(__name__).warning("Local add: hub step failed.", exc_info=True)
            email = _uacc._email_of(_uacc.load_key())
            answer = ({"status": "offline", "email": email, "error": "the hub did not answer"} if email
                      else {"status": "no_key"})
    _local_add_apply_hub(results, answer)
    added = await _user_assign_add_to_map(results)
    out = {"ok": True, "added": added, "results": results}
    if not hub_rows:
        return JSONResponse(out)
    waiting = [r for r in hub_rows if any(x.get("hub") == "pending" and x.get("added")
                                          and x["account_name"] == r["account_name"] for x in results)]
    if waiting:
        try:
            await _in_report_pool(functools.partial(_uacc.remember_for_hub, answer, waiting, mark=mark))
        except Exception as exc:  # noqa: BLE001 — очередь не записалась: говорим прямо, строки уже в карте
            logging.getLogger(__name__).warning("Local add: could not save the hub queue.", exc_info=True)
            for r in results:
                if r.get("hub") == "pending":
                    r["hub"] = "not_queued"
            answer = {**answer, "queue_error": str(exc) or type(exc).__name__}
    out.update(_local_add_hub_summary(results, answer))
    return JSONResponse(out)


@app.post("/api/user-assign/local-hub-notes")
async def api_user_assign_local_hub_notes(request: Request) -> JSONResponse:  # noqa: ARG001
    """ACL-3245: окончательные ответы хаба на строки, досланные синхронизацией (аккаунт у другого байера, хаб отказал).

    Блок «Add accounts to my map» спрашивает их при загрузке и показывает один раз; после ответа список пуст."""
    from src.web import user_accounts as _uacc

    try:
        notes = await _in_report_pool(_uacc.take_attention, _uacc._email_of(_uacc.load_key()))
    except Exception:  # noqa: BLE001 — заметки не главное: страница работает и без них
        logging.getLogger(__name__).warning("Local add: could not read hub notes.", exc_info=True)
        notes = []
    lines = []
    if claimed := [n["account_name"] for n in notes if n.get("reason") == "claimed"]:
        lines.append(f"ACL saved {len(claimed)} account{'s' if len(claimed) > 1 else ''} from this computer to your list "
                     f"in the hub: {', '.join(claimed)}. Remove any that {'are' if len(claimed) > 1 else 'is'} not yours.")
    for n in notes:
        if n.get("reason") == "claimed":
            continue
        if n.get("reason") == "not_moved" and n.get("like"):
            lines.append(f"{n['account_name']} was not moved to your list: its name differs only in spaces from your "
                         f"account {n['like']}. Its settings are kept on this computer; an admin can reassign it.")
        elif n.get("reason") == "not_moved":
            lines.append(f"{n['account_name']} belongs to {n.get('by_name') or 'another buyer'} in the hub, so it was not "
                         "moved to your list. Its settings are kept on this computer; an admin can reassign it.")
        elif n.get("reason") == "similar_names":
            lines.append(f"{n['account_name']}: another account name differs from it only in spaces, so ACL could not tell "
                         "whether they are one account. It moved and removed nothing for this one.")
        elif n.get("reason") == "not_removed":
            lines.append(f"{n['account_name']} was not removed in the Hub: another account's name differs from it only "
                         "in spaces.")
        elif n.get("reason") == "differs":
            lines.append(f"{n['account_name']} was different on this computer and in the hub ({n.get('error')}). "
                         "ACL uses the hub values and did not change them.")
        elif n.get("reason") == "not_filled":
            lines.append(f"{n['account_name']}: ACL could not add the missing details to the hub ({n.get('error')}). "
                         "They stay on this computer.")
        elif n.get("reason") == "taken":
            lines.append(f"{n['account_name']} is already at {n.get('by_name') or 'another buyer'} in the hub. "
                         "It stays on this computer; remove it if it is not yours.")
        else:
            lines.append(f"The hub refused {n['account_name']} ({n.get('error') or 'no reason given'}). "
                         "It is on this computer only.")
    return JSONResponse({"ok": True, "notes": lines, "offer": await _in_report_pool(_offered_line)})


def _offered_line() -> "dict | None":
    """ACL-3603: accounts left on this computer; the line stays until the person adds or dismisses them."""
    from src.web import user_accounts as _uacc

    if not (names := _uacc.offered(_uacc._email_of(_uacc.load_key()))):
        return None
    it = ("it is", "it") if len(names) == 1 else ("they are", "them")
    return {"text": f"On this computer but not in your list in the Hub: {', '.join(names)}. If {it[0]} yours, add {it[1]}.",
            "accounts": names}


@app.post("/api/user-assign/local-offered")
async def api_user_assign_local_offered(request: Request) -> JSONResponse:
    """ACL-3603: {action: add | dismiss, accounts: [names of the line]}."""
    try:
        data = await request.json()
        names = [str(n) for n in data["accounts"]]
        action = data["action"]
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": "Invalid JSON body"}, status_code=400)
    if action not in ("add", "dismiss"):
        return JSONResponse({"ok": False, "error": "Unknown action"}, status_code=400)
    return JSONResponse(await _in_report_pool(_answer_offered, action, names))


def _answer_offered(action: str, names: list[str]) -> dict:
    from src.web import account_move, user_accounts as _uacc

    try:
        if action == "dismiss":
            _uacc.drop_offered(_uacc._email_of(_uacc.load_key()), names)
            return {"ok": True, "added": [], "offer": _offered_line()}
        done = account_move.add_offered(names)
    except Exception:  # noqa: BLE001 - the line stays, a second press completes it
        logging.getLogger(__name__).warning("The accounts of this computer were not saved.", exc_info=True)
        return {"ok": False, "error": "Could not save this on the computer. Try again.", "offer": _offered_line()}
    if done["status"] != "ok":
        return {"ok": False, "error": _uacc.NO_HUB, "offer": _offered_line()}
    if done["added"]:
        _uacc.sync()
    count = len(done["added"])
    said = [f"Added {count} account{'' if count == 1 else 's'} to your list."] if count else []
    if done["taken"]:
        said.append("Not added: " + "; ".join(f"{t['account_name']} is already at {t['by_name'] or 'another buyer'}"
                                               for t in done["taken"]) + ".")
    said += [f"The Hub refused {r['account_name']} ({r['error']})." for r in done["refused"]]
    if done["later"]:
        said.append(f"Not added yet: {', '.join(done['later'])}. Try again.")
    return {"ok": True, **{k: done[k] for k in ("added", "taken", "refused", "later")}, "message": " ".join(said),
            "offer": _offered_line()}


def _bulk_ready_row(name: str) -> "dict | None":
    """ACL-3031: строка карты этой машины по названию (без учёта регистра) — или None."""
    import csv as _csv

    path = Path(get_ad_account_map_path())
    if not path.is_file():
        return None
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(_csv.DictReader(f))
    for row in rows:
        if (row.get("account_name") or "").strip().lower() == name.strip().lower():
            return row
    # ACL-3062: a workbook name reads the single row of the same account under a name rule, never a new row
    from src.meta_campaign_agent.ad_account_map import map_name_for

    alias = map_name_for([(r.get("account_name") or "").strip() for r in rows], name)
    return next((r for r in rows if alias and (r.get("account_name") or "").strip() == alias), None)


def _bulk_ready_search(name: str, *, transport=None) -> "tuple[list[dict], str]":
    """ACL-3031: профили каталога Multilogin с этим названием во всех подключённых слотах. Ничего не открывает."""
    import requests as _req

    found: list[dict] = []
    errors: list[str] = []
    asked = 0
    for inst in ("A", "B"):
        token = (os.environ.get(f"MULTILOGIN_AUTOMATION_TOKEN_{inst}") or "").strip()
        if not token:
            continue
        asked += 1
        headers = {"Accept": "application/json", "Content-Type": "application/json",
                   "Authorization": f"Bearer {token}"}
        profiles, error = _mlx_search_all(transport or _req, headers, name)
        if error:
            label = mlx_instance_labels().get(inst, inst)
            errors.append(f"{label}: " + ("the token has expired, sign in again" if error.startswith("HTTP 401")
                                          else _re.sub(r"\s+", " ", _re.sub(r"<[^>]+>", " ", error)).strip()[:160]))
        found += [{**p, "instance": inst} for p in profiles]
    if not asked:
        return [], "Multilogin is not connected on this computer"
    return found, "; ".join(errors)


async def _bulk_ready_patch(name: str, fields: dict) -> "tuple[bool, str]":
    resp = await account_map_patch(_JsonBody({"account_name": name, **fields}))
    body = json.loads(resp.body)
    return (resp.status_code == 200 and bool(body.get("ok"))), str(body.get("error") or "")


def _bulk_ready_open(profile_id: str, folder_id: str, instance: str, label: str) -> "tuple[bool, str]":
    from src.analysis_agent import account_spend

    pending = _OPEN_INFLIGHT.get(profile_id)
    if pending is not None and not pending.done():
        return False, OPEN_ALREADY_MESSAGE
    with user_started_action():      # the person pressed Add
        return _opauth.run_profile(profile_id, folder_id, instance, account_spend.open_profile_for_automation,
                                   profile_id, folder_id, instance, label)


def _bulk_ready_list(name: str, act_hint: str) -> list[dict]:
    from src.analysis_agent import account_spend_api

    if not _web_child.is_web_child():
        return account_spend_api.ad_accounts_in_profile(name, act_hint)
    row = _bulk_ready_row(name) or {}
    return _opauth.run_profile(row.get("profile_id") or "", row.get("folder_id") or "",
                               row.get("multilogin_instance") or "A",
                               account_spend_api.ad_accounts_in_profile, name, act_hint)


def _bulk_ready_default(profile_id: str, folder_id: str, instance: str) -> dict:
    from src.analysis_agent import account_spend

    return _opauth.run_profile(profile_id, folder_id, instance, account_spend.read_ad_account,
                               profile_id, folder_id, instance)


def _bulk_ready_steps():
    from src.web import bulk_ready

    return bulk_ready.Steps(search=_bulk_ready_search, patch=_bulk_ready_patch, open_profile=_bulk_ready_open,
                            read_default=_bulk_ready_default, list_accounts=_bulk_ready_list)


@app.post("/api/user-assign/local-ready")
async def api_user_assign_local_ready(request: Request) -> JSONResponse:
    """ACL-3031: одно добавленное аккаунт-название готовится к запуску — профиль по названию, кабинет изнутри
    профиля, готовность для его строки. Страница зовёт аккаунты по одному, друг за другом, один раз после Add."""
    from src.web import bulk_ready

    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid JSON body"}, status_code=400)
    name = " ".join(str(data.get("account_name") or "").split())
    if not name:
        return JSONResponse({"ok": False, "error": "account_name is required"}, status_code=400)
    choice = data.get("choice") if isinstance(data.get("choice"), dict) else None
    result = await bulk_ready.prepare(name, _bulk_ready_row, _bulk_ready_steps(), choice)
    return JSONResponse({"ok": True, **result})


@app.post("/api/user-assign/send")
async def api_user_assign_send(request: Request) -> JSONResponse:
    """Заново разбирает строки на сервере и шлёт в хаб только `found` — браузеру строки не доверяем.

    Кому: байер из «Logged as» (`buyer`). Почта нужна один раз, если юзера в хабе ещё нет (`user_email`)."""
    from src.web import user_assign as _ua

    if (denied := _user_assign_guard()) is not None:
        return denied
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid JSON body"}, status_code=400)
    buyer = " ".join(str(data.get("buyer") or "").split())
    if not buyer:
        return JSONResponse({"ok": False, "error": "No buyer is selected."}, status_code=400)
    hint = str(data.get("user_email") or "")
    if hint.strip() and not _ua.clean_email(hint):
        return JSONResponse({"ok": False, "need_email": True, "buyer": buyer,
                             "error": "That does not look like an email address."}, status_code=400)
    client = _ua.HubClient()
    email, problem = await _in_report_pool(_user_assign_target, client, buyer, hint)
    if problem is not None:
        return JSONResponse(problem)
    results = await _in_report_pool(_user_assign_resolve, str(data.get("text") or ""))
    added = await _user_assign_add_to_map(results)
    rows = _ua.found_rows(results)
    if not rows:
        return JSONResponse({"ok": False, "error": "Nothing to assign: no line matched an account.",
                             "results": results})
    try:
        await _in_report_pool(client.assign, email, rows, buyer)
    except _ua.HubError as exc:
        return JSONResponse({"ok": False, "error": str(exc), "results": results, "added": added})
    if _ua.clean_email(hint):
        _ua.remember_buyer(buyer, hint)
    for r in results:
        r["sent"] = r.get("state") in ("found", "add")
    return JSONResponse({"ok": True, "assigned": [r["account_name"] for r in rows], "added": added,
                         "results": results, "user_email": email})


@app.post("/api/user-assign/remove")
async def api_user_assign_remove(request: Request) -> JSONResponse:
    from src.web import user_assign as _ua

    if (denied := _user_assign_guard()) is not None:
        return denied
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid JSON body"}, status_code=400)
    buyer = " ".join(str(data.get("buyer") or "").split())
    names = [str(n).strip() for n in (data.get("account_names") or []) if str(n).strip()]
    if not buyer or not names:
        return JSONResponse({"ok": False, "error": "A buyer and at least one account name are required."},
                            status_code=400)
    client = _ua.HubClient()
    email, problem = await _in_report_pool(_user_assign_target, client, buyer, str(data.get("user_email") or ""))
    if problem is not None:
        return JSONResponse(problem)
    try:
        await _in_report_pool(client.remove, email, names)
    except _ua.HubError as exc:
        return JSONResponse({"ok": False, "error": str(exc)})
    return JSONResponse({"ok": True, "removed": names})


# ACL-3251 (T4): a team lead (or an admin) adds, removes and transfers accounts for the people he may manage, with
# his own user key (the owner key when this machine has it). The hub's canManage decides; a buyer gets 403.
async def _lead_assign_body(request: Request) -> "dict | None":
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 - not JSON
        return None
    return body if isinstance(body, dict) else None


@app.get("/api/lead-assign/state")
async def api_lead_assign_state() -> JSONResponse:
    from src.web import lead_assign

    status, data = await asyncio.to_thread(lead_assign.read_state)
    return JSONResponse(data, status_code=status)


@app.get("/api/lead-assign/accounts")
async def api_lead_assign_accounts(user_email: str = "") -> JSONResponse:
    from src.web import lead_assign

    status, data = await asyncio.to_thread(lead_assign.read_accounts, user_email)
    return JSONResponse(data, status_code=status)


@app.post("/api/lead-assign/{action}")
async def api_lead_assign_write(action: str, request: Request) -> JSONResponse:
    from src.web import lead_assign

    body = await _lead_assign_body(request)
    if body is None:
        return JSONResponse({"ok": False, "reason": "bad_request", "message": "Invalid JSON body"}, status_code=400)
    handlers = {"send": lambda: lead_assign.send(body, _user_assign_resolve),
                "remove": lambda: lead_assign.remove(body), "transfer": lambda: lead_assign.transfer(body)}
    if action not in handlers:
        return JSONResponse({"ok": False, "reason": "not_found", "message": "Unknown action"}, status_code=404)
    try:
        status, data = await asyncio.to_thread(handlers[action])
    except Exception:  # noqa: BLE001 - a bug here must be logged and said, not a bare 500
        logging.getLogger(__name__).exception("ACL-3251: lead assign %s failed", action)
        return JSONResponse({"ok": False, "reason": "internal",
                             "message": "Something went wrong on this computer; nothing more was sent."},
                            status_code=500)
    return JSONResponse(data, status_code=status)


@app.get("/api/team-library")
def api_team_library_state() -> JSONResponse:
    """Подключена ли общая библиотека на этой машине (ACL-2038). Токен не отдаётся."""
    from src.analysis_agent import team_library_connect as tlc

    return JSONResponse({"ok": True, **tlc.state()})


@app.post("/api/team-library/connect")
async def api_team_library_connect(request: Request) -> JSONResponse:
    """Проверить токен, сохранить в настройках машины, добавить недостающее (ACL-2038).

    Значение токена нигде не логируется и в ответ не возвращается: ни при успехе,
    ни при ошибке. Любая неожиданная ошибка отвечает фиксированным текстом.
    """
    if _web_child.is_web_child():
        return JSONResponse({"ok": False, "error": "Team Library is managed on the Web server."}, status_code=403)
    from src.analysis_agent import team_library_connect as tlc

    try:
        data = await request.json()
        token = data.get("token") if isinstance(data, dict) else None
        if not isinstance(token, str):
            raise tlc.ConnectError("Paste the library token first.")
        result = await asyncio.to_thread(tlc.connect, token)
    except tlc.ConnectError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except Exception:
        return JSONResponse({"ok": False, "error": "Could not connect the team library. Try again."},
                            status_code=500)
    return JSONResponse({**result, "message": tlc.summary(result.get("added") or {}, bool(result.get("seed_error")))})


@app.post("/api/team-library/disconnect")
async def api_team_library_disconnect() -> JSONResponse:
    """Убрать токен из настроек машины; локальные цели и тексты остаются."""
    if _web_child.is_web_child():
        return JSONResponse({"ok": False, "error": "Team Library is managed on the Web server."}, status_code=403)
    from src.analysis_agent import team_library_connect as tlc

    try:
        await asyncio.to_thread(tlc.disconnect)
    except tlc.ConnectError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
    return JSONResponse({"ok": True})


@app.get("/api/connections")
def api_connections_state() -> JSONResponse:
    """ACL-2306: Connections status (Library / BI). Booleans and masks only, never values."""
    from src.analysis_agent import connection_settings as cs

    return JSONResponse({"ok": True, **cs.status()})


@app.post("/api/connections/sign-in")
async def api_connections_sign_in() -> JSONResponse:
    """Sign in with the employee's own Google account, read the team connection
    sheet, save the values to the machine settings, then run one check per connection."""
    from src.analysis_agent import connection_settings as cs

    from src.web import user_accounts

    try:
        applied = await asyncio.to_thread(user_accounts.change_desktop_google_session, sign_in=True)
    except cs.SettingsError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except Exception:
        return JSONResponse({"ok": False, "error": "Could not sign in. Try again."}, status_code=500)
    checks = await asyncio.to_thread(cs.check_all)
    await asyncio.to_thread(_after_connections_change)
    # ACL-2899: новый вход = новый ключ юзера и свежие аккаунты; тихо, ошибки наружу не идут
    await asyncio.to_thread(user_accounts.sync)
    return JSONResponse({"ok": True, "updated": applied["updated"], "checks": checks, "account": applied["account"]})


@app.post("/api/connections/sign-out")
async def api_connections_sign_out() -> JSONResponse:
    """End the local Google and Hub session while preserving the workspace."""
    from src.analysis_agent import connection_settings as cs
    from src.web import user_accounts

    try:
        applied = await asyncio.to_thread(user_accounts.change_desktop_google_session, sign_in=False)
    except cs.SettingsError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except Exception:
        return JSONResponse({"ok": False, "error": "Could not sign out. Try again."}, status_code=500)
    checks = await asyncio.to_thread(cs.check_all)
    await asyncio.to_thread(_after_connections_change)
    return JSONResponse({"ok": True, "checks": checks, "account": applied["account"]})


@app.post("/api/user-accounts/sync")
async def api_user_accounts_sync(request: Request) -> JSONResponse:
    """ACL-2899: аккаунты юзера с хаба в локальную карту. Зовёт страница при открытии и когда
    вкладка снова видна; без таймеров. Всегда 200 с тихим статусом, ключ и токен наружу не идут."""
    from src.web import user_accounts

    try:
        retry = (await request.json()).get("retry") is True      # ACL-3603: "Try again" after the Hub did not answer
    except Exception:  # noqa: BLE001 - no body: an ordinary sync
        retry = False
    result = await asyncio.to_thread(user_accounts.sync, **({"retry": True} if retry else {}))
    if _builder_access.enabled():
        # ACL-3514: the tab compares it with what it shows, so no change is missed, whoever fetched it.
        result = {**result, "revision": await asyncio.to_thread(_builder_access.revision)}
    return JSONResponse(result)


# ACL-3246 (T8): «Мои байеры» — the lead's picker and the admin people table. Proxies to the hub with the user
# key from the secret store; the key never reaches the page. A buyer gets 403 on every route.
@app.get("/api/my-buyers/state")
async def api_my_buyers_state() -> JSONResponse:
    from src.web import my_buyers

    status, data = await asyncio.to_thread(my_buyers.read_state)
    return JSONResponse(data, status_code=status)


async def _my_buyers_body(request: Request) -> "dict | None":
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 - not JSON
        return None
    return body if isinstance(body, dict) else None


@app.post("/api/my-buyers/watch")
async def api_my_buyers_watch(request: Request) -> JSONResponse:
    from src.web import my_buyers

    body = await _my_buyers_body(request)
    if body is None:
        return JSONResponse({"ok": False, "error": "bad json"}, status_code=400)
    status, data = await asyncio.to_thread(my_buyers.write_watch, body)
    return JSONResponse(data, status_code=status)


@app.get("/api/buyer-feed")
async def api_buyer_feed(request: Request) -> JSONResponse:
    from src.web import buyer_feed

    q = request.query_params
    status, data = await asyncio.to_thread(buyer_feed.read, q.get("buyer", ""), q.get("from", ""), q.get("to", ""),
                                           identity_only=q.get("identity_only") == "true")
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "private, no-store"})


# ACL-3534: best builds of a country and the Builder card of one of them (page: ACL-3535).
@app.get("/api/best-builds")
async def api_best_builds(country: str = "") -> JSONResponse:
    from src.web import best_builds

    return await _best_builds_answer(best_builds.read, country)


@app.get("/api/best-builds/form")
async def api_best_build_form(country: str = "", id: str = "") -> JSONResponse:  # noqa: A002 - имя параметра в адресе
    from src.web import best_builds

    return await _best_builds_answer(best_builds.read_form, country, id)


async def _best_builds_answer(fn, *args) -> JSONResponse:
    try:
        status, data = await _in_report_pool(fn, *args)
    except Exception:  # noqa: BLE001 - человеку - понятная строка, причина - в лог
        logging.getLogger(__name__).exception("best builds were not read")
        status, data = 500, {"error": "Best builds could not be read. Try again in a minute."}
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "private, no-store"})


@app.post("/api/my-buyers/role")
async def api_my_buyers_role(request: Request) -> JSONResponse:
    from src.web import my_buyers

    body = await _my_buyers_body(request)
    if body is None:
        return JSONResponse({"ok": False, "error": "bad json"}, status_code=400)
    status, data = await asyncio.to_thread(my_buyers.set_role, body)
    return JSONResponse(data, status_code=status)


@app.post("/api/connections/check")
async def api_connections_check() -> JSONResponse:
    """One read per connection; a green or red line each."""
    from src.analysis_agent import connection_settings as cs

    checks = await asyncio.to_thread(cs.check_all)
    await asyncio.to_thread(_after_connections_change)
    account = await asyncio.to_thread(cs.account_state)
    return JSONResponse({"ok": True, "checks": checks, "account": account})


@app.get("/api/connections/shareable")
def api_connections_shareable() -> JSONResponse:
    """Lead: what this running dashboard could publish to the team file (no values)."""
    from src.analysis_agent import connection_settings as cs

    return JSONResponse({"ok": True, **cs.shareable_report()})


@app.post("/api/connections/publish")
async def api_connections_publish() -> JSONResponse:
    """Lead: publish the values the RUNNING dashboard loaded to the team connection file."""
    from src.analysis_agent import connection_settings as cs

    try:
        result = await asyncio.to_thread(cs.publish)
    except cs.SettingsError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except Exception:
        return JSONResponse({"ok": False, "error": "Could not publish. Try again."}, status_code=500)
    return JSONResponse({"ok": True, **result})


@app.get("/api/targeting-profiles")
def api_targeting_profiles(force: bool = False) -> JSONResponse:
    """Refresh the read copy from the team library, then answer from it."""
    from src.analysis_agent import targeting_registry as tr
    try:
        library = tr.pull(force=True)
        targets = tr.all_targets()
        return JSONResponse({"ok": True, "can_add": True, "library": library,
                             "duplicates": tr.duplicates(targets),
                             "profiles": [t.to_dict() for t in targets],
                             "deleted": tr.recently_deleted()})
    except tr.TargetingError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=503)


def _edit_targeting_profile(data: dict) -> JSONResponse:
    from src.analysis_agent import targeting_registry as tr
    if not isinstance(data, dict) or any(not isinstance(data.get(k, ""), str)
            for k in ("action", "name", "interests", "narrow", "was")):
        return JSONResponse({"ok": False, "error": "Expected an object with string fields"}, status_code=400)
    action = (data.get("action") or "add").strip().lower()
    name, interests, narrow = (data.get(k, "") for k in ("name", "interests", "narrow"))
    try:
        if action == "delete":
            tr.remove(name)
            return JSONResponse({"ok": True, "removed": name, "scope": "team" if tr.team_library.configured() else "local"})
        if action == "update":
            target = tr.update(data.get("was") or name, name, interests, narrow)
        elif action == "add":
            target = tr.add(name, interests, narrow)
        elif action == "restore":
            target = tr.restore(name)
        else:
            raise tr.TargetingError(f"Unknown action: {action}")
    except tr.TargetingError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
    return JSONResponse({"ok": True, "profile": target.to_dict(), "scope": "team" if tr.team_library.configured() else "local"})


@app.post("/api/targeting-profiles")
async def api_edit_targeting_profile(request: Request) -> JSONResponse:
    from starlette.concurrency import run_in_threadpool
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid JSON body"}, status_code=400)
    return await run_in_threadpool(_edit_targeting_profile, data)


@app.get("/api/ad-texts")
def api_ad_texts(force: bool = False) -> JSONResponse:
    """Refresh the read copy from the team library, then answer from it."""
    from src.analysis_agent import ad_text_registry as ar
    try:
        library = ar.pull(force=True)
        texts = ar.all_texts()
        return JSONResponse({"ok": True, "library": library,
                             "duplicates": ar.duplicates(texts),
                             "texts": [t.to_dict() for t in texts],
                             "deleted": ar.recently_deleted()})
    except ar.AdTextError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=503)


_AD_TEXT_FIELDS = ("action", "name", "headline", "body", "description",
                   "asset", "language", "was")


def _edit_ad_text(data: dict) -> JSONResponse:
    from src.analysis_agent import ad_text_registry as ar
    if not isinstance(data, dict) or any(not isinstance(data.get(k, ""), str) for k in _AD_TEXT_FIELDS):
        return JSONResponse({"ok": False, "error": "Expected an object with string fields"}, status_code=400)
    action = (data.get("action") or "add").strip().lower()
    name, headline, body, description, asset, language = (
        data.get(k, "") for k in ("name", "headline", "body", "description", "asset", "language"))
    try:
        if action == "delete":
            ar.remove(name)
            return JSONResponse({"ok": True, "removed": name, "scope": "team" if ar.team_library.configured() else "local"})
        if action == "update":
            text = ar.update(data.get("was") or name, name, headline, body, description, asset, language)
        elif action == "add":
            text = ar.add(name, headline, body, description, asset, language)
        elif action == "restore":
            text = ar.restore(name)
        else:
            raise ar.AdTextError(f"Unknown action: {action}")
    except ar.AdTextError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
    return JSONResponse({"ok": True, "text": text.to_dict(), "scope": "team" if ar.team_library.configured() else "local"})


@app.post("/api/ad-texts")
async def api_edit_ad_text(request: Request) -> JSONResponse:
    from starlette.concurrency import run_in_threadpool
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid JSON body"}, status_code=400)
    return await run_in_threadpool(_edit_ad_text, data)


# ── ACL-3115: saved Type text sets ─────────────────────────────────────────
_TEXT_SET_SHAPE_ERROR = "Expected an object with a name and three lists of text"
_text_sets_log = logging.getLogger("acl.text_sets")


@app.get("/api/ad-text-sets")
def api_ad_text_sets() -> JSONResponse:
    """Refresh the read copy from the team library (errors go to `library`), then list the sets."""
    from src.analysis_agent import ad_text_sets as ts
    try:
        library = ts.pull(force=True)
        return JSONResponse({"ok": True, "sets": ts.list_sets(), "library": library, "scope": ts.scope()})
    except ts.TextSetError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=503)
    except Exception:
        _text_sets_log.exception("ACL-3115: listing text sets failed")
        return JSONResponse({"ok": False, "error": "Could not load the text sets. Try again."}, status_code=500)


def _edit_text_set(data) -> JSONResponse:
    from src.analysis_agent import ad_text_sets as ts

    def is_texts(v):
        return isinstance(v, list) and all(isinstance(x, str) for x in v)

    action = data.get("action") if isinstance(data, dict) else None
    if action not in ("add", "delete", "restore") or not isinstance(data.get("name"), str) or (
            action == "add" and not all(is_texts(data.get(k)) for k in ("bodies", "headlines", "descriptions"))):
        return JSONResponse({"ok": False, "error": _TEXT_SET_SHAPE_ERROR}, status_code=400)
    name = data["name"]
    try:
        if action == "delete":
            ts.remove(name)
            return JSONResponse({"ok": True, "removed": name, "scope": ts.scope()})
        if action == "restore":
            return JSONResponse({"ok": True, "set": ts.restore(name), "already": False, "scope": ts.scope()})
        saved, already = ts.add(name, data["bodies"], data["headlines"], data["descriptions"])
        return JSONResponse({"ok": True, "set": saved, "already": already, "scope": ts.scope()})
    except ts.TextSetError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except Exception:
        # The request body is not logged: it holds the buyer's ad texts.
        _text_sets_log.exception("ACL-3115: saving a text set failed (action %s)", action)
        error = {"delete": "Could not remove the text set. It is still in the library.",
                 "restore": "Could not restore the text set. It is still removed."}.get(
            action, "Could not save the text set. Try again.")
        return JSONResponse({"ok": False, "error": error}, status_code=500)


@app.post("/api/ad-text-sets")
async def api_edit_ad_text_set(request: Request) -> JSONResponse:
    from starlette.concurrency import run_in_threadpool
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid JSON body"}, status_code=400)
    return await run_in_threadpool(_edit_text_set, data)


@app.get("/api/parse-adset")
async def api_parse_adset(name: str = "") -> JSONResponse:
    """Parse a raw Meta ad set name into (country_code, device, age, targeting)
    and resolve its interest token via the same KB alias lookup as
    /api/resolve-targeting. Used for the "Send to Builder" popup when the only
    field available is a real ad set's free-text name (CM Comparison drill).
    """
    return JSONResponse(parse_adset_for_builder(name))


def _sniff_creative_media_type(path: Path) -> str | None:
    """Тип — по первым байтам файла, а не по расширению.

    ACL-1342 S02: расширение подделывается переименованием (`evil.html` ->
    `evil.jpg`), первые байты — нет. Разрешён только список из спеки аудита:
    jpg/jpeg/png/gif/webp и mp4/mov/webm; всё остальное — не отдаём вовсе.
    """
    try:
        with open(path, "rb") as fh:
            head = fh.read(64)
    except OSError:
        return None

    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"GIF87a") or head.startswith(b"GIF89a"):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[4:8] == b"ftyp":
        # MP4 и большинство современных .mov — общий ISO-BMFF контейнер;
        # различаются только заявленным брендом в ftyp-атоме.
        return "video/quicktime" if head[8:12] in (b"qt  ", b"qt\x20\x20") else "video/mp4"
    if head[4:8] in (b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot"):
        # Старые QuickTime .mov без ftyp-атома в самом начале файла.
        return "video/quicktime"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm"
    return None


# ACL-1615: предпросмотры Builder-а — десятки запросов подряд. Свой небольшой
# пул, а не отчётный: шторм превью не должен занять потоки отчёта и слотов.
_CREATIVE_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="acl-creative")

# Файл креатива по одному и тому же пути не меняется, браузеру незачем
# перезапрашивать превью (ETag/Last-Modified проставляет FileResponse).
_CREATIVE_CACHE_CONTROL = "private, max-age=3600"


def _resolve_creative_for_serving(path: str) -> tuple[Path | None, str | None, JSONResponse | None]:
    """Блокирующая часть /creative-file (обход индекса, realpath, чтение первых
    байт) — выполняется в потоке, а не в цикле событий."""
    try:
        resolved = _find_creative_file_scoped(get_creatives_root(), path)
    except CreativeUnavailableError:
        return None, None, JSONResponse({"error": "Shared Drive creative unavailable"}, status_code=503)
    except CreativeNotFoundError:
        return None, None, JSONResponse({"error": "Creative not found"}, status_code=404)
    except AmbiguousCreativeError as e:
        return None, None, JSONResponse({"error": str(e)}, status_code=409)

    media_type = _sniff_creative_media_type(resolved)
    if media_type is None:
        # ACL-1342 S02: не картинка и не видео из разрешённого списка — файл
        # существует (find_creative_file его нашёл), но отдавать его как есть
        # нельзя независимо от имени и расширения.
        return None, None, JSONResponse({"error": "Unsupported creative type"}, status_code=415)
    return resolved, media_type, None


def _creative_validators(st: os.stat_result) -> tuple[str, str]:
    """(ETag, Last-Modified) — те же, что строит FileResponse."""
    import hashlib
    from email.utils import formatdate

    etag = '"' + hashlib.md5(f"{st.st_mtime}-{st.st_size}".encode(), usedforsecurity=False).hexdigest() + '"'
    return etag, formatdate(st.st_mtime, usegmt=True)


def _creative_not_modified(request: Request | None, resolved: Path) -> Response | None:
    """304, если браузер уже держит эту версию файла (If-None-Match /
    If-Modified-Since)."""
    if request is None:
        return None
    try:
        st = os.stat(resolved)
    except OSError:
        return None
    from email.utils import parsedate_to_datetime

    etag, last_modified = _creative_validators(st)
    headers = {"etag": etag, "last-modified": last_modified, "cache-control": _CREATIVE_CACHE_CONTROL}
    inm = request.headers.get("if-none-match")
    if inm:
        tags = {t.strip().removeprefix("W/") for t in inm.split(",")}
        if etag in tags or "*" in tags:
            return Response(status_code=304, headers=headers)
        return None
    ims = request.headers.get("if-modified-since")
    if ims:
        try:
            since = parsedate_to_datetime(ims).timestamp()
        except (TypeError, ValueError):
            return None
        if int(st.st_mtime) <= since:
            return Response(status_code=304, headers=headers)
    return None


def _creative_range_response(request: Request | None, resolved: Path, media_type: str) -> Response | None:
    """Range для видео. Исторически (Starlette 0.36) FileResponse Range не умел и
    отдавал файл целиком, а без 206 браузер не перематывает ролик; Starlette 1.x
    умеет, но свой обработчик оставлен. Поддержан
    один диапазон (`bytes=a-b`, `a-`, `-n`); остальное — обычный 200."""
    if request is None:
        return None
    header = request.headers.get("range")
    if not header or not header.lower().startswith("bytes="):
        return None
    try:
        st = os.stat(resolved)
    except OSError:
        return None
    size = st.st_size
    etag, last_modified = _creative_validators(st)
    if_range = request.headers.get("if-range")
    if if_range and if_range.strip() != etag and if_range.strip() != last_modified:
        return None  # файл изменился — отдаём целиком
    spec = header[6:].strip()
    if "," in spec or "-" not in spec:
        return None
    first, _, last = spec.partition("-")
    try:
        if first == "":
            n = int(last)
            if n < 0:
                raise ValueError
            if n == 0:  # `bytes=-0` — пустой суффикс, RFC 9110: не удовлетворить
                return Response(status_code=416, headers={"accept-ranges": "bytes", "content-range": f"bytes */{size}"})
            start, end = max(size - n, 0), size - 1
        else:
            start = int(first)
            end = int(last) if last else size - 1
            end = min(end, size - 1)
    except ValueError:
        return None
    base = {"accept-ranges": "bytes", "etag": etag, "last-modified": last_modified,
            "cache-control": _CREATIVE_CACHE_CONTROL}
    if size == 0 or start >= size or start > end:
        return Response(status_code=416, headers={**base, "content-range": f"bytes */{size}"})

    def chunks():
        remaining = end - start + 1
        with open(resolved, "rb") as fh:
            fh.seek(start)
            while remaining > 0:
                data = fh.read(min(1024 * 1024, remaining))
                if not data:
                    break
                remaining -= len(data)
                yield data

    return StreamingResponse(
        chunks(),
        status_code=206,
        media_type=media_type,
        headers={**base, "content-range": f"bytes {start}-{end}/{size}", "content-length": str(end - start + 1)},
    )


@app.get("/creative-file")
async def creative_file(path: str = "", request: Request = None) -> Response:
    """Serve creative bytes (image/video) for the Campaign Builder's visual
    ad preview — the only route that returns actual file content; /api/creatives
    only lists metadata. `path` is whatever the client already knows (a
    rel_path from /api/creatives, or a bare filename) and is resolved the same
    root-scoped way publish-time enrichment does, so it can never escape
    get_creatives_root().

    ACL-1615: поиск файла идёт в пуле потоков, не в цикле событий (раньше
    каждый предпросмотр блокировал все остальные запросы на 10-30 с). Range
    для видео отдаёт сам FileResponse.
    """
    from src.web import drive_builder, operational_auth
    try:
        await _in_report_pool(drive_builder.authorize)
    except operational_auth.Denied as exc:
        return JSONResponse({"source": "drive", "files": [], "error": str(exc)}, status_code=exc.status)
    if not path.strip():
        return JSONResponse({"error": "path is required"}, status_code=400)
    loop = asyncio.get_running_loop()
    ctx = contextvars.copy_context()
    resolved, media_type, error = await loop.run_in_executor(
        _CREATIVE_POOL, functools.partial(ctx.run, _resolve_creative_for_serving, path)
    )
    if error is not None:
        response = error
    else:
        response = await loop.run_in_executor(_CREATIVE_POOL, _creative_not_modified, request, resolved)
        if response is None:
            response = _creative_range_response(request, resolved, media_type)
        if response is None:
            response = FileResponse(
                resolved,
                media_type=media_type,
                headers={"Cache-Control": _CREATIVE_CACHE_CONTROL, "Accept-Ranges": "bytes"},
            )
    # Drive selections must be resolved against the current provider catalog on
    # each request, even for a cached version or a conditional/range response.
    if path.startswith(("drive:", "gdrive:")):
        response.headers["Cache-Control"] = "private, no-store"
    return response


@app.get("/api/account-facts")
def api_account_facts(account: str = "") -> JSONResponse:
    """ACL-1443: пояс и валюта кабинета для полей Lifetime (Start/End в поясе кабинета). Только кэш чтений.

    Новых вызовов Meta нет: берётся последнее удачное чтение аккаунта (`timezone_name` приходит с чтением
    через Graph API). Нет чтения - `known: false`, и страница не подписывает пояс, а не выдумывает его.
    `min_daily_budget` в кэше не хранится: точное значение даёт «Check plan» (правило budget_min).
    """
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from src.analysis_agent import account_spend
    from src.fb_api.creator import ZERO_DECIMAL

    label = (account or "").strip()
    if label:
        _opauth.check_read(label)
    reading = account_spend.latest_readings().get(label) if label else None
    facts = _facts_of_reading(reading) if reading is not None else {}
    return JSONResponse({
        "ok": True, "account": label, "known": bool(facts),
        "timezone_name": facts.get("timezone_name", ""),
        "timezone_offset_hours_utc": facts.get("timezone_offset_hours_utc"),
        "currency": facts.get("currency", ""), "zero_decimal": bool(facts.get("zero_decimal")),
        "min_daily_budget": None, "read_at": str(getattr(reading, "finished_at", "") or ""),
    })


@app.post("/api/copy-to-accounts/targets")
async def api_copy_to_accounts_targets(request: Request) -> JSONResponse:
    """ACL-2456: what the "Copy to accounts" dialog needs about the chosen targets. Reads the account map and
    the cached readings only; no Meta call and nothing is created. Body JSON: {source, targets: [label]}."""
    from src.web import copy_to_accounts as _cta, publish_api

    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Expected JSON"}, status_code=400)
    if not isinstance(body, dict) or not isinstance(body.get("targets"), list):
        return JSONResponse({"ok": False, "error": "Expected {source, targets: [...]}"}, status_code=400)
    map_path = get_ad_account_map_path()
    account_map = load_ad_account_map(map_path) if os.path.isfile(map_path) else {}
    grants = {}
    if _web_child.is_web_child():
        labels = [body.get("source"), *body["targets"]]
        if not all(isinstance(name, str) and name.strip() == name and name for name in labels):
            raise HTTPException(400, "Exact source and target accounts are required.")
        selected = {}
        for name in dict.fromkeys(labels):
            grant = await _builder_access.require(name)
            entry = account_map.get(name)
            if grant is None or grant.account != name or not _opauth.projection_matches(grant, entry):
                raise HTTPException(403, "Select current assigned Builder accounts.")
            selected[name] = entry
            grants[name] = grant
        account_map = selected
        facts = {}  # Desktop reading history has no assignment provenance.
    else:
        facts = _account_facts_for_page()
    try:
        out = _cta.describe_targets(str(body.get("source") or ""), [str(t) for t in body["targets"]],
                                    account_map=account_map, facts_for=lambda label: facts.get(label),
                                    api_backend=publish_api.api_enabled())
    except _cta.CopyRefused as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
    if grants:
        try:
            await asyncio.to_thread(_builder_access.revalidate_copy, grants)
        except _opauth.Denied as exc:
            raise HTTPException(exc.status, str(exc)) from exc
    return JSONResponse(out)


@app.post("/api/operational-handoff")
async def web_operational_handoff(request: Request) -> JSONResponse:
    from src.web import feed_handoff

    if not _web_child.is_web_child():
        return JSONResponse({"error": "Web workspace required."}, status_code=403)
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        return JSONResponse({"error": "JSON required."}, status_code=415)
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "Invalid request."}, status_code=400)
    try:
        status, result = await asyncio.to_thread(feed_handoff.perform, body)
    except _opauth.Denied as exc:
        status, result = exc.status, {"error": str(exc)}
    return JSONResponse(result, status_code=status, headers={"Cache-Control": "no-store"})


@app.get("/api/operational-feed")
async def web_operational_feed(request: Request) -> Response:
    from src.web import operational_feed

    try:
        status, result = await asyncio.to_thread(operational_feed.read,
            request.query_params.get("from", ""), request.query_params.get("to", ""))
    except _opauth.Denied as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status)
    headers = {"Cache-Control": "private, no-store"}
    if status == 200:
        from src.web import feed_push
        if feed_push.enabled() and request.headers.get("x-acl-access-exp"):
            headers["X-ACL-Feed-Push"] = "sse"
        headers["ETag"] = operational_feed.validator(result)
        headers["X-ACL-Synced-At"] = datetime.now(timezone.utc).isoformat()
        if request.headers.get("If-None-Match") == headers["ETag"]:
            return Response(status_code=304, headers=headers)
    return JSONResponse(result, status_code=status, headers=headers)


@app.get("/api/operational-events")
async def web_operational_events(request: Request) -> Response:
    from src.web import feed_push
    return await feed_push.open_stream(request)


@app.get("/api/operational-scope")
async def web_operational_scope() -> JSONResponse:
    if not _web_child.is_web_child():
        return JSONResponse({"error": "Web workspace required"}, status_code=403)
    try:
        return JSONResponse(await asyncio.to_thread(_opauth.scope), headers={"Cache-Control": "no-store"})
    except _opauth.Denied as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status)


@app.post("/api/web-onboarding")
async def web_onboarding(request: Request) -> JSONResponse:
    """Use only a named Hub user's approved bindings, never Desktop search."""
    def response(data, status=200):
        return JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store"})

    if not _web_child.is_web_child():
        return response({"error": "Web workspace required."}, 403)
    try:
        body = await request.json()
    except ValueError:
        body = None
    if (not isinstance(body, dict) or set(body) - {"action", "query", "instance", "ref", "target"}
            or ("instance" in body and body["instance"] not in ("A", "B")) or body.get("action") not in ("preview", "confirm")):
        return response({"error": "Invalid request."}, 400)
    try:
        email, key = _opauth._named_key()
    except _opauth.Denied as exc:
        return response({"error": str(exc)}, exc.status)
    env = os.environ.get("WEB_ONBOARDING_ENV", "").strip()
    expected = os.environ.get("WEB_ONBOARDING_HUB", "").strip().rstrip("/")
    if not env or not expected or not os.environ.get("ACL_HUB_URL") or _opauth.user_accounts.hub_url() != expected:
        return response({"error": "Web onboarding is not configured for this Hub. Ask an admin."}, 503)

    def call(payload):
        return _opauth.my_buyers._call(_opauth.my_buyers._transport(), "POST",
                                       "/v1/web-onboarding", key, {**payload, "environment": env})

    target = body.get("target", email)
    if target != email:
        try:
            scope = await asyncio.to_thread(_opauth.scope)
        except _opauth.Denied as exc:
            return response({"error": str(exc)}, exc.status)
        if (scope["actor"]["role"] not in ("admin", "team_lead")
                or not any(u.get("email") == target and u.get("role") == "buyer" for u in scope.get("users", []))):
            return response({"error": "Access denied."}, 403)
    preview = {"action": "preview", "query": body.get("query"), "target": target}
    if "instance" in body:
        preview["instance"] = body["instance"]
    status, data = await asyncio.to_thread(call, preview if body["action"] == "preview" else {**body, "action": "check"})
    if status != 200 or not isinstance(data, dict):
        if isinstance(data, dict) and status in (400, 403, 404, 409, 503) and isinstance(data.get("error"), str):
            return response({"error": data["error"]}, status)
        return response({"error": "Hub unavailable."}, 503)
    if data.get("target") != target:
        return response({"error": "Wrong Hub binding."}, 403)
    if "challenge" in data:
        if target == email or scope["actor"]["role"] != "admin" or "instance" in body:
            return response({"error": "Admin approval required."}, 403)
        from src.web.approved_provider import attest
        try:
            proof = await asyncio.to_thread(attest, data, body["action"], body.get("ref", ""),
                                            _bulk_ready_search, _mlx_extract_profiles)
        except Exception:
            return response({"error": "Cannot verify a unique profile. Check connected workspaces and folders."}, 409)
        status, data = await asyncio.to_thread(call, {**body, "proof": proof})
        if status != 200 or not isinstance(data, dict):
            return response({"error": "Hub could not verify this binding. Search again."}, 409)
        if body["action"] == "confirm":
            if data.get("ok") is not True or not data.get("assignment_ref"):
                return response({"error": "Assignment not confirmed."}, 409)
            return response({"ok": True})
        if data.get("target") != target or not data.get("ref"):
            return response({"error": "Wrong Hub binding."}, 403)
    slot = data.get("instance")
    if slot not in ("A", "B") or body.get("instance", slot) != slot:
        return response({"error": "Wrong Hub binding."}, 403)
    provider = json.loads((await multilogin_token_status(slot)).body)
    if not provider.get("alive"):
        return response({"error": "Provider disconnected. Ask an admin to reconnect this workspace."}, 503)
    if not data.get("workspace") or provider.get("workspace") != data["workspace"]:
        return response({"error": "Wrong provider workspace. Ask an admin."}, 409)
    if body["action"] == "preview":
        return response({k: data.get(k) for k in ("target", "instance", "account_name", "country", "alias", "ref")})
    status, result = await asyncio.to_thread(call, body)
    if status != 200 or not isinstance(result, dict) or result.get("ok") is not True:
        return response({"error": "Assignment could not be confirmed. Refresh Home."}, 409)
    # Delegation never writes a buyer's binding into the acting manager's local map.
    if target != email:
        return response({"ok": True})
    try:
        await asyncio.to_thread(_opauth.project_account, result["assignment_ref"])
    except (_opauth.Denied, KeyError):
        return response({"error": "Hub acknowledged the request. Refresh Home and check the binding."}, 409)
    return response({"ok": True})


@app.post("/api/operational-projection")
async def web_operational_projection(request: Request) -> JSONResponse:
    if not _web_child.is_web_child():
        return JSONResponse({"error": "Web workspace required"}, status_code=403)
    try:
        body = await request.json()
        if not isinstance(body, dict) or set(body) != {"assignment_ref"} or not isinstance(body["assignment_ref"], str):
            return JSONResponse({"error": "Invalid projection request"}, status_code=400)
        result = await asyncio.to_thread(_opauth.project_account, body["assignment_ref"])
    except (ValueError, TypeError):
        return JSONResponse({"error": "Invalid projection request"}, status_code=400)
    except _opauth.Denied as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@app.post("/api/operational-assignment")
async def web_operational_assignment(request: Request) -> JSONResponse:
    if not _web_child.is_web_child():
        return JSONResponse({"error": "Web workspace required"}, status_code=403)
    try:
        body = await request.json()
        if not isinstance(body, dict):
            return JSONResponse({"error": "Invalid assignment operation"}, status_code=400)
    except (ValueError, TypeError):
        return JSONResponse({"error": "Invalid assignment operation"}, status_code=400)
    try:
        status, result = await asyncio.to_thread(_opauth.change_assignment, body)
    except _opauth.Denied as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status)
    return JSONResponse(result, status_code=status, headers={"Cache-Control": "no-store"})


def _own_notes(allowed) -> dict[str, str]:
    """Заметки для строк Home: и записанные тимлидом под именем аккаунта в Hub (ACL-3634). Desktop — ровно по подписи."""
    notes = _account_notes.load()
    own = getattr(allowed, "own_rows", None)
    return notes if not own else _account_notes.ByAccount(notes, _note_identity(own, own[0]["user_email"]))


def _note_identity(rows: list[dict], owner: str):
    from src.analysis_agent import campaign_inventory

    return _opauth.note_identity(rows, owner, campaign_inventory.saved_records())


@app.get("/api/account-notes")
def api_account_notes_get() -> JSONResponse:
    """Все заметки менеджера: аккаунты и страны (ACL-1620, ACL-1633)."""
    allowed = _opauth.visible_grants()
    if _opauth.unavailable(allowed):
        return JSONResponse({"ok": False, "error": ACCOUNTS_UNAVAILABLE}, status_code=503)
    notes = _account_notes.load()
    if allowed is not None:
        notes = {a: value for a, value in notes.items() if _opauth.account_key(a) in allowed}
    return JSONResponse({"ok": True, "notes": notes,
                         "countries": _account_notes.load_countries()})


@app.post("/api/account-notes")
async def api_account_notes_set(request: Request) -> JSONResponse:
    """Сохранить заметку к одному аккаунту или одной стране; пустой текст
    удаляет её. Заметки остаются в файле этой машины и никуда не уходят.

    Body JSON: {account, text} или {country, text}; необязательное if_empty: true —
    записать, только если заметки сейчас нет (Undo). Необязательное was (ACL-3634) —
    текст, с которым открыли редактор: записано уже другое — 409 с текущей заметкой.
    """
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Expected JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "error": "Expected a JSON object"}, status_code=400)
    kind = "country" if "country" in body else "account"
    label, text = body.get(kind), body.get("text", "")
    if not isinstance(label, str) or not label.strip():
        return JSONResponse({"ok": False, "error": f"{kind} is required"}, status_code=400)
    if not isinstance(text, str):
        return JSONResponse({"ok": False, "error": "text must be a string"}, status_code=400)
    was = body.get("was")
    if was is not None and not isinstance(was, str):
        return JSONResponse({"ok": False, "error": "was must be a string"}, status_code=400)
    same = None
    if kind == "account":
        scope = await _opauth.require_visible(label)
        if scope is not None:
            same = _note_identity(scope["accounts"], scope["actor"]["email"])
    aside: dict = {}
    try:
        notes = _account_notes.set_note(label, text, kind, if_empty=body.get("if_empty") is True, report=aside,
                                        was=was, same=same)
    except _account_notes.NoteOutdated as exc:
        return JSONResponse({"ok": False, "error": "The note changed meanwhile", "text": exc.current},
                            status_code=409)
    except _account_notes.NoteChanged:
        # Undo не затирает свежий текст: заметку успели написать заново.
        return JSONResponse({"ok": False, "error": "The note changed meanwhile"}, status_code=409)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except OSError:
        return JSONResponse({"ok": False, "error": "Could not save the note. Try again."}, status_code=500)
    key = _account_notes.country_key(label) if kind == "country" else label.strip()
    out = {"ok": True, "kind": kind, kind: label.strip(), "key": key, "text": notes.get(key, "")}
    if aside.get("set_aside"):
        # Файл заметок был испорчен и отложен в сторону: скажем об этом на странице.
        out["set_aside"] = aside["set_aside"]
        out["warning"] = f"Notes file was damaged; a copy was kept at {aside['set_aside']}"
    return JSONResponse(out)


# ── ACL-3634: данные аккаунтов команды (читает и пишет шлюз после ответа Hub) ─────

async def _team_answer(path: str, body: dict) -> JSONResponse:
    from src.web import team_accounts

    status, data = await asyncio.to_thread(team_accounts.call, path, body)
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store"})


@app.get("/api/team-accounts")
async def api_team_accounts() -> JSONResponse:
    """Аккаунты своей области: статус, заметка, время и объём сохранённого списка кампаний."""
    from src.web import team_accounts

    status, data = await asyncio.to_thread(team_accounts.listed)
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store"})


@app.get("/api/team-accounts/inventory")
async def api_team_accounts_inventory(assignment_ref: str = "") -> JSONResponse:
    """Сохранённый список кампаний одного назначения. Meta не читается."""
    return await _team_answer("/team/inventory", {"assignment_ref": assignment_ref})


@app.post("/api/team-accounts/note")
async def api_team_accounts_note(request: Request) -> JSONResponse:
    """Заметка назначения в файле его владельца: {assignment_ref, text, was}."""
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "error": "Expected a JSON object"}, status_code=400)
    return await _team_answer("/team/note", {k: body.get(k) for k in ("assignment_ref", "text", "was")})


@app.post("/api/builder/onboard")
async def builder_onboard(request: Request):
    from src.web.builder_onboarding import onboard
    try:
        data = await request.json()
    except ValueError:
        data = None
    try:
        result = await asyncio.to_thread(onboard, data, _COUNTRY_CODES, _bulk_ready_search, _mlx_extract_profiles)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})
    except _opauth.Denied as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@app.get("/api/builder/accounts")
async def builder_options():
    try:
        rows = await asyncio.to_thread(_builder_access.options)
        return JSONResponse({"accounts": rows}, headers={"Cache-Control": "no-store"})
    except _opauth.Denied as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@app.post("/api/builder/accounts")
async def select_builder_account(request: Request):
    try:
        data = await request.json()
        if not isinstance(data, dict) or set(data) != {"ref", "country"}:
            raise ValueError
        return JSONResponse(await asyncio.to_thread(_builder_access.select, data["ref"], data["country"]))
    except _opauth.Denied as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    except ValueError:
        raise HTTPException(400, "Invalid selection.") from None


@app.get("/api/builder-state")
def api_builder_state_get(buyer: str | None = None, person: str = "") -> JSONResponse:
    """Серверная копия черновиков билдера (ACL-1681): {name: {saved_at, data}}.

    ACL-2780: набор свой у каждого байера. `buyer` — тот, под кем открыта
    страница (вкладка могла остаться от прежнего байера); нет — выбранный сейчас."""
    from src.web.builder_lifecycle import Conflict
    if (refused := _page_of_somebody_else(person)) is not None:
        return refused
    try:
        docs = _builder_drafts.load(buyer)
        allowed = _builder_access.picker()
        if _opauth.unavailable(allowed):
            return JSONResponse({"ok": False, "error": ACCOUNTS_UNAVAILABLE}, status_code=503)
        if allowed is not None:
            docs = {name: _opauth.scoped_builder_document(name, doc, allowed) for name, doc in docs.items() if name != "jobs"}
        return JSONResponse({"ok": True, "docs": docs})
    except Conflict as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)


@app.post("/api/builder-lifecycle")
async def api_builder_lifecycle(request: Request) -> JSONResponse:
    from src.web import builder_lifecycle
    from src.web.publish_jobs import publishing_busy
    try:
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("Expected a JSON object.")
        if (refused := _page_of_somebody_else(body.get("person"))) is not None:
            return refused
        if _web_child.is_web_child():
            refs = body.get("campaigns")
            if not isinstance(refs, list):
                raise ValueError("Expected campaign references.")
            for ref in refs:
                if not isinstance(ref, dict):
                    raise ValueError("Invalid campaign reference.")
                await _builder_access.require(_opauth.builder_key_account(ref.get("key")), projection=False)
        # Asked before the change: once it is saved, the answer has to say so (ACL-3526).
        allowed = await asyncio.to_thread(_builder_access.picker)
        if _opauth.unavailable(allowed):
            return JSONResponse({"ok": False, "error": ACCOUNTS_UNAVAILABLE}, status_code=503)
        doc = await asyncio.to_thread(builder_lifecycle.change, body.get("buyer"),
                                      body.get("campaigns"), body.get("state"), is_busy=publishing_busy)
    except builder_lifecycle.Conflict as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except OSError:
        return JSONResponse({"ok": False, "error": "Could not save archive state. Try again."}, status_code=503)
    if allowed is not None:
        doc = _opauth.scoped_builder_document("keep", doc, allowed)
    return JSONResponse({"ok": True, "doc": doc})


@app.post("/api/builder-state")
async def api_builder_state_set(request: Request) -> JSONResponse:
    """Сохранить один документ черновиков; побеждает более новый `saved_at`.

    Body JSON: {name: keep|jobs|ui, saved_at: ms, data: {...}, base: ms|null}.
    Ответ: {ok, accepted, doc}; accepted=false — на сервере копия новее, она в doc.
    """
    from src.web.builder_lifecycle import Conflict
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Expected JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "error": "Expected a JSON object"}, status_code=400)
    if (refused := _page_of_somebody_else(body.get("person"))) is not None:
        return refused
    allowed = _builder_access.picker()
    if _opauth.unavailable(allowed):
        return JSONResponse({"ok": False, "error": ACCOUNTS_UNAVAILABLE}, status_code=503)
    if allowed is not None:
        name = body.get("name")
        data = body.get("data")
        if name not in {"keep", "ui"} or not isinstance(data, dict):
            return JSONResponse({"ok": False, "error": "Unbound job snapshots are not stored by Web."}, status_code=403)
        projected = _opauth.scoped_builder_document(name, {"saved_at": body.get("saved_at"), "data": data}, allowed)
        if data != projected.get("data"):
            return JSONResponse({"ok": False, "error": "Draft document includes data outside your current operational scope."}, status_code=403)
    try:
        accepted, doc = await asyncio.to_thread(_builder_drafts.save, body.get("name"), body.get("saved_at"),
                                               body.get("data"), body.get("base"),
                                               buyer=body.get("buyer") if isinstance(body.get("buyer"), str) else None)
    except Conflict as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except OSError:
        return JSONResponse({"ok": False, "error": "Could not save the draft. Try again."}, status_code=500)
    if allowed is not None:
        # Merge may retain former assignments on disk. The response is projected again under fresh authority.
        current = _builder_access.picker()
        if _opauth.unavailable(current):      # the draft is saved: answer under the scope that allowed the save
            current = allowed
        doc = _opauth.scoped_builder_document(body.get("name"), doc, current or {})
        accepted = doc.get("data") == body.get("data")
    return JSONResponse({"ok": True, "accepted": accepted, "doc": doc})


_BUILDER_HIDDEN_MAX = 200


@app.post("/api/builder-hidden")
async def api_builder_hidden_edit(request: Request) -> JSONResponse:
    """ACL-3178 / ACL-3601: take accounts out of one country from the Builder, or put them back (Undo).

    Body: {action: "hide"|"unhide", country: str, accounts: [str, ...]}. "hide" removes the accounts from this
    country only, on Home and in the Builder, and the Hub keeps it; the account stays added."""
    from src.web import builder_hidden
    from src.web.buyer import get_selected_cm

    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Expected JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "error": "Expected a JSON object"}, status_code=400)
    action = body.get("action")
    country = body.get("country")
    accounts = body.get("accounts")
    if action not in ("hide", "unhide"):
        return JSONResponse({"ok": False, "error": "action must be hide or unhide"}, status_code=400)
    if not isinstance(country, str) or not country.strip():
        return JSONResponse({"ok": False, "error": "country is required"}, status_code=400)
    if (not isinstance(accounts, list) or not accounts
            or not all(isinstance(a, str) and a.strip() for a in accounts)):
        return JSONResponse({"ok": False, "error": "accounts must be a non-empty list of names"},
                            status_code=400)
    if len(accounts) > _BUILDER_HIDDEN_MAX:
        return JSONResponse({"ok": False, "error": f"At most {_BUILDER_HIDDEN_MAX} accounts at a time"},
                            status_code=400)
    for label in accounts:
        await _opauth.require_account(label, projection=False)
    from src.web import account_links, user_settings

    country = country.strip()
    buyer = get_selected_cm()
    try:
        if action == "hide":
            changed = await _in_report_pool(builder_hidden.hide, buyer, country, accounts)
            for label in accounts:
                stands = [v for v in account_links.values_for(label, "country")
                          if account_links._same_country(v, country)]  # noqa: SLF001
                for value in stands:
                    with user_settings.removing(await _hub_names([label]), "country", value):
                        _builder_access.left_home([label], value)
                        account_links.unlink(label, "country", value)
        else:
            changed = await _in_report_pool(builder_hidden.unhide, buyer, country, accounts)
            for label in changed:
                account_links.place(label, country, buyer=buyer)
    except (OSError, TimeoutError):
        logging.getLogger(__name__).warning("ACL-3195: country of these accounts not saved", exc_info=True)
        return JSONResponse({"ok": False, "error": "Could not save the country of these accounts. Try again."},
                            status_code=500)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": f"Could not save the country of these accounts: {exc}"},
                            status_code=500)
    return JSONResponse({"ok": True, "action": action, "changed": changed})


@app.post("/account-map-patch")
async def account_map_patch(request: Request) -> JSONResponse:
    """Upsert a row in config/ad_account_map.csv with the provided account fields.

    Body JSON: {account_name, ad_account_id, folder_id, profile_id, page_id?, multilogin_instance?}
    Creates the CSV if it doesn't exist yet.
    """
    import csv as _csv

    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid JSON body"}, status_code=400)

    account_name = (data.get("account_name") or "").strip()
    if not account_name:
        return JSONResponse({"ok": False, "error": "account_name is required"}, status_code=400)

    if _web_child.is_web_child():
        from src.web import web_bindings

        if (data.get("ad_account_id") or "").strip():
            act = normalise_ad_account_id(str(data["ad_account_id"]).strip())
            if not act:
                return JSONResponse({"ok": False, "error": "Could not read the ad_account_id. Paste the link from "
                                     "Ads Manager, or the ad account number."}, status_code=400)
            data = {**data, "ad_account_id": act}
        try:
            return JSONResponse(await asyncio.to_thread(web_bindings.save, account_name, data))
        except _opauth.Denied as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=exc.status)
    map_path = Path(get_ad_account_map_path())
    _FIELDNAMES = [
        "account_name", "ad_account_id", "page_id", "multilogin_instance",
        "folder_id", "profile_id", "proxy_type", "proxy_host", "proxy_port",
        "proxy_user", "proxy_pass", "country", "page_name", "buyer",
    ]

    try:
        # Read existing rows
        rows: list[dict] = []
        existing_columns: list[str] = []
        if map_path.is_file():
            with open(map_path, encoding="utf-8-sig", newline="") as f:
                reader = _csv.DictReader(f)
                rows = list(reader)
                existing_columns = list(reader.fieldnames or [])

        # Keep every column the file already has. This list is what the writer
        # emits, and anything missing from it is dropped from EVERY row in the
        # file — so linking one Multilogin profile used to erase `tracking_link`
        # for all accounts at once, because the column was added elsewhere
        # (_save_link_to_machine_map) and never added here. The account then
        # failed to publish with "Link empty in Upload FB Accounts sheet",
        # nowhere near the click that caused it.
        fieldnames = list(_FIELDNAMES) + [c for c in existing_columns if c not in _FIELDNAMES]

        # Upsert: find existing row by account_name (case-insensitive) or append
        name_lower = account_name.lower()
        existing_idx: int | None = None
        for i, row in enumerate(rows):
            if (row.get("account_name") or "").strip().lower() == name_lower:
                existing_idx = i
                break
        via_alias = False
        alias_warning = ""
        if existing_idx is None:
            # ACL-3075: the same account under its other name (explicit name rule) — update that row.
            from src.meta_campaign_agent.ad_account_map import map_name_for
            alias = map_name_for([(r.get("account_name") or "").strip() for r in rows], account_name)
            existing_idx = next((i for i, r in enumerate(rows)
                                 if alias and (r.get("account_name") or "").strip() == alias), None)
            via_alias = existing_idx is not None
            if not alias:
                # Two rows of this account (explicit name rule) with different ad accounts and none
                # under the label's own name: the row to save cannot be chosen.
                from src.analysis_agent.account_names import rule_split as _rs
                hit = _rs(account_name)
                same = {(r.get("account_name") or "").strip(): (r.get("ad_account_id") or "").strip()
                        for r in rows if hit and _rs((r.get("account_name") or "").strip()) == hit}
                listed = ", ".join(f"{n} {a or '(none)'}" for n, a in sorted(same.items()))
                if len({a for a in same.values() if a}) >= 2:
                    return JSONResponse(
                        {"ok": False, "conflict": True,
                         "error": (f"{account_name.split()[0]} is one account with the map rows {listed}, which "
                                   "have different ad accounts, so ACL cannot tell which row to save. Keep one ad "
                                   "account in these rows first.")},
                        status_code=409)
                if len(same) >= 2:
                    # ACL-3062: a pair the start-up join left as it is; a third row would split it further.
                    return JSONResponse(
                        {"ok": False, "conflict": True,
                         "error": (f"{account_name.split()[0]} is one account with the map rows {listed}, so ACL "
                                   "cannot tell which row to save. Save it under one of these names.")},
                        status_code=409)

        new_row: dict = {f: "" for f in fieldnames}
        if existing_idx is not None:
            new_row.update(rows[existing_idx])

        if not via_alias:  # the row keeps the name it is listed under
            new_row["account_name"] = account_name
        for field in ("ad_account_id", "folder_id", "profile_id", "page_id", "multilogin_instance", "country", "page_name"):
            val = (data.get(field) or "").strip()
            if val:
                # Uppercase two-letter country CODES ("cl" -> "CL"), but leave
                # full names alone: the dashboard now offers them from the
                # sheet ("Chile"), and "CHILE" would sit oddly beside them.
                if field == "country" and len(val) == 2 and val.isalpha():
                    val = val.upper()
                new_row[field] = val

        # Accept a pasted Ads Manager URL, a bare number, or act_<digits>.
        #
        # Only what the caller actually sent is validated. This used to check
        # whatever ended up in the row, including a value carried over from the
        # file — so connecting a Multilogin profile to an account whose stored
        # id was malformed failed with an error about the cabinet, which the
        # caller had not mentioned and could not fix from that screen. Validate
        # input, not storage.
        act_raw = (data.get("ad_account_id") or "").strip()
        if act_raw:
            act = normalise_ad_account_id(act_raw)
            if not act:
                return JSONResponse(
                    {"ok": False,
                     "error": "Could not read the ad_account_id. Paste the link from "
                              "Ads Manager, or the ad account number."},
                    status_code=400,
                )
            # ACL-3015: the same ad account number may sit in several rows (an account whose
            # Multilogin profile was replaced keeps its cabinet), so there is no duplicate check.
            # ACL-3075 (owner): another ad account under the account's OTHER name is the "two names
            # disagree" case — refused, never written over the row silently.
            # ACL-3075 (owner: only a warning): another ad account saved through the account's OTHER
            # name is written to that row, and the answer says so with both ad accounts.
            row_act = (rows[existing_idx].get("ad_account_id") or "").strip() if via_alias else ""
            row_act = normalise_ad_account_id(row_act) or row_act
            if row_act and row_act != act:
                alias_warning = (f"{account_name.split()[0]} is saved in the row {new_row.get('account_name')} "
                                 f"(one account): its ad_account_id changed from {row_act} to {act}.")
            new_row["ad_account_id"] = act

        if existing_idx is not None:
            rows[existing_idx] = new_row
        else:
            # A new account belongs to the buyer selected while it is connected.
            # An existing row keeps its tag: editing a profile is not a re-tag.
            from src.web import account_buyer as _ab

            new_row[_ab.COLUMN] = _ab.tag_for_new_row()
            rows.append(new_row)

        write_csv_atomic(map_path, fieldnames, rows)

        from src.web import user_accounts as _removals

        # ACL-3755: порядок этого сохранения. От записи карты до этой строки нет `await`, поэтому всё, что
        # сделано с аккаунтом дальше (удаление, новое сохранение), новее.
        mark = next(_removals._order)
    except PermissionError:
        # Same class of bug fixed in /account-link-patch below: an unhandled
        # exception here previously made FastAPI's default 500 come back as
        # plain text, not JSON, so the dashboard's r.json() threw and showed
        # a misleading "Network error" instead of "file is open elsewhere".
        return JSONResponse(
            {"ok": False, "error": f"{map_path.name} is open elsewhere (e.g. Excel) — close it and retry"},
            status_code=409,
        )
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"Failed to save: {exc}"}, status_code=500)

    answer = {"ok": True, "saved": new_row["account_name"]}
    if alias_warning:
        answer["warning"] = alias_warning
    # ACL-3755: чтение файлов аккаунтов может ждать занятый файл, поэтому оно в потоке. Сохранения одного аккаунта
    # идут в хаб по очереди, в порядке записи карты: более раннее не обгонит более позднее. Другие не ждут.
    async with _save_turn(_removals._name_key(new_row["account_name"])):
        try:
            # ACL-3601: saving or adding an account is "I want this one": a removal of it no longer stands.
            await asyncio.to_thread(_removals.restore, [account_name, new_row["account_name"]], since=mark)
        except (BusyFileError, PendingSaveError):
            raise                   # занят не сам файл карты: общий ответ `_busy_data`
        except Exception as exc:
            return JSONResponse({"ok": False, "error": f"Failed to save: {exc}"}, status_code=500)
        if getattr(request, "hub_sync", True):
            changed = {f: new_row[f] for f in ("ad_account_id", "page_id", "page_name", "country",
                                               "multilogin_instance", "folder_id", "profile_id")
                       if str(data.get(f) or "").strip()}
            # ACL-3245: новое подключение — и в хаб; ACL-3603: и изменение тоже
            answer.update(await _hub_after_save(new_row, changed, new=existing_idx is None, mark=mark))
    return JSONResponse(answer)


#: ACL-3755: замок на аккаунт (asyncio.Lock пускает ждущих в порядке прихода); живёт, пока его кто-то держит или ждёт.
_save_turns: "weakref.WeakValueDictionary" = weakref.WeakValueDictionary()


def _save_turn(key: str) -> asyncio.Lock:
    return _save_turns.setdefault((asyncio.get_running_loop(), key), asyncio.Lock())


async def _hub_after_save(row: dict, changed: dict, *, new: bool, mark: "int | None" = None) -> dict:
    """ACL-3245: одиночное подключение аккаунта создало строку карты — тот же вызов хаба, что у Add.

    Строка уже на машине; хаб не ответил или ключа нет — она ждёт в очереди. Занята другим байером — говорим, но
    строку не убираем: её только что создал сам юзер. Ничего здесь не роняет сохранение."""
    from src.web import user_accounts as _uacc

    if not new and (not changed or not _uacc.signed_in.current()):
        return {}      # nothing for the Hub, or nobody has signed in: the first sign-in sends the whole list
    mark = next(_uacc._order) if mark is None else mark      # ACL-3733: a save that fails late never replaces a newer one
    try:
        edit = not new and await asyncio.to_thread(_uacc.is_on_hub, row["account_name"])     # reads files
        if _uacc._removed_after(_uacc.me(), row["account_name"], mark):
            return {}       # ACL-3755: removed while this save was waiting: nothing of it is sent
        hub_row = ({"account_name": row["account_name"], **changed} if edit
                   else {k: row.get(k, "") for k in _uacc.ADD_FIELDS})
        answer = await _in_report_pool(functools.partial(_uacc.save_in_hub, hub_row, changed, edit=edit, mark=mark))
        if answer["status"] == "ok":
            res = answer["results"].get(_uacc._name_key(hub_row["account_name"])) or {}
            if res.get("similar_to"):       # ACL-3720
                return {"hub": "refused", "hub_message": f"The hub refused it: "
                        f"{_uacc.similar_refusal(res['similar_to'])}. It is on this computer only."}
            if res.get("status") == "taken":
                return {"hub": "taken", "hub_message": f"Already at {res.get('by_name') or 'another buyer'} in the hub: "
                        "it was added to this computer only."}
            if res.get("status") in ("added", "already_mine"):
                _uacc.restore([hub_row["account_name"]], since=mark)   # ACL-3601: added again after a removal
                return {"hub": "sent"}
        if answer["status"] == "refused":
            return {"hub": "refused", "hub_message": f"The hub refused it ({answer.get('error')}): "
                    "it is on this computer only."}
        await _in_report_pool(functools.partial(_uacc.remember_for_hub, answer, [hub_row], edit=edit, mark=mark))
        if not _uacc.signed_in.current() and not _web_child.is_web_child():
            return {"hub": "pending", "hub_message": "Not in the hub: add it again after you sign in."}
        when = "after you sign in to the hub" if answer["status"] == "no_key" else "on the next sync"
        return {"hub": "pending", "hub_message": f"Not in the hub yet: ACL sends it {when}."}
    except Exception:  # noqa: BLE001 — сохранение уже прошло; строку отложить не вышло — говорим прямо
        logging.getLogger(__name__).warning("Account connect: hub step failed.", exc_info=True)
        return {"hub": "not_queued", "hub_message": "Saved on this computer only: ACL could not send it to the hub "
                "or keep it for later. Add it again with «Add accounts to my map»."}



def _spend_period(date_from: str, date_to: str, span: str = "") -> tuple[str, str]:
    from datetime import date

    if span == "all" or not date_from.strip():
        raise ValueError("Live account spend requires a date range. Select dates instead of Maximum.")
    start = date.fromisoformat(date_from.strip())
    end = date.fromisoformat(date_to.strip() or date_from.strip())
    if end < start:
        raise ValueError("End date must be on or after start date.")
    return start.isoformat(), end.isoformat()


#: «Не передали» и «передали пустое» — разные вещи: у аккаунта, который
#: ещё ни разу не читали по странам, разбивка равна None, и принять это за
#: «возьми из хранилища» значило бы лишний раз читать диск на каждом опросе.
_NOT_GIVEN = object()


def _split_plan(account: str, date_from: str, date_to: str, *,
                reading=_NOT_GIVEN, split=_NOT_GIVEN) -> dict:
    """Нужна ли пострановая разбивка этому аккаунту за эти даты (ACL-1282).

    Считается по **дочитанному** показанию спенда — то есть после того, как
    чтение закончилось, а не до него (ACL-1288). До правки решение принимали
    в момент запуска, и сравнивали с прошлой суммой: нажатие, на котором
    деньги как раз изменились, разбивку не перечитывало, это делало только
    следующее. На закрытых датах незаметно, на сегодняшних экран показывал
    свежий спенд рядом с разбивкой от старого — и выглядел согласованным.

    Пока чтение идёт, сравнивать не с чем: запись «читаю» суммы не несёт.
    Поэтому решение и спрашивают там же, где узнают, что чтение кончилось.

    Вопрос без ответа — не повод не читать: любая поломка здесь отвечает
    «нужна». Лишний отчёт в кабинете дороже, но молча потерянная разбивка
    выглядит как «страны не читаются вовсе», а это неправда, которую с
    экрана не отличить.
    """
    from src.analysis_agent import account_spend, country_split
    from src.web import account_links

    try:
        # Страны считаем так же, как их показывает карта: «KW» и «Kuwait» —
        # одна страна. Разными их считало бы только это место, и аккаунт
        # навсегда оказался бы «в нескольких странах».
        countries = len({
            str(v).strip().casefold()
            for v in account_links.values_for(account, "country") if str(v).strip()
        })
        # Показание и разбивку берём те самые, которые уже прочитаны рядом.
        # Перечитать хранилище значило бы решать про другое чтение, чем то,
        # что уедет на экран: между двумя чтениями успевает начаться новое, и
        # решение приняли бы по записи «читаю» — без суммы (ревью 23.09).
        if split is _NOT_GIVEN:
            split = country_split.get_split(account, date_from, date_to)
        if reading is _NOT_GIVEN:
            reading = account_spend.get_reading(account, date_from, date_to)
        ok = getattr(reading, "state", "") == "ok"
        why = country_split.why_split_is_needed(
            countries=countries, split=split,
            spend_finished_at=str(getattr(reading, "finished_at", "") or "") if ok else "",
            spend=getattr(reading, "spend", None) if ok else None,
            currency=str(getattr(reading, "currency", "") or "") if ok else "",
        )
    except Exception:  # pragma: no cover - решение не должно ронять чтение
        return {"needed": True, "why": "could not tell whether the split is fresh"}
    return {"needed": bool(why), "why": why}


def _mlx_batch_refusal(form, account: str) -> JSONResponse | None:
    """ACL-1826: пачка уже потеряла общую сессию Multilogin слота — этот старт пропускаем.

    Страница шлёт `batch` (один id на нажатие Read all / Publish all). Без него
    поведение прежнее: одиночные нажатия не пропускаются.
    """
    batch = str(form.get("batch") or "").strip()
    if not batch:
        return None
    from src.fb_api import mlx_session

    skip = mlx_session.refusal(batch, mlx_session.instance_of(account), account)
    if not skip:
        return None
    return JSONResponse({"ok": False, "error": skip["message"], "code": skip["code"], "skipped": True},
                        status_code=409)


@app.post("/account-spend/read")
async def account_spend_read(request: Request) -> JSONResponse:
    """Прочитать спенд с аккаунта. Только по нажатию человека.

    Никакого расписания: обход живых аккаунтов по таймеру уже однажды
    предшествовал чекпоинту на телефон, и это не повторяется.
    """
    from src.analysis_agent import account_spend

    form = await read_form(request)
    account = (form.get("account") or "").strip()
    if not account:
        return JSONResponse({"ok": False, "error": "account is required"}, status_code=400)
    await _opauth.require_account(account)
    skipped = _mlx_batch_refusal(form, account)
    if skipped is not None:
        return skipped
    # Период приходит с экрана: число, снятое не за тот отрезок, который
    # показан рядом, выглядело бы расхождением источников, а было бы ответом
    # на другой вопрос.
    try:
        date_from, date_to = _spend_period(str(form.get("date_from") or ""), str(form.get("date_to") or ""), str(form.get("span") or ""))
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    try:
        with user_started_action():      # ACL-2272: this button is the person's own press
            reading = account_spend.start_read(account, date_from, date_to)
    except Exception:
        return JSONResponse({"ok": False, "error": "Could not start or save the reading. Check disk space and retry."}, status_code=503)
    # Нужно ли после этого спрашивать кабинет про страны, отвечает опрос
    # состояния: там видно дочитанную сумму (ACL-1288).
    return JSONResponse({"ok": True, "reading": reading.to_dict()})


async def _shot_in_scope(shot_id: str) -> bool:
    """Web: the picture belongs to an account the person sees now."""
    from src.analysis_agent import account_spend

    if not _web_child.is_web_child():
        return True
    try:
        rows = _opauth._rows(await asyncio.to_thread(_opauth.scope))
    except _opauth.Denied:
        return False
    return any(account_spend.shot_belongs_to(shot_id, str(r.get("account_name") or "")) for r in rows)


@app.get("/account-spend/status-shot/{shot_id}")
async def account_spend_status_shot(shot_id: str) -> Response:
    """Снимок проблемного состояния кабинета (ACL-1430) — только по его id.

    Путь с экрана не принимается: `status_shot_path` знает одну папку
    снимков и строгий вид имени, всё прочее — 404.
    """
    from src.analysis_agent import account_spend

    path = account_spend.status_shot_path(shot_id)
    if path is None or not await _shot_in_scope(shot_id):
        return JSONResponse({"error": "Screenshot not found"}, status_code=404)
    return FileResponse(str(path), media_type="image/png")


@app.get("/account-spend/status-shot/{shot_id}/view")
async def account_spend_status_shot_view(shot_id: str) -> Response:
    """Запасной путь кнопки Copy screenshot: браузер не дал положить картинку
    в буфер — открываем её во вкладке с подсказкой, как скопировать руками."""
    from html import escape

    from src.analysis_agent import account_spend

    if account_spend.status_shot_path(shot_id) is None or not await _shot_in_scope(shot_id):
        return JSONResponse({"error": "Screenshot not found"}, status_code=404)
    src = escape(f"/account-spend/status-shot/{shot_id}")
    return HTMLResponse(
        "<!doctype html><html><head><meta charset=\"utf-8\"><title>Account status screenshot</title>"
        "<style>body{font:14px system-ui,sans-serif;margin:16px;background:#fff;color:#222}"
        "img{max-width:100%;border:1px solid #ccc}</style></head><body>"
        "<p>Right-click → Copy image</p>"
        f"<img src=\"{src}\" alt=\"Account status screenshot\"></body></html>"
    )


@app.post("/account-spend/read-countries")
async def account_spend_read_countries(request: Request) -> JSONResponse:
    """Прочитать пострановую разбивку аккаунта. Только по нажатию человека.

    То же правило, что и у чтения спенда: никакого расписания. Обход живых
    кабинетов по таймеру уже однажды предшествовал чекпоинту на телефон.

    Чтение дорогое — оно создаёт в кабинете отчёт и выставляет в нём период и
    разрезы, — поэтому запускается в фоне и сразу отвечает «running». Ответ
    смотрят через `/account-spend/countries`.
    """
    from src.analysis_agent import country_split

    form = await read_form(request)
    account = (form.get("account") or "").strip()
    if not account:
        return JSONResponse({"ok": False, "error": "account is required"}, status_code=400)
    await _opauth.require_account(account)
    skipped = _mlx_batch_refusal(form, account)
    if skipped is not None:
        return skipped
    try:
        date_from, date_to = _spend_period(
            str(form.get("date_from") or ""), str(form.get("date_to") or ""),
            str(form.get("span") or ""),
        )
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    try:
        with user_started_action():      # ACL-2272: the person's own press
            split = country_split.start_split(account, date_from, date_to)
    except Exception:
        return JSONResponse(
            {"ok": False, "error": "Could not start or save the country reading. "
                                   "Check disk space and retry."},
            status_code=500,
        )
    return JSONResponse({"ok": True, "split": split.to_dict()})


@app.get("/account-spend/countries")
@_off_loop
def account_spend_countries(
    date_from: str = "", date_to: str = "", span: str = ""
) -> JSONResponse:
    """Сколько потрачено на каждую страну — по прочитанным аккаунтам.

    **Страны берутся из показаний, а не из карты аккаунтов.** В этом весь
    смысл: деньги нередко уходят на страну, к которой аккаунт не привязан, и
    показывать их под привязанной страной значит показывать неправду.
    Страна, которой в отчёте ещё нет, приходит с пометкой `known: false` —
    дешборду остаётся открыть под неё раздел, а не умолчать о ней.

    Ошибка чтения отчёта не должна прятать уже снятые показания: страны
    отдаются и тогда, когда книга не читается, просто без пометок.
    """
    from src.analysis_agent import country_split

    try:
        date_from, date_to = _spend_period(date_from, date_to, span)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    allowed = _opauth.allowed_labels()

    def visible(label: str) -> bool:
        return allowed is None or _opauth.account_key(label) in allowed

    splits = {k: v for k, v in country_split.all_splits(date_from, date_to).items() if visible(k)}
    totals = country_split.totals_by_country(date_from, date_to, only=None if allowed is None else set(splits))

    known: set[str] = set()
    note = ""
    try:
        report, _df, _warnings = get_cached_report()
        _enrich_country_overview(report)
        for section in report.get("countries") or []:
            name = str((section or {}).get("country") or "").strip()
            if name:
                known.add(name.casefold())
    except Exception as exc:  # книга не прочиталась — показания всё равно наши
        note = f"Could not tell which countries are already on the report: {exc}"

    for row in totals:
        row["known"] = row["country"].casefold() in known if known else None

    return JSONResponse({
        "ok": True,
        "date_from": date_from,
        "date_to": date_to,
        "running": [a for a in country_split.running_now() if visible(a)],
        "countries": totals,
        "splits": splits,
        "note": note,
    })


@app.post("/report-problem")
async def report_problem(request: Request) -> JSONResponse:
    """Пожаловаться из лаунчера: человек пишет, машина прикладывает факты.

    Сегодня о поломке узнают из сообщения в переписке и фотографии экрана —
    пересказанных, с опозданием и без фактов самой машины (ACL-354).

    Окружение собирается здесь, а не человеком: версия потока, метка машины,
    период на экране и последние отказавшие шаги. Всё это уже вычищено от
    номеров кабинетов и профилей — тем же вычистителем, что и телеметрия.

    **Неудача отправки не выдаётся за удачу.** Задача требует этого прямо:
    «not falsely reported after a delivery failure». Пустой номер события —
    это «не ушло», и так и сказано.
    """
    from src import acl_sentry

    form = await read_form(request)
    text = (form.get("text") or "").strip()
    if not text:
        return JSONResponse(
            {"ok": False, "error": "Write what went wrong — even one line helps."},
            status_code=400,
        )

    if len(text) > 4000:
        return JSONResponse({"ok": False, "error": "Keep the report within 4000 characters."}, status_code=400)

    context: dict[str, Any] = {
        "where": (form.get("where") or "").strip()[:200],
        "period": {k: str(form.get(k) or "")[:40] for k in ("from", "to", "span")},
    }
    try:
        from src.fb_ads_rpa import run_telemetry, telemetry_sync

        context["version"] = telemetry_sync.flow_version()
        context["machine"] = telemetry_sync.machine_identity()[0]
        failed = [
            {k: r.get(k) for k in ("ts", "step", "campaign", "diag") if k in r}
            for r in run_telemetry.load()[-400:]
            if r.get("ok") is False
        ]
        context["last_failures"] = failed[-8:]
    except Exception as exc:  # окружение не собралось — обращение всё равно уходит
        context["context_error"] = str(exc)[:200]

    event_id = ""
    try:
        event_id = acl_sentry.report_problem(text, context=context)
    except Exception as exc:
        return JSONResponse(
            {"ok": False, "error": "Report submission was not confirmed. Your text is still available; retry when ready."}, status_code=502
        )
    if not event_id:
        return JSONResponse(
            {"ok": False,
             "error": "Reporting is switched off on this machine, so nothing was sent."},
            status_code=503,
        )
    # An SDK event ID confirms local queue acceptance, not network delivery.
    return JSONResponse({"ok": True, "queued": True, "event_id": event_id}, status_code=202)


@app.post("/account-spend/turn-off")
async def account_spend_turn_off(request: Request) -> JSONResponse:
    """Выключить одну кампанию или одно объявление на живом аккаунте.

    Первый маршрут ACL, который меняет чужой кабинет, а не читает его.
    Поэтому здесь **только выключение**: включить отсюда нельзя (решение
    владельца 12.09). Выключение денег не тратит, включение тратит, и обратный
    ход человек делает руками в Ads Manager, где видит последствия.

    Как и чтение, это только по нажатию человека: никакого расписания и
    никаких списков «выключить всё подряд».
    """
    from src.analysis_agent import account_spend

    form = await read_form(request)
    account = (form.get("account") or "").strip()
    level = (form.get("level") or "").strip()
    object_id = (form.get("object_id") or "").strip()
    if not account or not object_id:
        return JSONResponse({"ok": False, "error": "account and object_id are required"}, status_code=400)
    if level not in ("campaign", "ad"):
        return JSONResponse({"ok": False, "error": "level must be campaign or ad"}, status_code=400)
    grant = await _opauth.require_account(account)
    from src.analysis_agent import account_spend_api

    if account_spend_api.api_enabled():
        # ACL-1945: под `ACL_FB_BACKEND=api` выключаем по id через Graph API из профиля,
        # а не кликом по тумблеру; период тут ни к чему — таблицу никто не читает.
        return await _turn_off_via_api(form, account, level, object_id, grant)
    if _web_child.is_web_child():
        return JSONResponse({"ok": False, "error": _web_child.UNAVAILABLE_WEB_MESSAGE}, status_code=403)
    try:
        date_from, date_to = _spend_period(str(form.get("date_from") or ""), str(form.get("date_to") or ""), str(form.get("span") or ""))
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    # В отдельный поток, а не здесь. Playwright тут синхронный, и вызов его из
    # работающего цикла asyncio кончается `RuntimeError: Cannot enter into
    # task ... while another task is being executed` — то есть выключение
    # падает, ни разу не тронув страницу. Чтение по той же причине живёт в
    # своём потоке (`start_read`); я про это забыл, и первое же живое нажатие
    # 12.09 упёрлось ровно в это.
    from starlette.concurrency import run_in_threadpool

    try:
        result = await run_in_threadpool(
            account_spend.turn_off,
            account, level, object_id,
            parent_id=(form.get("parent_id") or "").strip(),
            expected_name=(form.get("name") or "").strip(),
            date_from=date_from, date_to=date_to,
            # Кто нажал. Берём ту же подпись, которой дешборд всюду называет
            # хозяина машины; пустая — честнее выдуманной.
            requester=(os.environ.get("MY_CM_NAME") or "").strip(),
        )
    except Exception:
        return JSONResponse({"ok": False, "error": "Could not reach the account. Check the Adopy Campaign Manager window."}, status_code=503)
    return JSONResponse({"ok": True, "result": result.to_dict()})


async def _turn_off_via_api(form, account: str, level: str, object_id: str, grant=None) -> JSONResponse:
    """Выключение по id через Graph API (ACL-1945). Тот же ответ, что у RPA-пути."""
    from datetime import datetime, timezone
    from starlette.concurrency import run_in_threadpool

    from src.analysis_agent import account_spend, account_spend_api
    from src.web import publish_jobs

    requester = _web_child.web_user() or (os.environ.get("MY_CM_NAME") or "").strip()
    name = str(form.get("name") or "").strip()
    parent_id = (form.get("parent_id") or "").strip()
    # Робот строит кампании в этом профиле — отказ сразу, а не очередь за замком профиля.
    # Под замком `turn_off` спросит ещё раз: `since` помнит и задание, успевшее
    # закончиться, пока мы ждали.
    since = datetime.now(timezone.utc).isoformat()
    try:
        busy = publish_jobs.profile_in_use(account_spend._profile_key(account))
    except Exception:
        busy = True
    if busy:
        result = account_spend_api._api_result(account, level, object_id, name, requester)
        result.error = account_spend_api.PROFILE_BUSY_ERROR
        account_spend._record_turn_off(result)
        return JSONResponse({"ok": False, "busy": True, "error": result.error,
                             "result": result.to_dict()}, status_code=409)
    try:
        result = await run_in_threadpool(
            _opauth.run, grant, account_spend_api.turn_off, account, level, object_id, label=account,
            parent_id=parent_id, expected_name=name, requester=requester,
            profile_busy=lambda key: publish_jobs.profile_in_use(key, since=since),
        )
    except _opauth.Denied as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=exc.status)
    except Exception:
        return JSONResponse({"ok": False, "error": "Could not reach the account. Check the launcher window."}, status_code=503)
    body = {"ok": True, "result": result.to_dict()}
    if result.error == account_spend_api.PROFILE_BUSY_ERROR:
        body["busy"] = True
    return JSONResponse(body)


@app.get("/account-spend/turn-off-history")
async def account_spend_turn_off_history(request: Request) -> JSONResponse:
    """Что дешборд менял в этом кабинете — и чем это кончилось.

    Журнал писался с первого же живого нажатия, но прочитать его было негде:
    файл рос, а на экране от него не было ничего. Запись, которую никто не
    может открыть, не отвечает на вопрос «почему это выключилось вчера» — она
    только позволяет сказать, что ответ где-то есть.

    Отдаём как есть, включая отказы: попытка, которая не сработала, — это тоже
    то, что человек делал с живым аккаунтом, и прятать её значило бы
    показывать журнал, в котором всё всегда получалось.
    """
    from src.analysis_agent import account_spend

    account = (request.query_params.get("account") or "").strip()
    if not account:
        return JSONResponse({"ok": False, "error": "account is required"}, status_code=400)
    await _opauth.require_account(account, projection=False)
    try:
        limit = max(1, min(200, int(request.query_params.get("limit") or 20)))
    except ValueError:
        limit = 20
    try:
        rows = account_spend.turn_off_history(limit=limit, account=account)
    except Exception:
        # Журнал — рассказ о работе, а не сама работа: его поломка не повод
        # ронять страницу, на которой человек останавливает кампании. Но и
        # выдавать её за пустой журнал нельзя. Пустой список значит «здесь
        # ничего не меняли» — самый успокаивающий ответ из возможных, и
        # отдавать его вместо «прочитать не удалось» хуже, чем промолчать:
        # человек уходит уверенным в том, чего никто не проверял.
        return JSONResponse(
            {"ok": False, "error": "The record could not be read."},
            status_code=500,
        )
    return JSONResponse({"ok": True, "entries": rows})


@app.post("/account-spend/open-profile")
async def account_spend_open_profile(request: Request) -> JSONResponse:
    """Поднять профиль аккаунта автоматизацией и оставить окно открытым.

    Чтение умеет только цепляться к уже открытому окну — перезапуск ради
    одного числа разлогинивает аккаунт. Поднять профиль так, чтобы к нему
    можно было прицепиться, до сих пор умел только путь публикации.
    """
    from src.analysis_agent import account_spend

    form = await read_form(request)
    account = (form.get("account") or "").strip()
    if not account:
        return JSONResponse({"ok": False, "error": "account is required"}, status_code=400)
    # to_thread, а не starlette: свежая установка не должна зависеть от
    # пакета, которого нет в requirements.txt
    grant = await _opauth.require_account(account)
    ok, message = await _opauth.execute(grant, account_spend.open_for_automation, account, label=account)
    # ACL-1518: окно, открытое руками, теперь переоткрывается путём Publish.
    # ACL-1562: сразу, без условий. Мягкая остановка не закрыла окно — это
    # не конфликт, а простой ответ строке, как у чтения: не 409.
    if not ok and getattr(message, "code", "") == account_spend.HAND_OPEN_CODE:
        return JSONResponse({"ok": False, "message": str(message), "code": account_spend.HAND_OPEN_CODE})
    return JSONResponse({"ok": ok, "message": message}, status_code=200 if ok else 409)


_OPEN_INFLIGHT: "dict[str, asyncio.Future]" = {}
# Короче клиентских 75 с: тогда человек видит ответ сервера, а не свой таймаут.
OPEN_WAIT_S = 70.0
OPEN_TIMEOUT_MESSAGE = ("The profile opened but did not answer \u2014 check its window in Multilogin "
                        "(login, checkpoint), then press Connect again.")
OPEN_ALREADY_MESSAGE = ("This profile is already being opened \u2014 wait for it to finish, "
                        "then press Connect again.")


@app.post("/mlx-profile-open")
async def mlx_profile_open(request: Request) -> JSONResponse:
    """Поднять найденный в Multilogin профиль — ещё до подключения аккаунта.

    Порядок работы человека: нашёл профиль в поиске, открыл, посмотрел в самом
    кабинете что нужно, подключил. Прежде дешборд соглашался открыть профиль
    только у аккаунта, который уже в карте, — а чтобы попасть в карту, он же
    требовал номер кабинета, который знает открытый профиль. Круг замкнутый, и
    выйти из него можно было только вписав номер руками.
    """
    from src.analysis_agent import account_spend

    form = await read_form(request)
    profile_id = (form.get("profile_id") or "").strip()
    if not profile_id:
        return JSONResponse({"ok": False, "error": "profile_id is required"}, status_code=400)
    grant = await _opauth.require_profile(profile_id, (form.get("folder_id") or "").strip(),
                                           (form.get("instance") or "A").strip())
    assignment_ref = (form.get("assignment_ref") or "").strip()
    if grant is not None and assignment_ref and grant.assignment != assignment_ref:
        return JSONResponse({"ok": False, "error": "The account assignment changed. Refresh the Feed."}, status_code=403)
    # ACL-1588: один открывающий вызов на profile_id. Клиент перестаёт ждать по
    # таймауту, а поток открытия живёт дальше; без этой защиты «press Connect
    # again» запускал второе открытие того же профиля.
    existing = _OPEN_INFLIGHT.get(profile_id)
    if existing is not None and not existing.done():
        return JSONResponse({"ok": False, "already_opening": True,
                             "message": OPEN_ALREADY_MESSAGE}, status_code=409)
    task = asyncio.ensure_future(_opauth.execute(
        grant, account_spend.open_profile_for_automation,
        profile_id,
        (form.get("folder_id") or "").strip(),
        (form.get("instance") or "A").strip(),
        grant.account if grant else (form.get("name") or "").strip(),
        projection=False,
    ))
    _OPEN_INFLIGHT[profile_id] = task

    def _release(done, key=profile_id):
        if _OPEN_INFLIGHT.get(key) is done:
            _OPEN_INFLIGHT.pop(key, None)
        if not done.cancelled():
            done.exception()  # прочитано, чтобы asyncio не ругался на «забытое»

    task.add_done_callback(_release)
    try:
        # Ожидание ограничено, но поток не отменяется и профиль не убивается и
        # не перезапускается: просто отвечаем раньше, чем клиент потеряет терпение.
        ok, message = await asyncio.wait_for(asyncio.shield(task), OPEN_WAIT_S)
    except asyncio.TimeoutError:
        return JSONResponse({"ok": False, "timeout": True,
                             "message": OPEN_TIMEOUT_MESSAGE}, status_code=409)
    return JSONResponse({"ok": ok, "message": message}, status_code=200 if ok else 409)


@app.post("/account-probe/ad-account")
async def account_probe_ad_account(request: Request) -> JSONResponse:
    """Спросить у открытого профиля, какой у него рекламный кабинет.

    Подключая аккаунт, дешборд до сих пор просил человека вставить номер, если
    профиль на этой машине не открывали. Номер знает сам кабинет — Ads Manager
    называет его в своём адресе.
    """
    from src.analysis_agent import account_spend

    form = await read_form(request)
    profile_id = (form.get("profile_id") or "").strip()
    if not profile_id:
        return JSONResponse({"ok": False, "error": "profile_id is required"}, status_code=400)
    grant = await _opauth.require_profile(profile_id, (form.get("folder_id") or "").strip(),
                                          (form.get("instance") or "A").strip())
    found = await _opauth.execute(
        grant, account_spend.read_ad_account,
        profile_id,
        (form.get("folder_id") or "").strip(),
        (form.get("instance") or "A").strip(),
        projection=False,
    )
    return JSONResponse(found)


@app.get("/account-spend/status")
async def account_spend_status(
    account: str = "", date_from: str = "", date_to: str = "", span: str = ""
) -> JSONResponse:
    from src.analysis_agent import account_spend, country_split

    try:
        date_from, date_to = _spend_period(date_from, date_to, span)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    if account.strip():
        await _opauth.require_account(account.strip(), projection=False)
        # Пострановое чтение отдаётся здесь же, а не отдельным маршрутом.
        # Оба показания живут в одной клетке строки и снимаются за один и тот
        # же период; второй опрос ходил бы за тем же аккаунтом в те же
        # секунды и удваивал бы запросы ради разделения, которого на экране
        # нет. `split` отсутствует, пока страны у этого аккаунта не читали.
        reading = account_spend.get_reading(account.strip(), date_from, date_to)
        answer = {
            "ok": True,
            "reading": reading.to_dict(),
            "split": country_split.get_split(account.strip(), date_from, date_to),
            # ACL-1518/1562: строка «окно открыто руками — переоткрываем», пока
            # оно переоткрывается (чтение спенда, стран или «open profile»).
            # Пусто — не переоткрываем. Ключ прежний, его читает страница.
            "waiting": account_spend.hand_wait_note(account.strip()),
        }
        # ACL-1288: решение о странах едет вместе с готовым чтением — по нему
        # его и принимают. Пока чтение идёт, решать не по чему: у записи
        # «читаю» нет суммы, с которой сравнивают разбивку.
        if reading.state == "ok":
            answer["plan"] = _split_plan(account.strip(), date_from, date_to,
                                         reading=reading, split=answer["split"])
        return JSONResponse(answer)
    allowed = await asyncio.to_thread(_opauth.allowed_labels)
    return JSONResponse(
        {
            "ok": True,
            "date_from": date_from,
            "date_to": date_to,
            "running": [a for a in account_spend.running_now() if allowed is None or _opauth.account_key(a) in allowed],
            "readings": {
                a: r.to_dict()
                for a, r in account_spend.all_readings(date_from, date_to).items()
                if allowed is None or _opauth.account_key(a) in allowed
            },
        }
    )


# ───────────────────────── обновление структуры, не зависящее от дат (ACL-2063) ─────────────────────────


@app.post("/account-refresh/page-open")
async def account_refresh_page_open(request: Request) -> JSONResponse:
    from starlette.concurrency import run_in_threadpool
    from src.analysis_agent import account_refresh as refresh, campaign_inventory as ci

    if not ci.backend_ready():
        return JSONResponse({"ok": False, "code": ci.NEEDS_API_CODE, "error": ci.NEEDS_API_MESSAGE}, status_code=409)
    form = await read_form(request)
    accounts = refresh.dashboard_accounts()
    if accounts:
        refused = _mlx_batch_refusal(form, accounts[0])
        if refused is not None:
            return refused
    try:
        q = refresh.queue()
        result = await run_in_threadpool(q.page_open, port=request.url.port or 80,
                                        # Web never reads accounts on a schedule: only a person's own action.
                                        view_only=_web_child.is_web_child()
                                        or str(form.get("view_only") or "").lower() in {"1", "true"})
        q.start()
    except (OSError, RuntimeError, ValueError):
        return JSONResponse({"ok": False, "error": "Account refresh could not start. Check saved settings and retry."}, status_code=503)
    return JSONResponse({"ok": True, **result})


@app.post("/account-refresh/request")
async def account_refresh_request(request: Request) -> JSONResponse:
    from starlette.concurrency import run_in_threadpool
    from src.analysis_agent import account_refresh as refresh, campaign_inventory as ci

    form = await read_form(request)
    trigger = str(form.get("trigger") or "").strip()
    if trigger not in {"attention", "retry"}:
        return JSONResponse({"ok": False, "error": "trigger must be attention or retry"}, status_code=400)
    if not ci.backend_ready():
        return JSONResponse({"ok": False, "code": ci.NEEDS_API_CODE, "error": ci.NEEDS_API_MESSAGE}, status_code=409)
    account = refresh.resolve_account(str(form.get("account") or ""))
    if account is None:
        return JSONResponse({"ok": False, "error": "This account is no longer on the dashboard."}, status_code=404)
    await _opauth.require_account(account)
    refused = _mlx_batch_refusal(form, account)
    if refused is not None:
        return refused
    try:
        q = refresh.queue()
        result = await run_in_threadpool(q.request, account, trigger, force=trigger == "retry")
        q.start()
    except (OSError, RuntimeError, ValueError):
        return JSONResponse({"ok": False, "error": "Account refresh could not be queued. Check saved settings and retry."}, status_code=503)
    return JSONResponse({"ok": True, **result})


def _lock_holds(accounts) -> dict:
    """ACL-2653: `{account: {reason, next, at, seen, person_lock}}` of the profiles held by a Facebook lock (local file only)."""
    try:
        from src.fb_api import account_blocks

        return {a: {k: v.get(k) for k in ("kind", "code", "reason", "next", "at", "seen", "person_lock", "page", "title")}
                for a, v in account_blocks.view(list(accounts)).items() if v.get("person_lock")}
    except Exception:  # noqa: BLE001 - an unreadable hold file never breaks the page
        return {}


def _account_holds(accounts) -> dict:
    """ACL-2652: `{account: {kind, reason, next, at}}` of the profiles that wait for a person (local file only)."""
    try:
        from src.fb_api import account_blocks

        return {a: {k: v[k] for k in ("kind", "code", "reason", "next", "at")}
                for a, v in account_blocks.view(list(accounts)).items()}
    except Exception:  # noqa: BLE001 - an unreadable hold file never breaks the state
        return {}


@app.get("/account-refresh/state")
@_off_loop
def account_refresh_state() -> JSONResponse:
    from src.analysis_agent import account_refresh as refresh, campaign_inventory as ci

    try:
        accounts = refresh.dashboard_accounts()
        allowed = _opauth.allowed_labels()
        if allowed is not None:
            accounts = [a for a in accounts if _opauth.account_key(a) in allowed]
        state = refresh.queue().state()
    except (OSError, RuntimeError, ValueError):
        return JSONResponse({"ok": False, "error": "Saved account refresh state is unavailable. Check the settings backup."}, status_code=503)
    state["rows"] = {a: value for a, value in state["rows"].items() if a in accounts}
    if allowed is not None:
        def shown(a) -> bool:
            return _opauth.account_key(a) in allowed

        state["reading"] = [a for a in state["reading"] if shown(a)]
        state["running"] = state["reading"][0] if state["reading"] else None
        state["queued"] = [q for q in state["queued"] if shown(q["account"])]
        if (state.get("halt") or {}).get("account") and not shown(state["halt"]["account"]):
            state["halt"] = {**state["halt"], "account": ""}
    return JSONResponse({"ok": True, **state, "holds": _account_holds(accounts), "locks": _lock_holds(accounts),
                         "accounts": ci.summaries(accounts),
                         "needs_api": not ci.backend_ready()})


# ───────────────────────── опись кампаний для Home (ACL-1798) ─────────────────────────
# Только чтение. Чтение Meta запускает ТОЛЬКО POST /campaign-inventory/read (по
# нажатию человека, через ту же очередь, что Read spend). Остальные маршруты —
# локальные: берут сохранённый снимок и книгу статистики, Meta не трогают.


def _inventory_bi(account: str, countries: list[str], date_from: str, date_to: str, span: str):
    """BI из книги для аккаунта: `(данные | None, пометка)`. Сбой книги — не сбой описи."""
    from src.analysis_agent.campaign_inventory import merge_attribution
    from src.analysis_agent.morning_report import build_tree_attribution

    names = [c.strip() for c in countries if c and c.strip()]
    if not names:
        return None, "This account is not placed in a country, so no statistics rows can be matched"
    try:
        _report, df, _warnings = get_cached_report()
    except Exception as exc:  # noqa: BLE001
        return None, f"Could not read statistics: {exc}"
    if df is None:
        return None, "There are no statistics yet"
    date_from, date_to, span = date_from.strip(), date_to.strip(), span.strip()
    if not date_from and not date_to and span != "all":
        date_from, date_to = _month_to_date(_workbook_dates(df))
    frame = _filter_by_period(df, date_from, date_to) if (date_from or date_to) else df
    parts = []
    for country in dict.fromkeys(names):
        try:
            alias = workbook_alias_for(df, country, account)
            got = build_tree_attribution(frame, country, alias)
        except Exception as exc:  # noqa: BLE001
            return None, f"Workbook numbers failed: {exc}"
        if got.get("has_data"):
            parts.append(got)
    if not parts:
        return {"campaigns": {}, "ads": {}}, "The workbook has no rows for this account in the period"
    return merge_attribution(parts), ""


def _inventory_goal_context(countries: list[str]) -> dict:
    """Цель CPA (My Goals) и бенчмарк CPA страны — вход для колонок Goal/Benchmark CPA и подсказок.

    Только чтение локальных настроек, Meta и книгу не трогает. Нет значения — `None` и
    причина словами: таблица пишет её рядом с тире, а не выдумывает число.
    """
    country = next((c.strip() for c in countries if c and c.strip()), "")
    out: dict = {"country": country, "goal_cpa": None, "goal_ftd": None, "benchmark_cpa": None,
                 "goal_note": "", "benchmark_note": ""}
    if not country:
        out["goal_note"] = out["benchmark_note"] = "This account is not placed in a country"
        return out
    try:
        from src.web import goals as goals_store
        from src.web.buyer import default_cm

        who = (os.environ.get("MY_CM_NAME") or default_cm() or "").strip()
        goal = next((g for g in goals_store.for_cm(who, []) if (g.get("country") or "").strip().casefold()
                     == country.casefold()), None)
        cpa = float(goal.get("cpa") or 0) if goal else 0.0
        if cpa > 0:
            out["goal_cpa"] = cpa
            out["goal_ftd"] = int(goal.get("ftd") or 0) or None
        else:
            out["goal_note"] = f"No CPA goal is set for {country} in My Goals"
    except Exception:  # noqa: BLE001 — цели не должны ронять опись
        out["goal_note"] = "My Goals could not be read"
    try:
        from config.benchmarks import get_benchmark

        cap = get_benchmark(country).get("max_cpa")
        if cap is not None and float(cap) > 0:
            out["benchmark_cpa"] = float(cap)
        else:
            out["benchmark_note"] = f"No benchmark CPA is set for {country}"
    except Exception:  # noqa: BLE001
        out["benchmark_note"] = "The benchmark could not be read"
    return out


def _inventory_context(request: Request, account: str):
    """Снимок аккаунта, BI и сводка соединения — для маршрутов описи (без Meta)."""
    from src.analysis_agent import campaign_inventory as ci

    q = request.query_params
    snap = ci.get_snapshot(account)
    if snap is None:
        return None, {}, {"available": False, "note": ""}, {}
    bi, note = _inventory_bi(account, q.getlist("country"), q.get("date_from", ""),
                             q.get("date_to", ""), q.get("span", ""))
    joined, bi_summary = ci.join_bi(snap, bi)
    bi_summary["note"] = note
    return snap, joined, bi_summary, {}


@app.post("/campaign-inventory/read")
async def campaign_inventory_read(request: Request) -> JSONResponse:
    """Прочитать опись кампаний аккаунта. Только по нажатию, только `ACL_FB_BACKEND=api`.

    Тот же принцип, что у /account-spend/read: никакого расписания и опроса
    Meta. С бэкендом `rpa` отвечает отказом и не запускает ничего.
    """
    from src.analysis_agent import campaign_inventory as ci

    form = await read_form(request)
    account = (form.get("account") or "").strip()
    if not account:
        return JSONResponse({"ok": False, "error": "account is required"}, status_code=400)
    await _opauth.require_account(account)
    skipped = _mlx_batch_refusal(form, account)
    if skipped is not None:
        return skipped
    try:
        date_from, date_to = _spend_period(str(form.get("date_from") or ""), str(form.get("date_to") or ""),
                                           str(form.get("span") or ""))
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    try:
        with user_started_action():      # ACL-2272: the person's own press
            job = ci.start_read(account, date_from, date_to)
    except ci.NeedsApiBackend:
        return JSONResponse({"ok": False, "code": ci.NEEDS_API_CODE, "error": ci.NEEDS_API_MESSAGE},
                            status_code=409)
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": "Could not start the campaign read. Retry."},
                            status_code=503)
    return JSONResponse({"ok": True, **job})


@app.get("/campaign-inventory/status")
@_off_loop
def campaign_inventory_status(request: Request) -> JSONResponse:
    """Какие аккаунты читаются сейчас и что сохранено по каждому (сводки, без объектов)."""
    from src.analysis_agent import campaign_inventory as ci

    backend_ok = ci.backend_ready()
    accounts = [a for a in request.query_params.getlist("account") if a.strip()]
    allowed = _opauth.allowed_labels()
    if allowed is not None:
        if any(not any(_opauth.same_label(a, name) for name in allowed.known) for a in accounts):
            raise HTTPException(403, "This account is outside your current operational scope.")
        # ACL-3526: Home asks about the whole country; an account that is not ready yet has nothing to tell.
        accounts = [a for a in accounts or ci.summaries([]) if _opauth.account_key(a) in allowed]
    return JSONResponse({
        "ok": True,
        "backend": "api" if backend_ok else "rpa",
        "needs_api": not backend_ok,
        "message": "" if backend_ok else ci.NEEDS_API_MESSAGE,
        "running": [a for a in ci.running_now() if allowed is None or _opauth.account_key(a) in allowed],
        "accounts": {a: value for a, value in (ci.summaries(accounts) if accounts or allowed is None else {}).items()
                     if allowed is None or _opauth.account_key(a) in allowed},
    })


@app.get("/campaign-inventory/tree")
@_off_loop
def campaign_inventory_tree(request: Request) -> JSONResponse:
    """Кампании аккаунта из снимка с BI по точному имени. Дети — отдельным запросом."""
    from src.analysis_agent import campaign_inventory as ci

    account = request.query_params.get("account", "").strip()
    if not account:
        return JSONResponse({"ok": False, "error": "account is required"}, status_code=400)
    _opauth.check_read(account)
    snap, joined, bi_summary, _x = _inventory_context(request, account)
    if snap is None:
        return JSONResponse({"ok": True, "has_snapshot": False, "summary": ci.summary(None, ci.get_attempt(account)),
                             "rows": []})
    return JSONResponse({
        "ok": True,
        "has_snapshot": True,
        "summary": ci.summary(snap, ci.get_attempt(account)),
        "bi": bi_summary,
        "context": _inventory_goal_context(request.query_params.getlist("country")),
        "rows": ci.campaign_rows(snap, joined),
    })


@app.get("/campaign-inventory/children")
@_off_loop
def campaign_inventory_children(request: Request) -> JSONResponse:
    """Дети одного объекта из снимка: ad sets кампании или объявления ad set."""
    from src.analysis_agent import campaign_inventory as ci

    q = request.query_params
    account, level, parent = q.get("account", "").strip(), q.get("level", "").strip(), q.get("parent", "").strip()
    if not account or not parent or level not in ("adset", "ad"):
        return JSONResponse({"ok": False, "error": "account, parent and level (adset|ad) are required"},
                            status_code=400)
    _opauth.check_read(account)
    snap, joined, _bi_summary, _x = _inventory_context(request, account)
    if snap is None:
        return JSONResponse({"ok": True, "state": "not_read", "rows": [],
                             "note": "This account has not been read yet"})
    return JSONResponse({"ok": True, **ci.child_rows(snap, level, parent, joined)})


@app.get("/account-attribution")
def account_attribution(
    account: str = "", country: str = "", date_from: str = "", date_to: str = "", span: str = ""
) -> JSONResponse:
    """Числа книги по кампаниям и объявлениям одного аккаунта (ACL-1256).

    Та же выборка, что у строки аккаунта на карте: страна, имя из книги
    (`workbook_alias_for`) и период — пустой период значит «месяц по текущее
    число», как у карты. Значения отформатированы здесь, тем же `fmt_usd`, что
    и строка аккаунта: одна сумма не должна выглядеть по-разному в двух
    строках одной таблицы.
    """
    from src.analysis_agent.morning_report import build_tree_attribution

    account, country = account.strip(), country.strip()
    if not account or not country:
        return JSONResponse({"ok": False, "error": "account and country are required"}, status_code=400)
    _opauth.check_read(account)
    try:
        _report, df, _warnings = get_cached_report()
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"Could not read statistics: {exc}"}, status_code=503)
    if df is None:
        return JSONResponse({"ok": True, "has_data": False, "campaigns": {}, "ads": {}})
    date_from, date_to, span = date_from.strip(), date_to.strip(), span.strip()
    if not date_from and not date_to and span != "all":
        date_from, date_to = _month_to_date(_workbook_dates(df))
    frame = _filter_by_period(df, date_from, date_to) if (date_from or date_to) else df
    alias = workbook_alias_for(df, country, account)
    try:
        got = build_tree_attribution(frame, country, alias)
    except Exception as exc:  # pragma: no cover - кривая книга не должна ронять дерево
        return JSONResponse({"ok": False, "error": f"Workbook numbers failed: {exc}"}, status_code=500)

    from src.analysis_agent import bi_compare
    source = bi_compare.provenance(frame=frame) if bi_compare.SOURCE_COLUMN in frame else _report.get("source_info")

    def _shown(m: dict) -> dict:
        # ACL-1652: те же шесть значений, что в таблицах; прочерк — это null,
        # его рисует сам экран (`nodata`). CR 0.0% при лидах — настоящее число.
        spend, _l, _f, cpl, cpa, cr = metric_columns.metric_values(m["spend"], m["leads"], m["deposits"])
        ratios = metric_columns.ratios(m["spend"], m["leads"], m["deposits"])
        spend, cpl, cpa = (source_display.money(value, source) for value in (m["spend"], ratios["cpl"], ratios["cpa"]))
        dash = metric_columns.DASH
        return {
            "spend": spend,
            "leads": m["leads"],
            "deposits": m["deposits"],
            "cpl": None if cpl == dash else cpl,
            "cpa": None if cpa == dash else cpa,
            "cr": None if cr == dash else cr,
        }

    return JSONResponse({
        "ok": True,
        "has_data": got["has_data"],
        "date_from": date_from,
        "date_to": date_to,
        "alias": alias,
        "source": source,
        "campaigns": {k: _shown(v) for k, v in got["campaigns"].items()},
        "ads": {c: {a: _shown(v) for a, v in per.items()} for c, per in got["ads"].items()},
    })


# ACL-3553: traffic of all buyers for Home (rows, goals and advice: src/web/company_traffic.py).
@app.get("/api/company-traffic")
async def api_company_traffic(date_from: str = "", date_to: str = "", span: str = "") -> JSONResponse:
    from src.web import company_traffic

    status, data = await _in_report_pool(company_traffic.read, date_from, date_to, span)
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "private, no-store"})


# ACL-3737: the own lines of the named accounts, as the account map holds them now: after a read the feed replaces
# only these. Saved data only, nothing goes to Meta.
@app.get("/api/company-traffic/own")
@_off_loop
def api_company_traffic_own(account: list[str] = Query(default=[]), date_from: str = "", date_to: str = "",
                            span: str = "") -> JSONResponse:
    from copy import deepcopy

    try:
        report, df, _warnings = get_cached_report()
        date_from, date_to = resolve_period(df, date_from.strip(), date_to.strip(), span.strip())
        amap = _build_account_map_view(deepcopy(report_for_period(report, df, date_from, date_to)), df, date_from,
                                       date_to, span.strip(), only={name.casefold() for name in account})
    except Exception as exc:  # noqa: BLE001 - the feed keeps the line it has
        logging.getLogger(__name__).warning("Company traffic: an account line was not read: %s", type(exc).__name__)
        return JSONResponse({"error": "The account status could not be read."}, status_code=503)
    return JSONResponse({"items": _ct_own_accounts(amap)["items"]}, headers={"Cache-Control": "private, no-store"})


# ACL-3628: campaigns, ad sets and ads of one account of Home (src/web/account_contents.py).
@app.get("/api/company-traffic/account")
async def api_company_traffic_account(account: str = "", buyer: str = "", country: str = "", date_from: str = "",
                                      date_to: str = "", span: str = "", also: list[str] = Query(default=[]),
                                      ref: str = "") -> JSONResponse:
    from src.web import account_contents

    status, data = await _in_report_pool(account_contents.read, account, buyer, country, date_from, date_to, span, also, ref)
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "private, no-store"})


# ACL-3555: Home actions of one row (src/web/home_actions.py). Raise budget and Stop then go through /campaign-commands.
@app.get("/api/company-traffic/target")
async def api_home_target(country: str = "", account: str = "", adset: str = "", ref: str = "") -> JSONResponse:
    from src.web import home_actions

    status, data = await _in_report_pool(home_actions.target, country, account, adset, ref)
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "private, no-store"})


@app.get("/api/company-traffic/duplicate")
async def api_home_duplicate(country: str = "", account: str = "", adset: str = "", to: str = "") -> JSONResponse:
    from src.web import home_actions

    status, data = await _in_report_pool(home_actions.duplicate, country, account, adset, to)
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "private, no-store"})


@app.get("/account-map")
@_off_loop
def account_map_fragment(
    request: Request, date_from: str = "", date_to: str = "", span: str = "",
    compare: str = "", cmp_from: str = "", cmp_to: str = "",
) -> Response:
    """The account map alone, recomputed for a period.

    A fragment rather than a page reload: rebuilding the whole report to change
    a date range costs six seconds and throws away the reader's scroll position
    for a question that only concerns one block.
    """
    try:
        report, df, _warnings = get_cached_report()
    except Exception as exc:
        return HTMLResponse(f'<div class="amap-empty">Could not read statistics: {exc}</div>')

    from copy import deepcopy

    base_report = report
    period_cmp, compare_note = None, ""
    # Отчёт тоже считается за выбранный период — как на самой странице: строки аккаунтов карта пересчитывает сама,
    # а «Total · all countries» и книжные тоталы страны берутся из отчёта. С отчётом без периода итог показывал
    # все даты книги рядом со строками за выбранные (ACL-2384).
    date_from, date_to = resolve_period(df, date_from.strip(), date_to.strip(), span.strip())
    try:
        report = report_for_period(base_report, df, date_from, date_to)
    except PeriodReportError:
        return HTMLResponse('<div class="amap-empty">Could not calculate the selected period.</div>', status_code=503)
    if compare.strip():
        period_cmp, compare_note = _build_compare(
            base_report, df, date_from, date_to, span.strip(),
            compare.strip(), cmp_from.strip(), cmp_to.strip())
    # Enrichment belongs to this response, never the shared workbook cache.
    report = deepcopy(report)
    _enrich_country_overview(report)
    amap = _build_account_map_view(report, df, date_from.strip(), date_to.strip(), span.strip())
    response = templates.TemplateResponse(
        request,
        "_account_map.html",
        {
            "request": request,
            "amap": amap,
            "mlx": mlx_instance_labels(),
            "compare": period_cmp,
            "compare_fragment_note": compare_note,
        },
    )
    if _builder_access.enabled():
        response.headers["X-Accounts-Revision"] = amap.get("accounts_revision", "")     # ACL-3514
    return response


@app.get("/builder-panel")
@_off_loop
def builder_panel_fragment(
    request: Request, country: str = "", date_from: str = "", date_to: str = "", span: str = "",
    compare: str = "", cmp_from: str = "", cmp_to: str = "",
) -> Response:
    """Builder body of one country (`country` = the page's `cid`), for the first open (ACL-2672).

    The same block the page renders inline for countries that have drafts; the
    period parameters are those of the page so the account list matches it.
    """
    try:
        report, df, _warnings = get_cached_report()
    except Exception as exc:
        if _is_busy(exc):
            raise
        return HTMLResponse(f'<p class="empty-hint">Could not read statistics: {exc}</p>', status_code=503)

    from copy import deepcopy

    base_report = report
    date_from, date_to = resolve_period(df, date_from.strip(), date_to.strip(), span.strip())
    try:
        report = report_for_period(base_report, df, date_from, date_to)
    except PeriodReportError:
        return HTMLResponse('<p class="empty-hint">Could not calculate the selected period.</p>', status_code=503)
    # Как на странице: ссылки аккаунтов и чужие строки относятся к этому ответу, не к общему кэшу.
    report = deepcopy(report)
    _add_linked_accounts_to_builder(report)
    _drop_other_buyers_builder_rows(report)
    _drop_builder_hidden_rows(report)
    _enrich_country_overview(report)
    want = country.strip()
    found = next((c for c in report.get("countries", []) if _anchor_slug(c.get("country", "")) == want), None)
    if found is None:
        return HTMLResponse('<p class="empty-hint">This country is not in the report.</p>', status_code=404)
    period_cmp = None
    if compare.strip():
        period_cmp, _note = _build_compare(
            base_report, df, date_from, date_to, span.strip(),
            compare.strip(), cmp_from.strip(), cmp_to.strip())
    labels = list((found.get("open_recs") or {}).keys())
    html = _render_builder_panel(
        found, report=report, compare=period_cmp,
        account_preflight=_build_account_preflight(labels), draft_status=_load_draft_status())
    return HTMLResponse(html)


@app.get("/account-map/available")
@_off_loop
def account_map_available_fragment(
    request: Request, date_from: str = "", date_to: str = "", span: str = ""
) -> Response:
    """Только блок Available accounts — после Remove/Restore (ACL-1319).

    Собирается тем же путём, что и Home: отчёт за период на экране и
    привязанные аккаунты. Фрагмент /account-map берёт отчёт без периода, и
    его список мог бы отличаться от того, что человек только что видел, —
    после «Remove» на месте списка появился бы другой.
    """
    import html as _html
    from copy import deepcopy

    try:
        report, df, _warnings = get_cached_report()
        date_from, date_to = resolve_period(df, date_from.strip(), date_to.strip(), span.strip())
        report = deepcopy(report_for_period(report, df, date_from, date_to))
        _add_linked_accounts_to_builder(report)
        _enrich_country_overview(report)
        view = _build_account_map_view(report, df, date_from, date_to, span.strip())
    except Exception as exc:
        if _is_busy(exc):
            raise
        return HTMLResponse(
            f'<div class="amap-empty">Could not rebuild Available accounts: {_html.escape(str(exc))}</div>',
            status_code=503,
        )
    if _web_child.is_web_child():
        # A report refresh can overlap a reassignment. Filter the rendered rows again.
        current = _opauth.visible_grants()
        if _opauth.unavailable(current):
            return HTMLResponse(f'<div class="amap-empty">{ACCOUNTS_UNAVAILABLE}</div>', status_code=503)
        for section in ("available", "available_inactive"):
            view[section] = [row for row in view[section]
                             if (grant := current.get(_opauth.account_key(row["account"])))
                             and grant.account == row["account"]]
    return templates.TemplateResponse(
        request,
        "_account_map_available.html", {"request": request, "amap": view}
    )


def _goal_countries_now(who: str) -> list[str]:
    """Те же страны, что видит панель, — для чтения и правки целей по запросу.

    Только когда у человека ещё нет своих целей: иначе стартовый список не
    нужен и отчёт не трогаем. Отчёт полный (не за период) и про того, чьи
    цели правят. Синхронная — вызывать через run_in_threadpool: промах кэша
    пересобирает книгу.
    """
    from src.web import goals as goals_store

    if goals_store.has_stored(who):
        return []
    try:
        report, _df, _w = get_cached_report(my_cm=who) if who else get_cached_report()
    except Exception:
        report = None
    return _my_goal_countries(report, who)


@app.get("/goals")
async def goals_read(cm: str = "", request: Request = None) -> JSONResponse:
    if _web_child.is_web_child():
        from src.web import shared_goals
        tag = request.headers.get("if-none-match", "") if request else ""
        return await _in_report_pool(shared_goals.endpoint, cm, etag=tag)
    from src.web import goals as goals_store

    from starlette.concurrency import run_in_threadpool

    who = (cm or "").strip() or (os.environ.get("MY_CM_NAME") or "").strip()
    me = (os.environ.get("MY_CM_NAME") or "").strip()
    if who.casefold() != me.casefold() and not goals_store.is_team_lead():
        return JSONResponse(
            {"ok": False, "error": f"These are {who}'s goals. Only a team lead sees somebody else's."},
            status_code=403,
        )
    seed = await run_in_threadpool(_goal_countries_now, who)
    return JSONResponse({
        "ok": True,
        "cm": who,
        "goals": goals_store.for_cm(who, seed),
        "team_lead": goals_store.is_team_lead(),
    })


@app.get("/goals/overview")
async def goals_overview() -> JSONResponse:
    """Every manager's saved goals, read-only. Team lead only (ACL_TEAM_LEAD).

    Same agreement as editing: the flag keeps the UI honest, it is not a lock.
    """
    if _web_child.is_web_child():
        from src.web import shared_goals
        return await _in_report_pool(shared_goals.endpoint, overview=True)

    from src.web import goals as goals_store

    if not goals_store.is_team_lead():
        return JSONResponse(
            {"ok": False, "error": "Only a team lead sees everyone's goals."}, status_code=403)
    return JSONResponse({"ok": True, "managers": goals_store.overview()})


@app.post("/goals")
async def goals_write(request: Request) -> JSONResponse:
    """Add, change or drop one country's target.

    Body: {cm?, action: "save"|"delete", goal?: {...}, country?: str}

    Editing somebody else's goals needs the team-lead flag. That flag is an
    agreement, not a lock — the dashboard has no sign-in, so anyone who can
    reach the file can change any of it. It exists so the UI does not invite
    a mistake, not because it prevents one.
    """
    from src.web import goals as goals_store

    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid JSON body"}, status_code=400)

    if _web_child.is_web_child():
        from src.web import shared_goals
        return await _in_report_pool(shared_goals.endpoint, body=data if isinstance(data, dict) else {})

    me = (os.environ.get("MY_CM_NAME") or "").strip()
    who = (data.get("cm") or "").strip() or me
    if who.casefold() != me.casefold() and not goals_store.is_team_lead():
        return JSONResponse(
            {"ok": False, "error": f"These are {who}'s goals. Only a team lead edits somebody else's."},
            status_code=403,
        )

    action = (data.get("action") or "save").strip().lower()
    from starlette.concurrency import run_in_threadpool

    seed = await run_in_threadpool(_goal_countries_now, who)
    try:
        if action == "delete":
            country = (data.get("country") or "").strip()
            if not country:
                return JSONResponse({"ok": False, "error": "Which country?"}, status_code=400)
            return JSONResponse({"ok": True, "goals": goals_store.delete(who, country, seed)})
        goal = data.get("goal") or {}
        return JSONResponse({"ok": True, "goals": goals_store.upsert(who, goal, seed)})
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except Exception as exc:  # pragma: no cover - defensive
        return JSONResponse({"ok": False, "error": f"Could not save: {exc}"}, status_code=500)


@app.get("/mlx-profile-details")
async def mlx_profile_details(profile_id: str = "", name: str = "") -> JSONResponse:
    """What this machine already knows about a Multilogin profile.

    The ad account id is read from the profile's own browser history: every Ads
    Manager URL carries `act=<id>`, so the answer is on disk. Nothing is driven
    and nothing is fetched — polling a live account through its browser is what
    preceded a checkpoint on 2026-08-25.

    That also sets the limit: history exists only for a profile this machine has
    opened. A profile found by searching Multilogin's cloud but never opened
    here has no history, so the id comes back empty and somebody types it.
    """
    from src.fb_ads_rpa import mlx_profiles

    pid = (profile_id or "").strip()
    if not pid:
        return JSONResponse({"ok": False, "error": "profile_id is required"}, status_code=400)
    try:
        await asyncio.to_thread(_opauth.profile_view, pid)
    except _opauth.Denied as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=exc.status)
    try:
        act = mlx_profiles.ad_account_id_for(pid)
    except Exception:
        act = ""
    try:
        folder = mlx_profiles.folder_id_for(pid)
    except Exception:
        folder = ""
    return JSONResponse({
        "ok": True,
        "ad_account_id": act,
        "folder_id": folder,
        "opened_here": bool(act or folder),
        "suggested_name": _account_name_from_profile(name),
    })


def _account_name_from_profile(profile_name: str) -> str:
    """Guess the ad account's name from the Multilogin profile's.

    The two are named by the same convention with different prefixes —
    `KLD_BFL_X01` is the profile for `FacebookMKTOBFLX01`. What ties them is the
    tail: a letter followed by digits. Matching on that is how the dashboard
    already pairs the two elsewhere, so a suggestion is worth offering — but only
    as a prefilled field somebody can correct, never as a silent decision.
    """
    import re as _re

    tail = _re.search(r"([A-Za-z]\d{2,4})\s*$", (profile_name or "").strip())
    if not tail:
        return ""
    map_path = get_ad_account_map_path()
    known = list(load_ad_account_map(map_path)) if os.path.isfile(map_path) else []
    wanted = tail.group(1).casefold()
    for label in known:
        if label.casefold().endswith(wanted):
            return label
    return ""


@app.post("/account-links")
async def account_links_edit(request: Request) -> JSONResponse:
    """Place an account in a country or an asset, or take it out again.

    Body: {action: "link"|"unlink"|"close", kind: "country"|"asset",
           value: str, account?: str, confirm?: bool}

    Nothing here deletes an account. "unlink" takes it out of one country;
    "close" retires the country and every account on it falls into Available
    accounts, keeping its profile, proxy and history. An account that is
    spending today is not moved without an explicit confirmation — the map is
    also how somebody notices that a country still has money running through it.
    """
    from src.web import account_links
    from src.web.buyer import get_selected_cm

    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid JSON body"}, status_code=400)

    action = (data.get("action") or "").strip().lower()
    kind = (data.get("kind") or "country").strip().lower()
    value = (data.get("value") or "").strip()
    account = (data.get("account") or "").strip()
    confirm = bool(data.get("confirm"))
    outside: set[str] = set()
    if account and action == "unlink":
        outside = await _opauth.require_removable(account)     # ACL-3592
    elif account:
        await _opauth.require_visible(account)

    if kind not in account_links.KINDS:
        return JSONResponse({"ok": False, "error": f"Unknown kind {kind!r}"}, status_code=400)
    if not value:
        return JSONResponse({"ok": False, "error": "A country or asset name is required"}, status_code=400)

    try:
        if action == "add":
            # Страна без аккаунтов: сначала заводим место, потом подключаем в
            # него аккаунт из Multilogin. Обратный порядок требовал выбрать
            # аккаунт из уже известных — то есть до подключения нового.
            changed = account_links.add_value(kind, value, buyer=get_selected_cm())
            if changed:
                return JSONResponse({"ok": True, "changed": True})
            # ACL-2853: «ничего не изменилось» не должно кончаться молчаливой
            # перезагрузкой того же экрана — страница покажет причину у кнопки.
            return JSONResponse({
                "ok": True, "changed": False,
                "reason": f"{value} is already on your account map. Nothing was added.",
            })

        if action == "link":
            if not account:
                return JSONResponse({"ok": False, "error": "Pick an account first"}, status_code=400)
            shown = []
            if kind != "country":
                added = account_links.link(account, kind, value, buyer=get_selected_cm())
            else:
                # ACL-3526: whoever calls, the account joins the block of this country that is already on Home.
                allowed = await asyncio.to_thread(_opauth.visible_grants)
                if _opauth.unavailable(allowed):
                    return JSONResponse({"ok": False, "error": ACCOUNTS_UNAVAILABLE}, status_code=503)
                _restore_removed(account, allowed)
                added, value = account_links.place(
                    account, value, buyer=get_selected_cm(),
                    mine=None if allowed is None else lambda name: _opauth.account_key(name) in allowed)
                # ACL-3178: linking an account to a country again («+ Account», the
                # account map) brings it back into that country's Builder too.
                from src.web import builder_hidden

                try:
                    shown = await _in_report_pool(builder_hidden.unhide, get_selected_cm(), value, [account])
                except (OSError, TimeoutError) as exc:
                    # The link itself is saved: say so, and name the Builder step that failed.
                    logging.getLogger(__name__).warning("ACL-3178: unhide after link failed", exc_info=True)
                    return JSONResponse({"ok": True, "changed": bool(added),
                                         "warning": f"Linked, but the Builder could not bring it back: {exc}. "
                                                    "Put it into the country again."})
            return JSONResponse({"ok": True, "changed": bool(added or shown)})

        if action in ("unlink", "close"):
            # ACL-3526: exactly the accounts Home shows this person, also those that are not ready to work yet.
            allowed = await asyncio.to_thread(_opauth.visible_grants) if action == "close" else None
            if _opauth.unavailable(allowed):
                return JSONResponse({"ok": False, "error": ACCOUNTS_UNAVAILABLE}, status_code=503)
            if action == "unlink":
                closing = []
            elif allowed is None:
                closing = account_links.accounts_visible_for(kind, value, get_selected_cm())
            else:
                closing = [a for a in account_links.accounts_for(kind, value) if _opauth.account_key(a) in allowed]
            spending = await _in_report_pool(
                _accounts_spending_today,
                # ACL-3592: nothing is read about an account outside the person's scope.
                ([] if outside else [account]) if action == "unlink" else closing,
            )
            if spending and not confirm:
                names = ", ".join(spending[:4]) + ("…" if len(spending) > 4 else "")
                return JSONResponse({
                    "ok": False,
                    "needs_confirm": True,
                    "error": f"{names} spent money today. Taking {'it' if len(spending) == 1 else 'them'} "
                             f"out does not stop anything — the campaigns keep running, "
                             f"they just stop being listed here.",
                }, status_code=409)

            if action == "unlink":
                if not account:
                    return JSONResponse({"ok": False, "error": "Pick an account first"}, status_code=400)
                from src.web import user_settings

                with user_settings.removing(await _hub_names([account]), kind, value):
                    if kind == "country":
                        _builder_access.left_home([account], value)
                    changed = account_links.unlink(account, kind, value)
                if kind == "country":
                    _out_of_builder(value, [account])
                return JSONResponse({"ok": True, "changed": changed})

            # «Изменилось» — про страну, а не про освобождённые аккаунты:
            # у пустой страны их нет, и ответ «ничего не поменялось» после
            # её удаления был бы неправдой.
            from src.web import user_settings

            with user_settings.removing(await _hub_names(closing), kind, value):
                if kind == "country":
                    _builder_access.left_home(closing, value)
                freed, removed = account_links.close_country(kind, value, buyer=get_selected_cm(),
                                                             only=None if allowed is None else set(closing))
            if kind == "country":
                _out_of_builder(value, closing)
            out = {"ok": True, "changed": bool(removed), "freed": freed}
            if not removed:
                out["reason"] = f"{value} is no longer on your Home, so there was nothing to remove. Reload the page."
            return JSONResponse(out)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except Exception as exc:  # pragma: no cover - defensive
        return JSONResponse({"ok": False, "error": f"Could not save: {exc}"}, status_code=500)

    return JSONResponse({"ok": False, "error": f"Unknown action {action!r}"}, status_code=400)


def _out_of_builder(country: str, accounts: list[str]) -> None:
    """ACL-3601: taken out of a country on Home is out of that country in the Builder too."""
    from src.web import builder_hidden
    from src.web.buyer import get_selected_cm

    try:
        builder_hidden.hide(get_selected_cm(), country, accounts)
    except (OSError, TimeoutError):   # the link is already gone; only the statistics entry would still show
        logging.getLogger(__name__).warning("ACL-3601: Builder country list not updated", exc_info=True)


def _accounts_spending_today(accounts: list[str]) -> list[str]:
    """Which of these accounts has spend in today's workbook."""
    try:
        report, _df, _warnings = get_cached_report()
    except Exception:
        return []
    wanted = {a.strip().casefold() for a in accounts if a and a.strip()}
    spending: set[str] = set()
    for country in report.get("countries", []):
        for row in country.get("account_rows") or []:
            label = (row.get("account_label") or "").strip()
            if label.casefold() not in wanted:
                continue
            excel = row.get("account_excel") or {}
            if (excel.get("spend") or 0) > 0:
                spending.add(label)
    return sorted(spending)


@app.post("/account-map-remove")
async def account_map_remove(request: Request) -> JSONResponse:
    """ACL-3601: remove accounts from the person's list. Body JSON: {account_name} or {account_names}.

    The account leaves every country and asset of this person, its row leaves the map, and the person's
    assignment in the Hub is removed. The shared sheet, history and campaigns are not touched; Add brings it back.
    `waiting` names the accounts the Hub has not accepted yet: ACL sends them again, they are never dropped.
    Taking an account out of ONE country is a different action: `/account-links` with `unlink`.
    """
    import csv as _csv

    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid JSON body"}, status_code=400)

    # One name or many. Removing several in a single request rewrites the file
    # once instead of N times: fewer chances of leaving the map half-edited.
    names = data.get("account_names")
    if isinstance(names, list):
        wanted = [str(n).strip() for n in names if str(n).strip()]
    else:
        one = (data.get("account_name") or "").strip()
        wanted = [one] if one else []
    from src.web import user_accounts

    # ACL-3601: a removal belongs to a person. With nobody known nothing is changed at all.
    if wanted and not user_accounts.me():
        return JSONResponse({"ok": False, "error": str(user_accounts.SignInNeeded())}, status_code=409)
    # ACL-3592: an account outside the scope leaves only the person's countries and list: its map row and stop stay.
    outside = await _opauth.require_removable(*wanted) if wanted else set()

    if not wanted:
        return JSONResponse(
            {"ok": False, "error": "account_name or account_names is required"},
            status_code=400,
        )

    map_path = Path(get_ad_account_map_path())
    removed: list[str] = []
    kept: list = []
    map_names: list[str] = []       # ACL-3720: twins are seen in the map as it was before the rows go
    unlinked: list[dict] = []

    def account_key(name: str) -> str:
        # The same account identity as the local placements.
        return name.lower()

    # ACL-2653: the machine stop and the profile hold of a removed account are keyed by its map row, so the keys
    # are taken before the row goes.
    try:
        from src.analysis_agent import account_refresh as _refresh

        _removal = _refresh.removal_keys([name for name in dict.fromkeys(wanted) if name not in outside])
    except Exception:  # noqa: BLE001 - a key problem never blocks the removal
        _removal = {}

    from src.web import user_settings

    # ACL-3592: what the Hub keeps for these accounts is worked out before their map rows go.
    leaving = list(dict.fromkeys(wanted))
    hub_names = await _hub_names(leaving)
    gone = list(leaving)
    others: set[str] = set()
    if hub_names is not None:      # Web: the own assignment may be spelled differently from the line on screen
        grants = await asyncio.to_thread(_opauth.visible_grants) or {}
        others = {n for n in leaving if _opauth.account_key(n) not in getattr(grants, "own", set(grants))}
        gone += [g.account for k, g in grants.items() if k in getattr(grants, "own", set()) and hub_names(g.account)]

    try:
        with user_settings.removing(hub_names):
            if map_path.is_file():
                with open(map_path, encoding="utf-8-sig", newline="") as f:
                    reader = _csv.DictReader(f)
                    fieldnames = reader.fieldnames or []
                    rows = list(reader)

                map_names = [(r.get("account_name") or "").strip() for r in rows]
                target = {account_key(name) for name in wanted if name not in outside}
                kept = [r for r in rows if account_key((r.get("account_name") or "").strip()) not in target]
                removed = [
                    (r.get("account_name") or "").strip() for r in rows
                    if account_key((r.get("account_name") or "").strip()) in target
                ]
                if removed:
                    write_csv_atomic(map_path, fieldnames, kept)

            # Removal must not depend on a map row: country rows come from the placements, and an account can be
            # placed with no row (workbook-only, already removed, another letter case). Doing this independently
            # also lets a retry finish a removal whose placement write failed after the row was gone.
            from src.web import account_links

            _builder_access.left_home(leaving)
            for name in leaving:
                for kind in account_links.KINDS:
                    for place in account_links.values_for(name, kind):
                        if account_links.unlink(name, kind, place):
                            unlinked.append({"account": name, "kind": kind, "value": place})

            # In Web an account of somebody else has no removal of its own on the Hub: it stays out of the Builder
            # of the countries it was just taken out of.
            if others:
                for item in unlinked:
                    if item["kind"] == "country" and item["account"] in others:
                        _out_of_builder(item["value"], [item["account"]])

        from starlette.concurrency import run_in_threadpool

        waiting = await run_in_threadpool(user_accounts.remove_accounts, gone, rows=map_names)
    except Exception as exc:  # noqa: BLE001
        if _is_busy(exc):
            raise
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)

    if _removal:
        try:
            from starlette.concurrency import run_in_threadpool

            await run_in_threadpool(_refresh.forget_accounts, _removal,
                                    [(r.get("account_name") or "").strip() for r in kept])
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).warning("Removed account stop was not dropped", exc_info=True)

    # `missing` is reported rather than treated as failure: the rest were
    # removed, and pretending otherwise would invite a confused retry.
    removed_keys = {account_key(name) for name in removed}
    missing = sorted(name for name in set(wanted) if account_key(name) not in removed_keys)
    return JSONResponse(
        {"ok": True, "removed": removed, "missing": missing, "left": len(kept),
         "unlinked": unlinked, "waiting": waiting}
    )


@app.post("/account-link-patch")
async def account_link_patch(request: Request) -> JSONResponse:
    """Save a local link, with an Excel fallback for workbook-only accounts.

    Body JSON: {account_name: str, link: str, country?: str}

    ACL-3225: with ``country`` the machine map keeps the link for that country only; a workbook-only
    account has one Link column, so its link stays shared by all countries (``per_country: false``).
    """
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid JSON body"}, status_code=400)

    account_name = (data.get("account_name") or "").strip()
    # ACL-3124: a Keitaro link is stored with the Facebook query; the page puts the stored link back in the field.
    from src.keitaro import fb_query as _fq
    link = _fq.with_fb_query((data.get("link") or "").strip())
    if not account_name:
        return JSONResponse({"ok": False, "error": "account_name is required"}, status_code=400)
    await _opauth.require_account(account_name)
    country = data.get("country") if isinstance(data.get("country"), str) else None
    key = _limited_qa.country_key(country) if country else ""
    shared_note = ("This account is only in Upload FB.xlsx: its link is shared by all countries. "
                   "Connect the account in Accounts to keep a link per country.")

    # Local settings win on reads, so Save must write that same source first.
    try:
        saved = _save_link_to_machine_map(account_name, link, country=country)
    except CountryLinksUnreadable as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"Could not save the link on this machine: {exc}"}, status_code=409)
    if saved:
        answer = {"ok": True, "account": account_name, "link": link,
                  "link_status": classify_link(link), "stored_in": "machine"}
        if key:
            answer.update({"country_key": key, "per_country": True})
        return JSONResponse(answer)

    try:
        matched = _write_link_to_excel(account_name, link)
    except PermissionError:
        # openpyxl's wb.save() raises this when Upload FB.xlsx is open in Excel
        # (or another program) elsewhere -- previously unhandled, which made
        # FastAPI's default 500 response come back as plain text instead of
        # JSON, so the dashboard's fetch().then(r => r.json()) threw and the
        # UI showed a misleading "Network error" instead of the real cause.
        return JSONResponse(
            {"ok": False, "error": "Upload FB.xlsx is open elsewhere (e.g. Excel) — close it and retry"},
            status_code=409,
        )
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"Failed to save link: {exc}"}, status_code=500)
    if matched is None:
        excel_path = get_upload_fb_excel_path()
        if not os.path.isfile(excel_path):
            return JSONResponse({"ok": False, "error": "Upload FB.xlsx not found"}, status_code=404)
        # The workbook has no row for this account. That used to be the end of
        # it — a refusal, long after the account looked fully configured, for a
        # file the operator had not been told to edit. Save into the machine's
        # own account map instead: the workbook stays the shared source of
        # truth wherever it HAS a row, and an account connected on the
        # dashboard stops depending on someone editing a spreadsheet by hand.
        try:
            saved = _save_link_to_machine_map(account_name, link, country=country)
        except CountryLinksUnreadable as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
        except Exception as exc:
            return JSONResponse(
                {"ok": False, "error": f"Could not save the link on this machine: {exc}"},
                status_code=500,
            )
        if saved:
            return JSONResponse({
                "ok": True,
                "account": account_name,
                "link": link,
                "link_status": classify_link(link),
                "stored_in": "machine",
                "note": "The account is not in Upload FB.xlsx — the link was saved in the map of this machine.",
            })
        return JSONResponse(
            {
                "ok": False,
                "error": (
                    f"Account \"{account_name}\" is in neither the Accounts sheet of "
                    f"{excel_path} nor the account map of this machine. "
                    "Connect the account in the Accounts section and try again."
                ),
            },
            status_code=404,
        )

    status = classify_link(link)
    answer = {"ok": True, "account": matched, "link": link, "link_status": status}
    if key:
        answer.update({"country_key": key, "per_country": False, "note": shared_note})
    return JSONResponse(answer)


@app.post("/rpa-takeover")
async def rpa_takeover(request: Request) -> JSONResponse:
    """Pause or resume the RPA. Body: {action: 'pause'|'resume'}"""
    from src.fb_ads_rpa.pacing import request_takeover, release_takeover, is_takeover_active
    try:
        data = await request.json()
    except Exception:
        data = {}
    action = (data.get("action") or "pause").lower()
    if action == "pause":
        request_takeover()
        return JSONResponse({"ok": True, "status": "paused"})
    else:
        from src.web.publish_jobs import has_legacy_campaign_job
        if has_legacy_campaign_job():
            return JSONResponse({"ok": False, "error": "RPA campaign creation is retired. Reconcile the previous job."}, status_code=409)
        release_takeover()
        return JSONResponse({"ok": True, "status": "resumed"})


# ── ACL-1434: здоровье робота ───────────────────────────────────────────────
# Только чтение локальной телеметрии и лога дешборда; к аккаунтам не ходит.
from datetime import datetime as _rh_datetime, timezone as _rh_timezone  # noqa: E402

_ROBOT_HEALTH_STARTED = _rh_datetime.now(_rh_timezone.utc).isoformat()


def _robot_health_output_dir() -> Path:
    from config.paths import get_runtime_workspace
    return get_runtime_workspace() / "output"


def _robot_health_current_build() -> tuple[str, str] | None:
    """Сборка этого процесса — для прогонов, которых лог ещё не назвал."""
    try:
        from src.fb_ads_rpa import telemetry_sync
        return telemetry_sync.flow_version(), _ROBOT_HEALTH_STARTED
    except Exception:
        return None


def _robot_health_logs_dir() -> Path:
    """Логи лаунчера установленной сборки (stdout/stderr сервера)."""
    from src.web import robot_health
    return robot_health.launcher_logs_dir()


# Обработчики синхронные намеренно: чтение всей телеметрии и логов плюс сводка
# идут в пуле потоков FastAPI и не держат event loop (опрос хода прогонов).
@app.get("/robot-health", response_class=HTMLResponse)
def robot_health_page(n: int = 10) -> HTMLResponse:
    from src.web import robot_health
    ctx = robot_health.page_context(_robot_health_output_dir(), n,
                                    _robot_health_current_build(),
                                    _robot_health_logs_dir())
    return HTMLResponse(templates.get_template("robot_health.html").render(**ctx))


@app.get("/robot-health/summary")
def robot_health_summary(n: int = 10) -> JSONResponse:
    """ACL-1827: данные для всплывающей панели «Robot health» в шапке (только чтение)."""
    from src.web import robot_health
    ctx = robot_health.popover_context(_robot_health_output_dir(), n,
                                       _robot_health_current_build(),
                                       _robot_health_logs_dir())
    return JSONResponse(ctx)


@app.get("/robot-health/run/{run_id}", response_class=HTMLResponse)
def robot_health_run(run_id: str, n: int = 10) -> HTMLResponse:
    from src.web import robot_health
    ctx = robot_health.run_context(_robot_health_output_dir(), run_id, n,
                                   _robot_health_current_build(),
                                   _robot_health_logs_dir())
    status = 404 if ctx["error"] else 200
    return HTMLResponse(templates.get_template("robot_health.html").render(**ctx),
                        status_code=status)


@app.get("/robot-health/capture/{run_id}/{name}")
def robot_health_capture(run_id: str, name: str) -> Response:
    from src.web import robot_health
    path = robot_health.capture_file(_robot_health_output_dir(), run_id, name)
    if path is None:
        return Response(status_code=404)
    return FileResponse(str(path))


def _teach_with_accounts(teach: dict) -> dict:
    """Name the account each waiting job belongs to (ACL-1142)."""
    from src.web import publish_jobs

    jobs = []
    for item in teach.get("jobs") or []:
        if not publish_jobs.is_mine(item["job_id"]):     # ACL-3603
            continue
        job = publish_jobs.get_job(item["job_id"]) or {}
        jobs.append({**item, "account_label": job.get("account_label") or ""})
    return {**teach, "jobs": jobs}


@app.get("/rpa-takeover")
async def rpa_takeover_status() -> JSONResponse:
    from src.fb_ads_rpa.pacing import is_takeover_active, get_teach_state
    teach = _teach_with_accounts(get_teach_state())
    return JSONResponse({"active": is_takeover_active(), "teach": teach})


@app.post("/rpa-teach/resume")
async def rpa_teach_resume(job_id: str = "") -> JSONResponse:
    """The user has clicked the wanted element by hand — resume ONE job.

    ACL-1142: the wait is per job. `job_id` names the job to release; without
    it the call works only while exactly one job waits, so that "continue" can
    never release the wrong account.
    """
    from src.fb_ads_rpa.pacing import end_teach_wait, get_teach_state
    state = get_teach_state()
    waiting = [j["job_id"] for j in state.get("jobs") or []]
    if not job_id:
        if len(waiting) > 1:
            return JSONResponse(
                {"ok": False, "error": "Several accounts are waiting - say which one (job_id)"},
                status_code=409,
            )
        job_id = waiting[0] if waiting else ""
    if not job_id or job_id not in waiting:
        return JSONResponse({"ok": False, "error": "Not in teach-mode wait"}, status_code=400)
    from src.web.publish_jobs import has_legacy_campaign_job
    if has_legacy_campaign_job(job_id):
        return JSONResponse({"ok": False, "error": "RPA campaign creation is retired. Reconcile the previous job."}, status_code=409)
    end_teach_wait(job_id=job_id)
    return JSONResponse({"ok": True, "message": "RPA resumed — capturing locator"})


@app.get("/rpa-teach/status")
async def rpa_teach_status(job_id: str = "") -> JSONResponse:
    from src.fb_ads_rpa.pacing import get_teach_state
    if job_id:
        return JSONResponse(_teach_with_accounts({**get_teach_state(job_id), "job_id": job_id}))
    return JSONResponse(_teach_with_accounts(get_teach_state()))


@app.get("/rpa-teach/pending-strategies")
async def rpa_teach_pending_strategies() -> JSONResponse:
    from src.fb_ads_rpa.variations.ranks import StrategyRanks

    ranks = StrategyRanks.load()
    return JSONResponse(ranks.list_pending())


@app.post("/rpa-teach/approve-strategy")
async def rpa_teach_approve_strategy(request: Request) -> JSONResponse:
    body = await request.json()
    step_id = str(body.get("step_id") or "")
    strategy_id = str(body.get("strategy_id") or "")
    from src.fb_ads_rpa.variations.ranks import StrategyRanks

    ranks = StrategyRanks.load()
    ok = ranks.approve_pending(step_id, strategy_id)
    if ok:
        ranks.save()
    return JSONResponse({"ok": ok})


@app.post("/rpa-record/start")
async def rpa_record_start(request: Request) -> JSONResponse:
    """Start click recorder on an already-open Multilogin CDP browser.

    Body JSON: {recipe_name?: str, cdp_url?: str, account_label?: str}
    """
    from src.fb_ads_rpa.click_recorder import start_recording
    try:
        data = await request.json()
    except Exception:
        data = {}
    recipe_name = (data.get("recipe_name") or "campaign").strip()
    cdp_url = (data.get("cdp_url") or "").strip() or None
    account_label = (data.get("account_label") or "").strip() or None
    result = await asyncio.to_thread(
        start_recording, recipe_name=recipe_name, cdp_url=cdp_url, account_label=account_label
    )
    status = 200 if result.get("ok") else 400
    return JSONResponse(result, status_code=status)


@app.post("/rpa-record/stop")
async def rpa_record_stop() -> JSONResponse:
    from src.fb_ads_rpa.click_recorder import stop_recording
    result = await asyncio.to_thread(stop_recording)
    status = 200 if result.get("ok") else 400
    return JSONResponse(result, status_code=status)


@app.get("/rpa-record/status")
async def rpa_record_status() -> JSONResponse:
    from src.fb_ads_rpa.click_recorder import get_status
    return JSONResponse(get_status())


@app.get("/rpa-record/recipes")
async def rpa_record_recipes() -> JSONResponse:
    from src.fb_ads_rpa.click_recorder import list_recipes
    return JSONResponse({"ok": True, "recipes": list_recipes()})


@app.post("/rpa-codegen/start")
async def rpa_codegen_start(request: Request) -> JSONResponse:
    """Open the Playwright Inspector (codegen) on an already-open Multilogin
    CDP browser — same window, no fresh login. See
    docs/agent10-codegen-via-multilogin.md.

    Body JSON: {cdp_url?: str, account_label?: str}
    """
    from src.fb_ads_rpa.codegen_recorder import start_codegen
    try:
        data = await request.json()
    except Exception:
        data = {}
    cdp_url = (data.get("cdp_url") or "").strip() or None
    account_label = (data.get("account_label") or "").strip() or None
    result = await asyncio.to_thread(start_codegen, cdp_url=cdp_url, account_label=account_label)
    status = 200 if result.get("ok") else 400
    return JSONResponse(result, status_code=status)


@app.post("/rpa-codegen/stop")
async def rpa_codegen_stop() -> JSONResponse:
    from src.fb_ads_rpa.codegen_recorder import stop_codegen
    result = await asyncio.to_thread(stop_codegen)
    status = 200 if result.get("ok") else 400
    return JSONResponse(result, status_code=status)


@app.get("/rpa-codegen/status")
async def rpa_codegen_status() -> JSONResponse:
    from src.fb_ads_rpa.codegen_recorder import get_status
    return JSONResponse(get_status())


@app.post("/rpa-website-lab/prepare")
async def rpa_website_lab_prepare(request: Request) -> JSONResponse:
    """Connect CDP + open Conversion location → Single so Website is visible."""
    from src.fb_ads_rpa.website_click_lab import prepare, connect
    try:
        data = await request.json()
    except Exception:
        data = {}
    cdp_url = (data.get("cdp_url") or "").strip() or None
    if cdp_url:
        conn = await asyncio.to_thread(connect, cdp_url=cdp_url)
        if not conn.get("ok") and not conn.get("connected"):
            return JSONResponse(conn, status_code=400)
    result = await asyncio.to_thread(prepare)
    return JSONResponse(result, status_code=200 if result.get("ok") else 400)


@app.post("/rpa-website-lab/step")
async def rpa_website_lab_step(request: Request) -> JSONResponse:
    """Run one strategy step: A|B|C|D|E|F."""
    from src.fb_ads_rpa.website_click_lab import run_step
    try:
        data = await request.json()
    except Exception:
        data = {}
    step = (data.get("step") or "").strip().upper()
    result = await asyncio.to_thread(run_step, step)
    return JSONResponse(result, status_code=200 if result.get("ok") else 400)


@app.post("/rpa-website-lab/run-all")
async def rpa_website_lab_run_all(request: Request) -> JSONResponse:
    """Live flow: prepare then A→B→F→C→D→E until Website is selected."""
    from src.fb_ads_rpa.website_click_lab import run_all
    try:
        data = await request.json()
    except Exception:
        data = {}
    cdp_url = (data.get("cdp_url") or "").strip() or None
    stop = data.get("stop_on_success", True)
    result = await asyncio.to_thread(run_all, stop_on_success=bool(stop), cdp_url=cdp_url)
    return JSONResponse(result, status_code=200 if result.get("ok") else 400)


@app.get("/rpa-website-lab/status")
async def rpa_website_lab_status() -> JSONResponse:
    from src.fb_ads_rpa.website_click_lab import get_status
    return JSONResponse(get_status())


@app.post("/rpa-website-lab/disconnect")
async def rpa_website_lab_disconnect() -> JSONResponse:
    from src.fb_ads_rpa.website_click_lab import disconnect
    result = await asyncio.to_thread(disconnect)
    return JSONResponse(result)


INSTANT_FORM_RPA_ERROR = ("Instant Forms are available only with the Graph API backend "
                          "(ACL_FB_BACKEND=api). Switch the ad set back to Website or use the API backend.")


def _instant_form_refusal(slots: list[dict]) -> JSONResponse | None:
    """ACL-1775: слот с Instant Form при RPA-бэкенде - отказ вслух, а не молча сайтом."""
    from src.web import publish_api

    if publish_api.api_enabled():
        return None
    if any(s.get("destination", "website") != "website" for s in slots):
        return JSONResponse({"error": INSTANT_FORM_RPA_ERROR}, status_code=409)
    return None


MULTI_ADSET_RPA_ERROR = ("Several ad sets need the API backend (ACL_FB_BACKEND=api). "
                         "The RPA backend builds one ad set per campaign; remove the extra ad sets "
                         "or use the API backend.")


def _several_adsets(slots: list[dict]) -> list[str]:
    """Имена кампаний, у которых больше одного набора (ACL-1768)."""
    seen: dict[str, set] = {}
    for slot in slots:
        k = slot.get("adset_index") or 0
        seen.setdefault(str(slot.get("name") or ""), set()).add(k if isinstance(k, int) else str(k))
    return [n for n, idx in seen.items() if len(idx) > 1]


def _multi_adset_refusal(slots: list[dict]) -> JSONResponse | None:
    """ACL-1768: больше одного набора при RPA-бэкенде - отказ вслух, лишний набор не отбрасывается молча."""
    from src.web import publish_api

    if publish_api.api_enabled():
        return None
    names = _several_adsets(slots)
    if names:
        return JSONResponse({"error": MULTI_ADSET_RPA_ERROR, "campaigns": names}, status_code=409)
    return None


#: Поля билдера, которые умеет только API-бэкенд (ACL-1767).
API_ONLY_SLOT_KEYS = {"bid_strategy": "Target CPA", "target_cpa": "Target CPA", "placements": "Placements", "adset_name": "Ad set name", "pixel_id": "Pixel of the ad set",
                      "gender": "Gender", "languages": "Several languages", "device": "Devices",
                      "os_min": "Minimum OS version", "start_time": "Start time", "cta": "CTA other than Learn more",
                      "budget_type": "Lifetime budget", "end_time": "End time", "schedule": "Ad schedule",
                      "copy_more": "Primary text 3-5 (with their headlines and descriptions)",
                      "creative_file_vertical": "Stories / Reels file", "typed_texts": "Typed texts"}


def _api_only_fields_refusal(slots: list[dict]) -> JSONResponse | None:
    """ACL-1767: заполненное поле только для API при бэкенде RPA - отказ вслух, не молча."""
    from src.web import publish_api

    if publish_api.api_enabled():
        return None
    names: list[str] = []
    for slot in slots:
        for key, title in API_ONLY_SLOT_KEYS.items():
            # ACL-1772: {} / [] / false — явный выбор, а не отсутствие поля; RPA не вправе его потерять.
            present = key in slot if key == "placements" else bool(slot.get(key))
            if present and title not in names:
                names.append(title)
        if str(slot.get("os") or "").strip().lower() == "android" and "Android only" not in names:
            names.append("Android only")
    if names:
        return JSONResponse({"error": "These fields work only with the Graph API backend "
                             "(ACL_FB_BACKEND=api): " + ", ".join(names) + ". Clear them or use the API backend."},
                            status_code=409)
    return None


# ── Ответы только из кэша — не за чтениями профиля (ACL-2896) ─────────────
#
# Билдер при отрисовке спрашивает Pages / Pixel / вердикты Check plan только из
# кэша на машине (cached=1, /publish-plan/cached). Через `asyncio.to_thread` они
# стояли в общем пуле цикла (min(32, cpu+4) потоков) за check_plan,
# prepare_connection, чтением Страниц и open-profile, которые висят там в
# ожидании профиля; при Check all на нескольких аккаунтах пул полон, и чтение
# файла в 1 мс ждало минутами — поле стояло на «Loading…».
# Свой маленький пул, а не ответ прямо в цикле: кэш Pages/Pixel — чтение JSON
# с диска под threading-замком (его держит и запись кэша), а cached_plan строит
# черновики (enrich читает файлы); всё это не должно держать цикл событий.
# В этот пул не попадает ничего, что открывает профиль.
_CACHED_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="acl-cached")


async def _in_cached_pool(fn, /, *args, **kwargs):
    loop = asyncio.get_running_loop()
    ctx = contextvars.copy_context()
    return await loop.run_in_executor(_CACHED_POOL, functools.partial(ctx.run, fn, *args, **kwargs))


@app.post("/api/account-pages")
async def api_account_pages(request: Request) -> JSONResponse:
    """Read available Pages under the existing profile read lock; no Meta writes."""
    from src.web.account_pages import cached_only, read_pages

    form = await request.form()
    account = str(form.get("account_label") or "").strip()
    grant = await _builder_access.require(account) if account else None
    if not account:
        return JSONResponse({"ok": False, "state": "failed", "message": "account is required"}, status_code=400)
    if str(form.get("cached") or "") == "1":
        if grant is not None:
            return JSONResponse({"ok": True, "state": "not_loaded", "pages": [], "account": account})
        # Отрисовка билдера: только кэш на машине, профиль не открывается.
        return JSONResponse(await _in_cached_pool(cached_only, account))
    # Без force — ответ из кэша на машине (12 ч): лишний запуск профиля ради списка Страниц не нужен.
    force = str(form.get("force") or "") == "1"
    if not _web_child.is_web_child():
        return JSONResponse(await asyncio.to_thread(read_pages, account, force=force))
    return JSONResponse(await _opauth.execute(grant, read_pages, account, label=account, force=True))


@app.post("/api/account-pixels")
async def api_account_pixels(request: Request) -> Response:
    """Пиксели кабинета для поля Pixel кампании; та же сессия профиля на чтение, без записей в Meta."""
    from src.web.account_pixels import cached_only, read_pixels

    form = await request.form()
    account = str(form.get("account_label") or "").strip()
    grant = await _builder_access.require(account) if account else None
    if not account:
        return JSONResponse({"ok": False, "state": "failed", "message": "account is required"}, status_code=400)
    if str(form.get("cached") or "") == "1":
        if grant is not None:
            return JSONResponse({"ok": True, "state": "not_loaded", "pixels": [], "account": account})
        return JSONResponse(await _in_cached_pool(cached_only, account))
    force = str(form.get("force") or "") == "1"
    if str(form.get("stream") or "") == "1":
        # ACL-2850: строки ожидания («Waiting for a free profile slot», «Opening ...») едут строками JSON
        # по ходу чтения, а не опросом: поле Pixel не молчит, пока профиль не открыт.
        from src.web.account_pixels import stream_pixels

        def lines():
            import json as _json
            if grant is not None:
                try:
                    result = _opauth.run(grant, read_pixels, account, label=account, force=True)
                except _opauth.Denied as exc:
                    result = {"ok": False, "state": "failed", "pixels": [], "message": str(exc)}
                yield _json.dumps({"result": result}, ensure_ascii=False) + "\n"
                return
            for item in stream_pixels(account, force=force):
                yield _json.dumps(item, ensure_ascii=False) + "\n"
        return StreamingResponse(lines(), media_type="application/x-ndjson")
    if not _web_child.is_web_child():
        return JSONResponse(await asyncio.to_thread(read_pixels, account, force=force))
    return JSONResponse(await _opauth.execute(grant, read_pixels, account, label=account, force=True))


async def _landing_access(account, revision, expected=None):
    """Retain the original delegation across slow lookups and local writes."""
    from src.jcloud import client as jcloud

    snapshot = await asyncio.to_thread(jcloud.account_snapshot, account)
    if isinstance(snapshot, str):
        status = 403 if snapshot in ("hub_session", "workspace_denied") else 503
        return None, JSONResponse(jcloud._error(snapshot), status_code=status)
    if (snapshot.assignment if snapshot else "") != revision or (expected is not None and expected != snapshot):
        return None, JSONResponse(jcloud._error("workspace_denied"), status_code=403)
    return snapshot, None


@app.post("/api/jcloud/landings/search")
async def api_jcloud_landings_search(request: Request) -> JSONResponse:
    """ACL-2852: поиск лендингов в JCloudFront для билдера. Только чтение, только по нажатию.

    Токен JCloud остаётся на сервере: в ответ идут лишь поля карточки.
    """
    from src.jcloud import client as jcloud

    form = await request.form()
    account = str(form.get("account_label") or "").strip()
    revision = str(form.get("workspace_revision") or "")
    snapshot, refused = await _landing_access(account, revision)
    if refused is not None:
        return refused
    try:
        page = int(str(form.get("page") or "1"))
    except ValueError:
        page = 1
    try:
        stock_id = int(str(form.get("stock_id") or "")) or None
    except ValueError:
        stock_id = None
    result = await asyncio.to_thread(
        jcloud.search, str(form.get("query") or ""), page=page,
        snapshot_id=str(form.get("snapshot_id") or "") or None,
        mode=str(form.get("mode") or "") or None, stock_id=stock_id)
    if snapshot is not None:
        _, refused = await _landing_access(account, revision, snapshot)
        if refused is not None:
            return refused
    return JSONResponse(result)


@app.post("/api/jcloud/stocks/search")
async def api_jcloud_stocks_search(request: Request) -> JSONResponse:
    """ACL-2852: подсказки ассета (сток JCloudFront) для фильтра поиска лендингов."""
    from src.jcloud import client as jcloud

    form = await request.form()
    account = str(form.get("account_label") or "").strip()
    revision = str(form.get("workspace_revision") or "")
    snapshot, refused = await _landing_access(account, revision)
    if refused is not None:
        return refused
    result = await asyncio.to_thread(jcloud.find_stocks, str(form.get("query") or ""))
    if snapshot is not None:
        _, refused = await _landing_access(account, revision, snapshot)
        if refused is not None:
            return refused
    return JSONResponse(result)


@app.post("/api/account-domain")
async def api_account_domain(request: Request) -> JSONResponse:
    """Сохранить корневой домен аккаунта (Generate подставляет его в следующий раз)."""
    from src.web import account_landings as store

    form = await request.form()
    account = str(form.get("account_label") or "").strip()
    revision = str(form.get("workspace_revision") or "")
    snapshot, refused = await _landing_access(account, revision)
    if refused is not None:
        return refused
    if account:
        grant = await _builder_access.require(account)
        if snapshot is not None:
            _, refused = await _landing_access(account, revision, snapshot)
            if refused is not None:
                return refused
            if grant != snapshot:
                from src.jcloud import client as jcloud
                return JSONResponse(jcloud._error("workspace_denied"), status_code=403)
    if not account:
        return JSONResponse({"ok": False, "message": "account is required"}, status_code=400)
    key = "web:" + snapshot.assignment if snapshot else account
    return JSONResponse(await asyncio.to_thread(store.set_domain, key, form.get("domain")))


@app.post("/api/account-landings")
async def api_account_landings(request: Request) -> JSONResponse:
    """ACL-2852: лендинги аккаунта (до трёх, с процентами). op: get | add | remove | percent."""
    from src.web import account_landings as store

    form = await request.form()
    account = str(form.get("account_label") or "").strip()
    revision = str(form.get("workspace_revision") or "")
    snapshot, refused = await _landing_access(account, revision)
    if refused is not None:
        return refused
    if account:
        grant = await _builder_access.require(account)
        if snapshot is not None:
            _, refused = await _landing_access(account, revision, snapshot)
            if refused is not None:
                return refused
            if grant != snapshot:
                from src.jcloud import client as jcloud
                return JSONResponse(jcloud._error("workspace_denied"), status_code=403)
    if not account:
        return JSONResponse({"ok": False, "message": "account is required"}, status_code=400)
    key = "web:" + snapshot.assignment if snapshot else account
    op = str(form.get("op") or "get")
    if op == "add":
        try:
            landing = json.loads(str(form.get("landing") or ""))
        except ValueError:
            landing = None
        result = await asyncio.to_thread(store.add_landing, key, landing)
    elif op == "remove":
        result = await asyncio.to_thread(store.remove_landing, key, form.get("id"))
    elif op == "percent":
        result = await asyncio.to_thread(store.set_percent, key, form.get("id"), form.get("percent"))
    else:
        result = {"ok": True, "landings": await asyncio.to_thread(store.get_landings, key)}
        # ACL-3147: this person's last used asset of the account, for the Keitaro step's Asset field
        if last := await asyncio.to_thread(_keitaro_links.last_asset, account):
            result["last_asset"] = last
    if snapshot is not None:
        _, refused = await _landing_access(account, revision, snapshot)
        if refused is not None:
            return refused
    return JSONResponse(result)


@app.post("/api/page-forms")
async def api_page_forms(request: Request) -> JSONResponse:
    """ACL-1775: формы Страницы аккаунта для выбора в билдере. Только по нажатию человека.

    Чтение без права записи; ни опроса, ни расписания. Только при `ACL_FB_BACKEND=api`.
    """
    from src.web import page_forms, publish_api

    form = await read_form(request, BUILDER_FORM)
    account = (form.get("account_label") or form.get("account") or "").strip()
    if not account:
        return JSONResponse({"ok": False, "error": "account is required"}, status_code=400)
    if not publish_api.api_enabled():
        return JSONResponse({"ok": False, "error": "Instant Forms need the Graph API backend (ACL_FB_BACKEND=api)."},
                            status_code=409)
    if _web_child.is_web_child():
        selected = str(form.get("page_id") or "").strip() if "page_id" in form else None
        return await _web_builder_read(account, page_forms.read_forms, account, selected)
    if "page_id" in form:
        return JSONResponse(await asyncio.to_thread(page_forms.read_forms, account, str(form.get("page_id") or "").strip()))
    return JSONResponse(await asyncio.to_thread(page_forms.read_forms, account))


@app.post("/api/page-photos")
async def api_page_photos(request: Request) -> JSONResponse:
    """ACL-2188: картинки Страницы для фона формы. Только по нажатию человека; без ссылок на картинки.

    Чтение без права записи; ни опроса, ни расписания. Страница обязательна и должна принадлежать аккаунту.
    """
    from src.web import page_forms, publish_api

    form = await read_form(request, BUILDER_FORM)
    account = (form.get("account_label") or form.get("account") or "").strip()
    page_id = str(form.get("page_id") or "").strip()
    if not account:
        return JSONResponse({"ok": False, "error": "account is required"}, status_code=400)
    if not page_id:
        return JSONResponse({"ok": False, "error": "page_id is required"}, status_code=400)
    if not publish_api.api_enabled():
        return JSONResponse({"ok": False, "error": "Background images need the Graph API backend (ACL_FB_BACKEND=api)."},
                            status_code=409)
    if _web_child.is_web_child():
        return await _web_builder_read(account, page_forms.read_photos, account, page_id)
    return JSONResponse(await asyncio.to_thread(page_forms.read_photos, account, page_id))


@app.post("/api/form-photo-upload")
async def api_form_photo_upload(request: Request) -> JSONResponse:
    """ACL-2533: фон формы из файла. Файл с локальной страницы -> вкладка профиля -> id фото.

    Только по нажатию человека; картинка из Meta назад не читается (предпросмотр - из локального файла).
    Тип определяется по байтам, а не по имени; не jpeg/png и больше 8 МБ - отказ до профиля.
    """
    from src.web import page_forms, publish_api
    from src.web.request_limits import FORM_PHOTO_FORM

    form = await read_form(request, FORM_PHOTO_FORM)
    account = str(form.get("account_label") or form.get("account") or "").strip()
    page_id = str(form.get("page_id") or "").strip()
    upload = form.get("file")
    if not account:
        return JSONResponse({"ok": False, "error": "account is required"}, status_code=400)
    if not page_id:
        return JSONResponse({"ok": False, "error": "page_id is required"}, status_code=400)
    if upload is None or not hasattr(upload, "read"):
        return JSONResponse({"ok": False, "error": "an image file is required"}, status_code=400)
    data = await upload.read()
    if not publish_api.api_enabled():
        return JSONResponse({"ok": False, "error": "Background images need the Graph API backend (ACL_FB_BACKEND=api)."},
                            status_code=409)
    if _web_child.is_web_child():
        return await _web_builder_read(account, page_forms.upload_photo, account, page_id, data)
    return JSONResponse(await asyncio.to_thread(page_forms.upload_photo, account, page_id, data))


@app.get("/api/form-templates")
def api_form_templates_list(force: bool = False) -> JSONResponse:
    """ACL-1776/2054: шаблоны Instant Form из общей библиотеки (в Meta не ходит).

    `templates` - годные к публикации (выбор в билдере); `rows` - все записи для
    вкладки Forms, в том числе invalid; `deleted`, `library`, `migration` - для неё же.
    `force` перечитывает библиотеку: вкладка открывается с ним, билдер - без.
    ACL-2668: билдер отвечает по копии сразу, а открытие выбора — событие:
    библиотека обновляется рядом, к следующему показу.
    """
    from src.fb_api import form_templates

    if not force:
        _sync_team_library_in_background("form_templates")
    try:
        view = form_templates.listing(force=force)
    except form_templates.TemplateError as exc:
        return JSONResponse({"ok": False, "errors": exc.errors}, status_code=503)
    except OSError:
        return JSONResponse({"ok": False, "errors": ["The form template library could not be read on this computer. Try again."]},
                            status_code=503)
    valid = {r["id"]: r["template"] for r in view["rows"] if not r["invalid"]}
    return JSONResponse({"ok": True, "templates": sorted(valid.values(), key=lambda t: t["name"].casefold()),
                         "rows": view["rows"], "deleted": view["deleted"], "library": view["library"],
                         "migration": view["migration"],
                         "limits": {"questions": form_templates.MAX_QUESTIONS}})


def _form_templates_failure(exc) -> JSONResponse:
    from src.fb_api import form_templates

    code = 503 if isinstance(exc, form_templates.LibraryUnavailable) else (
        409 if isinstance(exc, form_templates.TemplateConflict) else 400)
    return JSONResponse({"ok": False, "errors": exc.errors}, status_code=code)


async def _form_templates_call(request: Request, fn):
    """Общий каркас действий над шаблоном: тело -> id -> вызов в потоке -> ответ."""
    from src.fb_api import form_templates

    try:
        raw = await request.json()
    except ValueError:
        raw = {}
    tid = str((raw or {}).get("id") or "") if isinstance(raw, dict) else ""
    try:
        out = await asyncio.to_thread(fn, tid)
    except form_templates.TemplateError as exc:
        return _form_templates_failure(exc)
    except OSError:
        return JSONResponse({"ok": False, "errors": ["The template could not be saved on this computer"]},
                            status_code=500)
    return JSONResponse({"ok": True, **out})


@app.post("/api/form-templates")
async def api_form_templates_save(request: Request) -> JSONResponse:
    """ACL-1776: сохранить шаблон (ошибки проверки - 400, по-английски). Ничего в Meta."""
    from src.fb_api import form_templates

    try:
        raw = await request.json()
    except ValueError:
        return JSONResponse({"ok": False, "errors": ["The template could not be read"]}, status_code=400)
    try:
        saved = await asyncio.to_thread(form_templates.save, raw)
    except form_templates.TemplateError as exc:
        return _form_templates_failure(exc)
    except OSError:
        return JSONResponse({"ok": False, "errors": ["The template could not be saved on this computer"]},
                            status_code=500)
    # ACL-2571: the picture kept on this computer now belongs to the saved template (the library has only its hash).
    if saved.get("cover_local_sha256"):
        from src.fb_api import form_cover_store

        await asyncio.to_thread(form_cover_store.adopt, saved["id"], saved["cover_local_sha256"])
    return JSONResponse({"ok": True, "template": saved})


@app.post("/api/form-templates/cover-file")
async def api_form_template_cover_stage(request: Request) -> JSONResponse:
    """ACL-2571: keep the background picture of a shared template ON THIS COMPUTER; nothing goes to Meta.

    No account or Page is needed. The type comes from the bytes, JPEG/PNG up to 8 MB. The answer is the
    hash that the template record keeps - the team library never receives image bytes.
    """
    from src.fb_api import form_cover_store
    from src.web.request_limits import FORM_PHOTO_FORM

    form = await read_form(request, FORM_PHOTO_FORM)
    upload = form.get("file")
    if upload is None or not hasattr(upload, "read"):
        return JSONResponse({"ok": False, "message": "An image file is required"}, status_code=400)
    data = await upload.read()
    try:
        got = await asyncio.to_thread(form_cover_store.stage, data)
    except OSError:
        return JSONResponse({"ok": False, "message": "The picture could not be kept on this computer"}, status_code=500)
    return JSONResponse(got, status_code=200 if got.get("ok") else 400)


@app.get("/api/form-templates/cover-file")
def api_form_template_cover_file(id: str = "", sha: str = "") -> Response:
    """ACL-2571: the stored picture of a template, for the editor preview (same origin, so `img-src 'self'`)."""
    from src.fb_api import form_cover_store

    data = form_cover_store.read(id, sha)
    if data is None:
        return Response(status_code=404)
    return Response(content=data, media_type=form_cover_store.sniff_image(data) or "application/octet-stream",
                    headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@app.post("/api/form-templates/delete")
async def api_form_templates_delete(request: Request) -> JSONResponse:
    """ACL-1776/2054: убрать шаблон в Recently deleted. Формы на Страницах не трогаются никогда."""
    from src.fb_api import form_templates

    resp = await _form_templates_call(request, lambda tid: {"removed": form_templates.delete(tid)})
    body = json.loads(resp.body)
    if resp.status_code == 200:
        return JSONResponse({"ok": bool(body.get("removed"))})
    return resp


@app.post("/api/form-templates/restore")
async def api_form_templates_restore(request: Request) -> JSONResponse:
    from src.fb_api import form_templates

    return await _form_templates_call(request, lambda tid: {"template": form_templates.restore(tid)})


@app.post("/api/form-templates/duplicate")
async def api_form_templates_duplicate(request: Request) -> JSONResponse:
    from src.fb_api import form_templates

    resp = await _form_templates_call(request, lambda tid: {"template": form_templates.duplicate(tid)})
    if resp.status_code == 200:
        # ACL-2571: a copy keeps the picture kept on this computer.
        from src.fb_api import form_cover_store

        try:
            raw = await request.json()
            src_id = str((raw or {}).get("id") or "")
            new = json.loads(resp.body)["template"]
            if new.get("cover_local_sha256"):
                await asyncio.to_thread(form_cover_store.copy_to, src_id, new["id"], new["cover_local_sha256"])
        except (ValueError, KeyError, OSError, TypeError):
            pass
    return resp


@app.post("/api/form-templates/migrate")
async def api_form_templates_migrate(request: Request) -> JSONResponse:
    """ACL-2054: загрузить локальные шаблоны машины в общую библиотеку (явное действие)."""
    from src.fb_api import form_templates

    return await _form_templates_call(request, lambda _tid: form_templates.migrate_local())


@app.post("/preview-publish")
async def preview_publish(request: Request) -> JSONResponse:
    """Dry-run: convert form slots → PublishJob plan, return JSON (no Meta API calls)."""
    form = await read_form(request, BUILDER_FORM)
    country, account_label, slots = _parse_build_upload_form(form)
    if account_label:
        await _builder_access.require(account_label)
    refused = (_multi_adset_refusal(slots) or _instant_form_refusal(slots)
               or _api_only_fields_refusal(slots))
    if refused is not None:
        return refused
    if not country:
        return JSONResponse({"error": "Country not set — check form."}, status_code=400)
    if not account_label:
        return JSONResponse({"error": "Account label not set — check form."}, status_code=400)
    if not slots:
        return JSONResponse({"error": "No campaign slots found. Make sure the form has at least one campaign."}, status_code=400)
    def preview_for() -> tuple[list, dict[str, str]]:
        from src.web import publish_api, publish_review
        from src.web.publish_jobs import require_graph_creation

        require_graph_creation()
        drafts = publish_api.build_drafts(slots, account_label=account_label, country=country)
        return preview_campaign_drafts(drafts, graph_api=True), publish_review.fingerprints(drafts)

    try:
        # ACL-1399: превью тянет библиотеки и книгу — в потоке, не в цикле.
        plan, review = await asyncio.to_thread(preview_for)
    except _opauth.Denied as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status)
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    body: dict[str, Any] = {"plan": plan, "account": account_label, "country": country}
    if review:
        body["review"] = review
    return JSONResponse(body)


@app.post("/publish-jobs")
async def publish_jobs_start(request: Request) -> JSONResponse:
    """Launch a background publish job. Returns job_id for polling.

    `request_id` (ACL-1399): ключ отправки со страницы. Повтор с тем же
    ключом — после «сервер не ответил» — возвращает то же задание.
    """
    form = await read_form(request, BUILDER_FORM)
    country, account_label, slots = _parse_build_upload_form(form)
    if account_label:
        await _builder_access.require(account_label)
    refused = (_multi_adset_refusal(slots) or _instant_form_refusal(slots)
               or _api_only_fields_refusal(slots))
    if refused is not None:
        return refused
    via_ml = (form.get("via_multilogin") or "1").strip() not in ("0", "false", "no")
    activate = (form.get("activate") or "0").strip() in ("1", "true", "yes")
    dry_run = (form.get("dry_run") or "0").strip() in ("1", "true", "yes")
    user_confirmed = (form.get("user_confirmed") or "0").strip() in ("1", "true", "yes")
    request_id = (form.get("request_id") or "").strip()
    if activate:
        return JSONResponse(
            {"error": "Live activation is disabled: ACM creates draft-only campaigns."},
            status_code=403,
        )
    if not user_confirmed:
        return JSONResponse(
            {"error": "Publish blocked: confirm in the dashboard UI first (user_confirmed=0)."},
            status_code=403,
        )
    if not country or not account_label or not slots:
        return JSONResponse({"error": "Missing country, account or slots."}, status_code=400)
    from src.web.publish_jobs import require_graph_creation
    try:
        require_graph_creation()
    except _opauth.Denied as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status)
    skipped = _mlx_batch_refusal(form, account_label)
    if skipped is not None:
        body = json.loads(skipped.body)
        return JSONResponse({"error": body["error"], "code": body["code"], "skipped": True}, status_code=409)
    # ACL-2353: снимок ревью. Поле бывает только у Graph API; у RPA - отказ, ничего не создаётся.
    from src.web import publish_api as _pa, publish_review as _pr

    review_raw = (form.get("review_json") or "").strip()
    review: dict[str, Any] | None = None
    if review_raw:
        if not _pa.api_enabled():
            return JSONResponse({"error": "A review snapshot is only accepted by the Graph API backend. "
                                          "Nothing was created."}, status_code=409)
        try:
            review = _pr.parse_review_json(review_raw)
        except _pr.ReviewBad as exc:
            return JSONResponse({"error": f"{exc}. Nothing was created."}, status_code=400)

    def launch() -> tuple[str, int, list[dict[str, Any]]]:
        # ACL-2562: lookup, review check, job start and review.confirmed are one step per request key, so two
        # near-simultaneous first sends with one key create one job and log once; the second is a resend.
        from src.web.builder_lifecycle import admission
        with request_guard(request_id), admission():
            return _launch_locked()

    def _launch_locked() -> tuple[str, int, list[dict[str, Any]]]:
        # Черновики собираются из библиотек и книги — не в цикле событий:
        # иначе запуск публикации ждал бы (и держал бы) весь сервер.
        frozen: list[Any] | None = None
        refused: list[dict[str, Any]] = []
        # A resend with the same request key returns the existing job first (ACL-1399, spec 5.5.1): no new
        # drafts, no review check against a changed library, no second review.confirmed. ACL-2562: the answer
        # carries the refused rows of the first request, so the screen is the same as after the first answer.
        again = known_request_job(request_id)
        if again:
            existing = get_job(again) or {}
            from src.web.publish_jobs import authorize_job
            authorize_job(again, account_label)
            return again, int(existing.get("total") or len(slots)), job_review_refused(again)
        from src.web.builder_lifecycle import check_publication
        check_publication(form, account_label, country)
        if review is not None:
            # Один раз строим черновики и сверяем отпечатки; дальше задание работает с ЭТИМИ черновиками (D4, D5).
            from src.acl_event_log.events import review_refused_payload

            drafts = _pa.build_drafts(slots, account_label=account_label, country=country)
            frozen, changed = _pr.check_submit(drafts, review)
            if changed:
                _log_review_event("review.refused", review_refused_payload("submit", changed), account_label)
                refused = [{"name": n, "code": _pr.CODE_STALE} for n in changed]
            if not frozen:
                raise _pr.ReviewStale(changed)
        cards = {} if dry_run else _builder_forms(form)
        job_id = start_job(
            account_label,
            country,
            slots,
            **({"builder_forms": cards} if cards else {}),
            via_multilogin=via_ml,
            activate=False,
            dry_run=dry_run,
            # The server owns this safety decision; a client cannot opt out.
            hand_off=True,
            request_id=request_id,
            reviewed=review,
            frozen_drafts=frozen,
            review_refused=refused,
        )
        if review is not None and frozen is not None:
            from src.acl_event_log.events import review_confirmed_payload

            _log_review_event("review.confirmed", review_confirmed_payload(review, _pr.fingerprints(frozen)),
                              account_label, job_id=job_id)
        # Сколько кампаний — из самого задания: start_job уже собрал черновики
        # (ревью PR #408, R8 — второй сборки не нужно).
        job = get_job(job_id) or {}
        return job_id, int(job.get("total") or len(slots)), refused

    from src.web.builder_lifecycle import Conflict as BuilderLifecycleConflict
    try:
        job_id, total, refused_rows = await asyncio.to_thread(launch)
    except _opauth.Denied as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status)
    except BuilderLifecycleConflict as exc:
        return JSONResponse({"error": str(exc), "code": "builder_lifecycle_changed"}, status_code=409)
    except _pr.ReviewStale as exc:
        return JSONResponse({"error": _pr.stale_text(exc.changed), "code": exc.code, "changed": exc.changed},
                            status_code=409)
    except _buyer_holds.ProfileHeld as exc:
        # ACL-3173: the account is with a buyer on their own PC; not "busy", nothing to retry.
        return JSONResponse({"error": str(exc), "code": "held"}, status_code=409)
    except DuplicateJobError as exc:
        # ACL-1603: у аккаунта уже есть идущее или ждущее задание — второго нет.
        return JSONResponse({"error": str(exc), "duplicate": True, "account": exc.account_label,
                             "job_id": exc.job_id}, status_code=409)
    except (RuntimeError, ValueError, OSError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=503)
    answer: dict[str, Any] = {"job_id": job_id, "total": total}
    if refused_rows:
        answer["refused"] = refused_rows
        answer["refused_text"] = _pr.stale_text([r["name"] for r in refused_rows])
    return JSONResponse(answer)


def _log_review_event(name: str, payload: dict[str, Any], account: str, *, job_id: str | None = None) -> None:
    """ACL-2353: событие ревью в общий журнал; сбой журнала ход запроса не меняет."""
    try:
        from src.acl_event_log import emit

        emit(name, payload, job_id=job_id, account=account or None)
    except Exception:  # noqa: BLE001
        pass


@app.post("/api/publish-review/event")
async def publish_review_event(request: Request) -> JSONResponse:
    """ACL-2353: страница сообщает, что окно ревью открыли или закрыли. Только два имени, только счётчики."""
    from src.acl_event_log.events import review_ui_payload

    try:
        raw = await request.json()
    except ValueError:
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    name = str(raw.get("event") or "")
    payload = review_ui_payload(name, raw)
    if payload is None:
        return JSONResponse({"ok": False}, status_code=400)
    _log_review_event(name, payload, "")
    return JSONResponse({"ok": True})


async def _web_builder_read(account, operation, *args, cached=False, **kwargs):
    """Run a read in the checked account context, discarding results after reassignment."""
    grant = await _builder_access.require(account)
    if grant is None or grant.account != account:
        raise HTTPException(403, "Select the exact assigned Builder account.")

    def read():
        result = operation(*args, **kwargs)
        _opauth.revalidate(grant, label=account)
        return result

    pool = _in_cached_pool if cached else asyncio.to_thread
    try:
        return JSONResponse(await pool(_opauth.run, grant, read, label=account))
    except _opauth.Denied as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@app.post("/publish-plan")
async def publish_plan(request: Request) -> JSONResponse:
    """ACL-1761: «Check plan (no writes)» — предпроверка и план, ни одной записи.

    Только при `ACL_FB_BACKEND=api` и только с явным `dry_run=1`. Задания
    публикации не заводит: путь чтения ACL-1760 (свой замок чтения, профиль —
    как у Read spend), клиент без права записи.
    """
    from src.web import publish_api

    form = await read_form(request, BUILDER_FORM)
    if (form.get("dry_run") or "").strip() != "1":
        return JSONResponse({"error": "Check plan only runs as a dry run (dry_run=1)."}, status_code=400)
    if not publish_api.api_enabled():
        return JSONResponse({"error": "Check plan needs the Graph API backend (ACL_FB_BACKEND=api)."},
                            status_code=409)
    country, account_label, slots = _parse_build_upload_form(form)
    if account_label and not _web_child.is_web_child():
        await _builder_access.require(account_label)
    if not country or not account_label or not slots:
        return JSONResponse({"error": "Missing country, account or slots."}, status_code=400)
    from src.fb_api.connection import confirmed_reopen
    # ACL-2266: force=1 («Re-check all») не читает кэш вердиктов сервера.
    force = (form.get("force") or "").strip() == "1"
    with confirmed_reopen((form.get("confirm_reopen") or "").strip() == "1"):
        if _web_child.is_web_child():
            return await _web_builder_read(account_label, publish_api.check_plan, slots,
                                           account_label=account_label, country=country, force=force)
        result = await asyncio.to_thread(publish_api.check_plan, slots, account_label=account_label,
                                         country=country, force=force)
    return JSONResponse(result)


@app.post("/publish-plan/cached")
async def publish_plan_cached(request: Request) -> JSONResponse:
    """ACL-2266: только готовые вердикты из кэша сервера (без профиля, Meta и check_plan) — для восстановления
    значков после перезагрузки страницы. Тот же вход и те же условия, что у /publish-plan."""
    from src.web import publish_api

    form = await read_form(request, BUILDER_FORM)
    if (form.get("dry_run") or "").strip() != "1":
        return JSONResponse({"error": "Check plan only runs as a dry run (dry_run=1)."}, status_code=400)
    if not publish_api.api_enabled():
        return JSONResponse({"error": "Check plan needs the Graph API backend (ACL_FB_BACKEND=api)."},
                            status_code=409)
    country, account_label, slots = _parse_build_upload_form(form)
    if not country or not account_label or not slots:
        return JSONResponse({"error": "Missing country, account or slots."}, status_code=400)
    if _web_child.is_web_child():
        return await _web_builder_read(account_label, publish_api.cached_plan, slots,
                                       account_label=account_label, country=country, cached=True)
    return JSONResponse(await _in_cached_pool(publish_api.cached_plan, slots, account_label=account_label,
                                              country=country))


# ACL-1771: подтверждённые соответствия «термин библиотеки -> id Meta» (локальный кэш резолвера).
# Только файл на этой машине: в Meta ничего не уходит. Тот же вход, что у /publish-plan:
# локальный адрес (общий middleware) и бэкенд API; подтвердить можно только кандидата,
# показанного в последнем Check plan для этого термина.
async def _targeting_body(request: Request) -> dict:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    return body if isinstance(body, dict) else {}


def _drop_plan_verdicts(trigger: str) -> None:
    """ACL-2266: термин может сидеть в любой кампании — готовые вердикты Check plan забываем все."""
    from src.web import plan_cache

    plan_cache.invalidate_all(trigger)


@app.get("/publish-plan/waiting")
async def publish_plan_waiting(request: Request) -> JSONResponse:
    """Пока Check plan идёт: какие аккаунты ждут свободного места профиля.

    Строка та же, что у Read spend («Waiting for a free profile slot», «Opening …»):
    её ставит очередь профилей (`account_spend_api._open_gated`). Только память
    сервера — ни MLX, ни браузера, ни Meta.
    """
    from src.analysis_agent import account_spend

    labels = [a.strip() for a in request.query_params.getlist("account") if a.strip()][:50]
    for label in labels:
        await _builder_access.require(label, projection=False)
    notes = {label: account_spend.hand_wait_note(label) for label in labels}
    return JSONResponse({"waiting": {k: v for k, v in notes.items() if v}})


# ACL-1800: команды над существующими кампаниями (статус/бюджет/ставка) — только
# при ACL_FB_BACKEND=api, только по клику человека и с подтверждением превью.
@app.post("/campaign-commands/preview")
async def campaign_commands_preview(request: Request) -> JSONResponse:
    from src.web import campaign_commands, web_child

    body = await _campaign_commands_body(request)
    if web_child.is_web_child():
        from src.web import staging_budgets
        data, code = await asyncio.to_thread(staging_budgets.dispatch, "preview", body)
    else:
        data, code = await asyncio.to_thread(campaign_commands.run_preview, body)
    return JSONResponse(data, status_code=code)


@app.post("/campaign-commands/bulk/preview")
async def campaign_commands_bulk_preview(request: Request) -> JSONResponse:
    """ACL-2457: bulk edit preview; confirming it goes through `/campaign-commands/execute`."""
    from src.web import campaign_commands, web_child

    body = await _campaign_commands_body(request)
    if web_child.is_web_child():
        from src.web import staging_budgets
        data, code = await asyncio.to_thread(staging_budgets.dispatch, "bulk", body)
    else:
        data, code = await asyncio.to_thread(campaign_commands.run_bulk_preview, body)
    return JSONResponse(data, status_code=code)


@app.post("/campaign-commands/execute")
async def campaign_commands_execute(request: Request) -> JSONResponse:
    from src.web import campaign_commands, web_child

    body = await _campaign_commands_body(request)
    if web_child.is_web_child():
        from src.web import staging_budgets
        data, code = await asyncio.to_thread(staging_budgets.dispatch, "execute", body)
    else:
        data, code = await asyncio.to_thread(campaign_commands.run_execute, body)
    return JSONResponse(data, status_code=code)


@app.get("/campaign-commands/availability")
async def campaign_commands_availability() -> JSONResponse:
    from src.web import campaign_commands

    data = campaign_commands.availability()
    return JSONResponse(data)


@app.get("/campaign-commands/history")
async def campaign_commands_history(request: Request) -> JSONResponse:
    """Журнал команд аккаунта; объявлен до `/campaign-commands/{op_id}`."""
    from src.web import campaign_commands

    try:
        limit = int(request.query_params.get("limit") or 20)
    except ValueError:
        limit = 20
    account = (request.query_params.get("account") or "").strip()
    grant = await _opauth.require_account(account, projection=False) if account else None
    data, code = await asyncio.to_thread(campaign_commands.account_history, account, limit,
                                         grant.assignment if grant else "")
    return JSONResponse(data, status_code=code)


@app.get("/campaign-commands/{op_id}")
async def campaign_commands_status(op_id: str) -> JSONResponse:
    from src.web import campaign_commands, web_child

    body = {"op_id": op_id}
    if web_child.is_web_child():
        from src.web import staging_budgets
        data, code = await asyncio.to_thread(staging_budgets.dispatch, "status", body)
    else:
        data, code = campaign_commands.get_status(op_id)
    return JSONResponse(data, status_code=code)


async def _campaign_commands_body(request: Request) -> dict:
    try:
        body = await request.json()
    except Exception:
        body = {}
    return body if isinstance(body, dict) else {}


# ACL-1816: Rules - журнал оценок и «Evaluate now». Только чтение и постановка в очередь.
@app.get("/rules/evaluations")
async def rules_evaluations(request: Request) -> JSONResponse:
    from src.web import rules_api

    q = request.query_params
    data, code = await asyncio.to_thread(rules_api.list_evaluations, q.get("rule", ""), q.get("limit"))
    return JSONResponse(data, status_code=code)


@app.post("/rules/evaluate-now")
async def rules_evaluate_now(request: Request) -> JSONResponse:
    from src.web import rules_api

    body = await _campaign_commands_body(request)
    data, code = await asyncio.to_thread(rules_api.evaluate_now, body)
    return JSONResponse(data, status_code=code)


def _targeting_gate() -> JSONResponse | None:
    from src.web import publish_api

    if not publish_api.api_enabled():
        return JSONResponse({"error": "Targeting confirmation needs the Graph API backend (ACL_FB_BACKEND=api)."},
                            status_code=409)
    return None


@app.get("/targeting-resolver/cache")
async def targeting_resolver_cache() -> JSONResponse:
    from src.fb_api.targeting_resolver import ConfirmedStore, ConfirmedStoreUnreadable

    blocked = _targeting_gate()
    if blocked:
        return blocked
    try:
        return JSONResponse({"entries": ConfirmedStore().entries()})
    except ConfirmedStoreUnreadable as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)


@app.post("/targeting-resolver/confirm")
async def targeting_resolver_confirm(request: Request) -> JSONResponse:
    """Человек подтвердил кандидата Check plan: запомнить (тип, термин) -> id + имя."""
    from src.fb_api import targeting_resolver as tr

    blocked = _targeting_gate()
    if blocked:
        return blocked
    body = await _targeting_body(request)
    term, cid, ctype = str(body.get("term") or ""), str(body.get("id") or ""), str(body.get("type") or "")
    cand = tr.candidate_for(term, cid, ctype)
    if cand is None:
        return JSONResponse({"error": "That pick was not among the candidates of the last Check with Meta "
                                      "for this term. Press Check with Meta and choose from its list."},
                            status_code=400)
    try:
        # Имя и состав берутся у кандидата, который показал сервер, а не из запроса.
        row = tr.ConfirmedStore().put(term, id=cand["id"], type=cand["type"], name=cand["name"],
                                      picks=cand.get("picks"))
    except tr.ConfirmedStoreUnreadable as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    _drop_plan_verdicts("targeting_confirm")
    return JSONResponse({"ok": True, "entry": row})


@app.post("/targeting-resolver/clear")
async def targeting_resolver_clear(request: Request) -> JSONResponse:
    """Забыть один подтверждённый термин (`term`) или все (`all: true`).

    ACL-2267: заодно и из долгого кэша точных находок - «забыть» значит искать заново.
    """
    from src.fb_api import facts_cache
    from src.fb_api.targeting_resolver import ConfirmedStore, ConfirmedStoreUnreadable, norm

    blocked = _targeting_gate()
    if blocked:
        return blocked
    body = await _targeting_body(request)
    store = ConfirmedStore()
    facts = facts_cache.default()
    try:
        if body.get("all") is True:
            removed = store.clear()
            facts.clear()
            _drop_plan_verdicts("targeting_clear")
            return JSONResponse({"ok": True, "removed": removed})
        term = str(body.get("term") or "")
        if not term.strip():
            return JSONResponse({"error": "Give a term, or all=true."}, status_code=400)
        removed = 1 if store.remove(term) else 0
    except ConfirmedStoreUnreadable as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    facts.drop_terms([facts.term_key("term", norm(term))])
    _drop_plan_verdicts("targeting_clear")
    return JSONResponse({"ok": True, "removed": removed})


# ACL-1822: страница Rules. Локальные чтения и записи в файлы правил; в Meta пишут только
# человеческие команды (`/campaign-commands/*`).
@app.get("/rules/overview")
async def rules_overview(request: Request) -> JSONResponse:
    from src.web import rules_api, rules_runtime

    def run():
        return rules_api.overview(request.query_params.get("owner", ""),
                                  engine_status=lambda: rules_runtime.get_engine().status())
    data, code = await asyncio.to_thread(run)
    return JSONResponse(data, status_code=code)


@app.get("/rules/activity")
async def rules_activity(request: Request) -> JSONResponse:
    from src.web import rules_api

    q = request.query_params
    data, code = await asyncio.to_thread(rules_api.activity, q.get("owner", ""), q.get("limit"))
    return JSONResponse(data, status_code=code)


@app.get("/rules/scope-options")
async def rules_scope_options(request: Request) -> JSONResponse:
    from src.web import rules_api

    data, code = await asyncio.to_thread(rules_api.scope_options, request.query_params.get("account", ""))
    return JSONResponse(data, status_code=code)


@app.get("/rules/cells")
async def rules_cells(request: Request) -> JSONResponse:
    from src.web import rules_api

    q = request.query_params
    data, code = await asyncio.to_thread(rules_api.cells, q.get("account", ""), q.get("owner", ""))
    return JSONResponse(data, status_code=code)


@app.post("/rules/save")
async def rules_save(request: Request) -> JSONResponse:
    from src.web import rules_api

    data, code = await asyncio.to_thread(rules_api.save_rule, await _campaign_commands_body(request))
    return JSONResponse(data, status_code=code)


@app.post("/rules/mode")
async def rules_mode(request: Request) -> JSONResponse:
    from src.web import rules_api

    data, code = await asyncio.to_thread(rules_api.set_rule_mode, await _campaign_commands_body(request))
    return JSONResponse(data, status_code=code)


@app.post("/rules/duplicate")
async def rules_duplicate(request: Request) -> JSONResponse:
    from src.web import rules_api

    data, code = await asyncio.to_thread(rules_api.duplicate_rule, await _campaign_commands_body(request))
    return JSONResponse(data, status_code=code)


@app.post("/rules/dismiss")
async def rules_dismiss(request: Request) -> JSONResponse:
    from src.web import rules_api

    data, code = await asyncio.to_thread(rules_api.dismiss_proposal, await _campaign_commands_body(request))
    return JSONResponse(data, status_code=code)


@app.post("/rules/action-result")
async def rules_action_result(request: Request) -> JSONResponse:
    from src.web import rules_api

    data, code = await asyncio.to_thread(rules_api.record_action_result, await _campaign_commands_body(request))
    return JSONResponse(data, status_code=code)


@app.post("/rules/undo-request")
async def rules_undo_request(request: Request) -> JSONResponse:
    from src.web import rules_api

    data, code = await asyncio.to_thread(rules_api.prepare_undo, await _campaign_commands_body(request))
    return JSONResponse(data, status_code=code)


@app.post("/rules/undo-result")
async def rules_undo_result(request: Request) -> JSONResponse:
    from src.web import rules_api

    data, code = await asyncio.to_thread(rules_api.record_undo_result, await _campaign_commands_body(request))
    return JSONResponse(data, status_code=code)


# ACL-1812: тёплые сессии. Состояние строк — только реестр и процессы на машине
# (ни одного вызова к Meta); запуск и закрытие профилей — по клику человека.
@app.get("/warm/state")
async def warm_state(request: Request) -> JSONResponse:
    from src.web import warm_api

    labels = request.query_params.getlist("account")
    allowed = await asyncio.to_thread(_opauth.allowed_labels)
    if allowed is not None:
        labels = [a for a in labels if _opauth.account_key(a) in allowed]
        # ACL-3635: a team account is not in this person's map, its profile is known from the scope
        rows = {a: allowed.get(_opauth.account_key(a)) for a in labels}
        profiles = {a: str(row.get("profile_id") or "").strip() for a, row in rows.items()
                    if isinstance(row, dict) and row.get("user_email") != _web_child.web_user()}
        if profiles:
            return JSONResponse(await asyncio.to_thread(warm_api.state, labels, profiles))
    return JSONResponse(await asyncio.to_thread(warm_api.state, labels))


async def _require_labels(labels: list[str]) -> None:
    """Web: every named account is in the person's scope, or nothing starts for any of them."""
    from src.web import warm_api

    if _web_child.is_web_child() and len(labels) > warm_api.MAX_ACCOUNTS:
        raise HTTPException(400, f"Choose at most {warm_api.MAX_ACCOUNTS} accounts at a time.")
    await _opauth.require_accounts(labels)


@app.post("/warm/open")
async def warm_open(request: Request) -> JSONResponse:
    from src.web import warm_api

    body = await _campaign_commands_body(request)
    await _require_labels(warm_api._clean_labels(body.get("accounts")))
    data, code = await asyncio.to_thread(warm_api.start_open, body.get("accounts"), body.get("confirm_reopen") is True)
    return JSONResponse(data, status_code=code)


@app.post("/warm/ensure")
async def warm_ensure(request: Request) -> JSONResponse:
    """ACL-2268: queue the automatic start of ONE account's profile (a person's add/duplicate/edit in the Builder)."""
    from src.web import warm_api

    body = await _campaign_commands_body(request)
    await _require_labels(warm_api._clean_labels(body.get("accounts")))
    data, code = await asyncio.to_thread(warm_api.ensure_open, body.get("accounts"), body.get("trigger"),
                                         body.get("campaigns"))
    return JSONResponse(data, status_code=code)


@app.post("/connection/prepare")
async def connection_prepare(request: Request) -> JSONResponse:
    from src.web import warm_api
    body = await _campaign_commands_body(request)
    if _web_child.is_web_child():
        label = str(body.get("account") or "")
        await _builder_access.require(label)
        return JSONResponse({"ok": True, "account": label, "code": "deferred_to_authorized_job", "skipped": True})
    data,code = await asyncio.to_thread(warm_api.prepare_connection,str(body.get("account") or ""),body.get("confirm_reopen") is True)
    return JSONResponse(data,status_code=code)


@app.get("/warm/settings")
async def connection_settings_read() -> JSONResponse:
    from src.web import warm_api
    from src.fb_api.connection import settings
    refused = warm_api._guard()
    if refused:
        return JSONResponse(refused[0],status_code=refused[1])
    return JSONResponse(settings())


@app.post("/warm/settings")
async def connection_settings_write(request: Request) -> JSONResponse:
    from src.web import warm_api
    from src.fb_api.connection import save_settings
    refused = warm_api._guard()
    if refused:
        return JSONResponse(refused[0],status_code=refused[1])
    body = await _campaign_commands_body(request)
    try:
        data = await asyncio.to_thread(save_settings,body)
    except ValueError as exc:
        return JSONResponse({"error":str(exc)},status_code=400)
    return JSONResponse(data)


@app.get("/warm/job/{job_id}")
async def warm_job(job_id: str) -> JSONResponse:
    from src.web import warm_api

    data, code = warm_api.job_status(job_id)
    return JSONResponse(data, status_code=code)


@app.post("/warm/close")
async def warm_close(request: Request) -> JSONResponse:
    from src.web import warm_api

    body = await _campaign_commands_body(request)
    await _require_labels(warm_api._clean_labels(body.get("accounts")))
    data, code = await asyncio.to_thread(warm_api.close_profiles, body.get("accounts"),
                                         body.get("confirm") is True)
    return JSONResponse(data, status_code=code)


@app.get("/publish-history")
async def publish_history_recent(limit: int = 50) -> JSONResponse:
    """ACL-2292: the last finished publish jobs (newest first), read from disk."""
    from starlette.concurrency import run_in_threadpool

    from src.web.publish_history import recent

    try:
        runs = await run_in_threadpool(recent, limit, web=_web_child.is_web_child())
    except _opauth.Denied as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status)
    return JSONResponse({"runs": runs})


@app.get("/publish-jobs/slots")
async def publish_jobs_slots() -> JSONResponse:
    """Сколько профилей публикуют разом и почему (ACL-1321).

    Объявлен до `/publish-jobs/{job_id}`: иначе «slots» ушло бы туда номером
    задания. Решение — по свободной памяти или по `ACL_MAX_PARALLEL_PROFILES`.
    """
    from src.web import publish_jobs
    from src.web.publish_jobs import slots_snapshot

    snap = slots_snapshot()
    theirs = {a.get("job_id") for a in snap["accounts"] if not publish_jobs.is_mine(a.get("job_id"))}
    if theirs:      # ACL-3603: a job another person started keeps running; it is not shown
        snap = {**snap, "accounts": [a for a in snap["accounts"] if a.get("job_id") not in theirs],
                **{k: [j for j in snap.get(k) or [] if j.get("job_id") not in theirs] for k in ("running", "waiting")}}
    allowed = await asyncio.to_thread(_opauth.allowed_labels)
    if allowed is not None:
        # A reassigned account leaves the list even while its last job is still ending.
        gone = {a.get("job_id") for a in snap["accounts"] if _opauth.account_key(a["account"]) not in allowed}
        snap = {**snap, "accounts": [a for a in snap["accounts"] if _opauth.account_key(a["account"]) in allowed],
                **{k: [j for j in snap.get(k) or [] if j.get("job_id") not in gone] for k in ("running", "waiting")}}
    return JSONResponse(snap)


@app.get("/api/publish-preflight")
async def api_publish_preflight(accounts: str = "") -> JSONResponse:
    """Кто из аккаунтов не сможет работать — до постановки в очередь (ACL-1604).

    Один разбор на нажатие «Publish all», только по перечисленным аккаунтам.
    Профили не открываются и не трогаются: читаются карта, срок токена, статус
    кабинета, журнал прошлых прогонов и список открытых профилей (см.
    `publish_preflight`).
    """
    from src.web import publish_preflight as pf

    names = [a.strip() for a in (accounts or "").split(",") if a.strip()][:60]

    grants = [await _builder_access.require(name) for name in names]

    def run() -> dict:
        map_path = get_ad_account_map_path()
        amap = load_ad_account_map(map_path) if os.path.isfile(map_path) else {}
        if _web_child.is_web_child():
            resolved = {}
            for name, grant in zip(names, grants):
                entry = resolve_account_entry(amap, name)
                with _opauth.job_grant(grant):
                    _opauth.verify_entry(entry, name)
                resolved[name] = entry
            amap = resolved
        result = pf.summary(pf.preflight(names, amap=amap))
        pf.record(result)
        return result

    try:
        return JSONResponse(await asyncio.to_thread(run))
    except _opauth.Denied as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status)


@app.get("/api/meta-rules/capabilities")
async def api_meta_rules_capabilities() -> JSONResponse:
    """Допустимые цели, цели оптимизации, billing events, CTA и destination (ACL-1807).

    Только значения со статусом `ga` из `config/meta_rules/`; сети нет. Решение
    «пускать ли кампанию» остаётся за `check_job` на сервере. Реестр не читается —
    503, билдер тогда ничего не ограничивает.
    """
    from src.campaign_bridge import meta_rules

    try:
        return JSONResponse(await asyncio.to_thread(meta_rules.capabilities))
    except Exception as e:  # реестр не прочитался/не соответствует схеме — билдер ничего не режет
        return JSONResponse({"error": str(e)}, status_code=503)


@app.post("/api/publish-preflight/decision")
async def api_publish_preflight_decision(request: Request) -> JSONResponse:
    """Что владелец решил по списку «Not ready»: в телеметрию, для разбора потом."""
    from src.web import publish_preflight as pf

    try:
        body = await request.json()
    except Exception:
        body = {}
    body = body if isinstance(body, dict) else {}

    def names(key: str) -> list[str]:
        raw = body.get(key)
        return [str(x)[:80] for x in raw][:60] if isinstance(raw, list) else []

    queued, skipped, anyway = names("queued"), names("skipped"), names("run_anyway")
    for name in queued + skipped + anyway:
        await _builder_access.require(name, projection=False)
    pf.record({"accounts": [], "ready": queued, "not_ready": skipped + anyway},
              step="publish_preflight_decision",
              extra={"queued": len(queued), "skipped": skipped, "run_anyway": anyway})
    return JSONResponse({"ok": True})


@app.post("/publish-jobs/kept/release")
async def publish_jobs_release_kept(request: Request) -> JSONResponse:
    """«Release» у оставленного окна в очереди: снять с него место (ACL-1603).

    Не зависит от панели задания. Окно не закрывается — только перестаёт
    считаться в потолке профилей. Объявлен до `/publish-jobs/{job_id}/…`.
    """
    form = await read_form(request)
    from src.web.publish_jobs import release_kept

    account = str(form.get("account") or "")
    await _opauth.require_account(account)
    got = release_kept(account)
    return JSONResponse(got, status_code=200 if got.get("ok") else 404)


@app.post("/publish-jobs/kept/close")
async def publish_jobs_close_kept(request: Request) -> JSONResponse:
    """«Close window» in a queued job's memory message (ACL-2278): close a finished window softly.

    Declared before `/publish-jobs/{job_id}/…`. Runs off the event loop: the stop waits for Multilogin.
    """
    form = await read_form(request)
    from src.web.publish_jobs import close_kept_window

    account = str(form.get("account") or "")
    grant = await _opauth.require_account(account)
    got = await _opauth.execute(grant, close_kept_window, account, label=account)
    if got.get("ok"):
        return JSONResponse(got)
    status = {"not_found": 404, "busy": 409}.get(str(got.get("code")), 502)
    return JSONResponse(got, status_code=status)


@app.post("/publish-jobs/{job_id}/cancel")
async def publish_jobs_cancel(job_id: str) -> JSONResponse:
    """Stop a running publish/RPA job; Multilogin window stays open."""
    from src.web import publish_jobs

    if _web_child.is_web_child():
        from src.web.publish_jobs import authorize_job
        try:
            await asyncio.to_thread(authorize_job, job_id)
        except _opauth.Denied as exc:
            return JSONResponse({"error": str(exc)}, status_code=exc.status)
    if not publish_jobs.is_mine(job_id):         # ACL-3603
        return JSONResponse({"error": "Job not found"}, status_code=404)
    result = cancel_job(job_id)
    if not result.get("ok"):
        return JSONResponse(result, status_code=404 if result.get("error") == "Job not found" else 400)
    return JSONResponse(result)


@app.post("/publish-jobs/{job_id}/close-profile")
async def publish_jobs_close_profile(job_id: str) -> JSONResponse:
    """«Close profile» on a finished job's panel (ACL-1444).

    Graceful MLX API stop of that account's profile (never kill); refused
    with 409 while a run or a read is using the profile. Runs off the event
    loop: the stop waits for Multilogin.
    """
    from starlette.concurrency import run_in_threadpool

    from src.web.publish_jobs import close_profile, is_mine

    if not is_mine(job_id):                      # ACL-3603
        return JSONResponse({"error": "Job not found"}, status_code=404)
    if _web_child.is_web_child():
        from src.web.publish_jobs import authorize_job

        def close_in_scope() -> dict:
            authorize_job(job_id)
            label = str((get_job(job_id) or {}).get("account_label") or "")
            return _opauth.run_current(label, close_profile, job_id)
        try:
            result = await run_in_threadpool(close_in_scope)
        except _opauth.Denied as exc:
            return JSONResponse({"error": str(exc)}, status_code=exc.status)
    else:
        result = await run_in_threadpool(close_profile, job_id)
    if result.get("ok"):
        return JSONResponse(result)
    status = {"not_found": 404, "busy": 409}.get(str(result.get("code")), 502)
    return JSONResponse(result, status_code=status)


@app.get("/publish-jobs/{job_id}")
async def publish_jobs_status(job_id: str) -> JSONResponse:
    """Poll publish job progress. Returns status + results so far."""
    from src.web.publish_history import find_job

    web = _web_child.is_web_child()
    try:
        if web:
            from src.web.publish_jobs import authorize_job, has_live_job
            if has_live_job(job_id):
                await asyncio.to_thread(authorize_job, job_id)
                job = get_job(job_id)
            else:
                job = await asyncio.to_thread(find_job, job_id, web=True)
        else:
            from src.web.publish_jobs import is_mine
            job = (get_job(job_id) if is_mine(job_id) else None) or find_job(job_id)
    except _opauth.Denied as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status)
    if job is None:
        return JSONResponse({"error": "Job not found."}, status_code=404)
    return JSONResponse(job)


@app.get("/publish-jobs/{job_id}/progress")
async def publish_jobs_progress(job_id: str) -> JSONResponse:
    """Где каждая кампания задания: итог, последний шаг робота, тишина (ACL-1315).

    Читает хвост телеметрии — ящик билдера ставит по этому ответу точку у
    имени кампании. 404, как и у статуса: после перезапуска дешборда задания
    нет, и страница перестаёт показывать его идущим.
    """
    from src.web.publish_progress import job_progress

    if _web_child.is_web_child():
        from src.web.publish_jobs import authorize_job
        try:
            await asyncio.to_thread(authorize_job, job_id)
        except _opauth.Denied as exc:
            return JSONResponse({"error": str(exc)}, status_code=exc.status)
    from src.web.publish_jobs import is_mine

    job = get_job(job_id) if is_mine(job_id) else None
    if job is None:
        return JSONResponse({"error": "Job not found."}, status_code=404)
    return JSONResponse(job_progress(job))


@app.post("/build-upload")
async def build_upload(request: Request) -> Response:
    """Build Upload FB xlsx from campaign builder slots for one account."""
    form = await read_form(request, BUILDER_FORM)
    country, account_label, slots = _parse_build_upload_form(form)
    if account_label:
        await _opauth.require_account(account_label)
    if _several_adsets(slots):
        # ACL-1768: таблица Upload FB знает один набор на кампанию - не отбрасывать лишние молча.
        return await _in_report_pool(
            _render_report, request,
            upload_errors={(form.get("country") or "").strip() or country:
                           {account_label: [MULTI_ADSET_RPA_ERROR.split(" (")[0] + ": Upload FB cannot hold them."]}},
        )
    custom = [s for s in slots if s.get("adset_name") or s.get("pixel_id")]
    if custom:
        # ACL-1768: имя набора и пиксель набора таблица Upload FB не несёт - не отбрасывать молча.
        return await _in_report_pool(
            _render_report, request,
            upload_errors={(form.get("country") or "").strip() or country:
                           {account_label: ["Upload FB cannot hold a custom ad set name or pixel; "
                                            "use Publish with the API backend."]}},
        )
    if any(s.get("typed_texts") for s in slots):
        # ACL-3080: тексты Type живут в карточке, а таблица Upload FB берёт тексты из библиотеки по номеру.
        return await _in_report_pool(
            _render_report, request,
            upload_errors={(form.get("country") or "").strip() or country:
                           {account_label: ["Typed texts cannot be exported to Upload FB; "
                                            "use Publish with the API backend."]}},
        )
    if any(s.get("destination") == "instant_form" for s in slots):
        # ACL-1775: таблица Upload FB формы не умеет - не собирать сайтовую молча.
        return await _in_report_pool(
            _render_report, request,
            upload_errors={(form.get("country") or "").strip() or country:
                           {account_label: ["Instant Forms cannot be exported to Upload FB; use Publish with the API backend."]}},
        )

    if any((s.get("page_id") or "").strip() for s in slots):
        # ACL-1880: Upload FB собирается без выбора Page - выбранную явно не терять молча.
        return await _in_report_pool(
            _render_report, request,
            upload_errors={(form.get("country") or "").strip() or country:
                           {account_label: ["A Facebook Page chosen for a campaign cannot be exported to Upload FB; "
                                            "use Publish, or set the campaign's Page to Automatic."]}},
        )

    # The parser returns the country CODE ("MX"), which the RPA needs — without
    # it the audience Language step was silently skipped. But the template looks
    # errors up by the country NAME it renders the section under ("Mexico"), so
    # keying them by the code meant no error was EVER displayed: a build that
    # failed validation came back as the plain report page with nothing to say
    # why. Key by what the reader's section is keyed by.
    err_key = (form.get("country") or "").strip() or country

    if not country or not account_label:
        return await _in_report_pool(
            _render_report, request,
            upload_errors={"": {"": ["Missing country or account."]}},
        )
    if not slots:
        return await _in_report_pool(
            _render_report, request,
            upload_errors={err_key: {account_label: ["Add at least one campaign slot."]}},
        )

    errors, xlsx_bytes, filename = assemble_from_form_slots(
        country=country,
        account_label=account_label,
        slots=slots,
    )
    if errors:
        return await _in_report_pool(
            _render_report, request,
            upload_errors={err_key: {account_label: errors}},
        )

    return Response(
        content=xlsx_bytes,
        media_type=_MIME_XLSX,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


@app.get("/multilogin-token-status")
async def multilogin_token_status(instance: str = "A") -> JSONResponse:
    """Is the saved automation token alive? (token-first connect, no re-login)

    Checks locally first (MLX automation tokens are JWTs — decode `exp`
    without a network call), then confirms with one light API request.
    Never touches credentials: the token either works or the client falls
    back to the login form.
    """
    import base64 as _b64
    import json as _json
    import time as _time

    import requests as _req

    instance = (instance or "A").strip().upper()
    if instance not in ("A", "B"):
        instance = "A"
    env_key = f"MULTILOGIN_AUTOMATION_TOKEN_{instance}"
    token = (os.environ.get(env_key) or "").strip()
    if not token:
        return JSONResponse({"ok": True, "has_token": False, "alive": False})

    expires_at: str | None = None
    email: str | None = None
    parts = token.split(".")
    if len(parts) == 3:
        try:
            payload_raw = parts[1] + "=" * (-len(parts[1]) % 4)
            payload = _json.loads(_b64.urlsafe_b64decode(payload_raw))
            exp = payload.get("exp")
            email = payload.get("email") or payload.get("sub")
            if isinstance(exp, (int, float)):
                from datetime import datetime, timezone
                expires_at = datetime.fromtimestamp(exp, tz=timezone.utc).isoformat()
                if exp < _time.time() + 60:
                    return JSONResponse({"ok": True, "has_token": True, "alive": False,
                                         "reason": "expired", "expires_at": expires_at})
        except Exception:
            pass  # not a decodable JWT — let the API call decide

    try:
        r = _req.get(
            "https://api.multilogin.com/workspace/folders",
            headers={"Accept": "application/json", "Authorization": f"Bearer {token}"},
            timeout=12,
        )
    except Exception as exc:
        return JSONResponse({"ok": True, "has_token": True, "alive": False,
                             "reason": f"network: {exc}", "expires_at": expires_at})
    from src.fb_api import mlx_session

    if r.status_code == 401:
        mlx_session.mark_refused(instance)  # ACL-3600: the banner and the renewal rule see it
        return JSONResponse({"ok": True, "has_token": True, "alive": False,
                             "reason": "expired", "expires_at": expires_at})
    if r.status_code == 200:
        mlx_session.clear_refused(instance)
    if _web_child.is_web_child():
        email = None  # ACL-3600: it is somebody's Multilogin login, and the connection is shared
    return JSONResponse({"ok": True, "has_token": True, "alive": r.status_code == 200,
                         "expires_at": expires_at, "email": email,
                         # ACL-1441: в каком пространстве выдан токен слота.
                         "workspace": (os.environ.get(f"MULTILOGIN_WORKSPACE_{instance}") or "").strip()})


@app.get("/multilogin-token-expiry")
async def multilogin_token_expiry() -> JSONResponse:
    """ACL-2185: когда истекают сохранённые токены Multilogin (оба слота).

    Только офлайн-разбор `exp` у сохранённого токена — ни одного вызова
    Multilogin. Токен в ответ не попадает: слот, состояние, время истечения.
    Страница рисует по этому плашку за час до срока и после него.
    """
    from src.fb_api import mlx_session
    from src.web import mlx_renewal

    slots = [mlx_renewal.connection_state(inst) for inst in ("A", "B")]
    return JSONResponse({"ok": True, "warn_seconds": int(mlx_session.EXPIRY_WARN_S),
                         "slots": [s for s in slots if s["has_token"]]},
                        headers={"Cache-Control": "no-store"})


@app.post("/multilogin-search")
async def multilogin_search(request: Request) -> JSONResponse:
    """Search ML profiles using saved automation token (no re-login needed).

    Body JSON: {search_text: str, instance?: 'A'|'B'}
    """
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid JSON body"}, status_code=400)

    search_text = (data.get("search_text") or "").strip()
    instance = (data.get("instance") or "A").strip().upper()
    if _web_child.is_web_child() and len(search_text) < 3:
        # The workspace is shared by the team: a search by name, never a list of everybody's profiles.
        return JSONResponse({"ok": False, "error": "Type at least 3 characters of the account name."})
    if instance not in ("A", "B"):
        instance = "A"

    import requests as _req

    env_key = f"MULTILOGIN_AUTOMATION_TOKEN_{instance}"
    token = (os.environ.get(env_key) or "").strip()
    if not token:
        return JSONResponse({"ok": False, "error": f"{env_key} not set — sign in first to save a token"})

    MLX_API = "https://api.multilogin.com"
    H = {"Accept": "application/json", "Content-Type": "application/json",
         "Authorization": f"Bearer {token}"}

    folders: list[dict] = []
    try:
        rf = _req.get(f"{MLX_API}/workspace/folders", headers=H, timeout=15)
        if rf.status_code == 200:
            fd = rf.json().get("data") or {}
            raw = fd.get("folders") if isinstance(fd, dict) else fd
            folders = [
                {"folder_id": f.get("folderID") or f.get("folder_id") or f.get("id") or "",
                 "name": f.get("name") or f.get("folder_name") or ""}
                for f in (raw if isinstance(raw, list) else [])
            ]
    except Exception:
        pass

    # A 401 here means the saved automation token is dead; anything else is
    # Multilogin refusing, and it says why. Both used to arrive as "0 profiles".
    profiles, error = _mlx_search_all(_req, H, search_text)
    if not error:
        from src.fb_api import mlx_session

        mlx_session.clear_refused(instance)  # ACL-3615: the token works, an earlier 401 was not its end
    if error:
        if error.startswith("HTTP 401"):
            return JSONResponse(
                {"ok": False, "error": "The token has expired — sign in again through Connect"}
            )
        # Multilogin отвечает и HTML-страницей ошибки. Вывалить её в подпись
        # под полем — значит показать человеку разметку вместо причины.
        clean = _re.sub(r"<[^>]+>", " ", error)
        clean = _re.sub(r"\s+", " ", clean).strip()
        if len(clean) > 160:
            clean = clean[:160].rstrip() + "…"
        return JSONResponse({"ok": False, "error": f"Multilogin refused the profile list: {clean}"})

    # ACL-1202: the account key (the same rule the overview uses for its
    # suggestion) rides along, so a picker can recognise "this is the one"
    # in a search answer without a second copy of the rule in the page.
    from src.fb_ads_rpa.mlx_profiles import profile_name_key

    for _p in profiles:
        if isinstance(_p, dict):
            _p.setdefault("key", profile_name_key(_p.get("name") or ""))
    return JSONResponse({"ok": True, "profiles": profiles, "folders": folders})


@app.post("/multilogin-start-direct")
async def multilogin_start_direct(request: Request) -> JSONResponse:
    """Disabled — use Campaign Builder → Preview → Publish (with confirmation modal)."""
    return JSONResponse(
        {
            "ok": False,
            "error": "Direct browser restart is disabled. Use Publish in Campaign Builder after confirming the modal.",
        },
        status_code=403,
    )


@app.post("/multilogin-save-token")
async def multilogin_save_token(request: Request) -> JSONResponse:
    """Save a manually pasted token to machine-local configuration.

    Body JSON: {token: str, instance?: 'A'|'B'}
    """
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid JSON"})

    token = (data.get("token") or "").strip()
    instance = (data.get("instance") or "A").strip().upper()
    if instance not in ("A", "B"):
        instance = "A"
    if not token:
        return JSONResponse({"ok": False, "error": "token is required"})

    env_key = f"MULTILOGIN_AUTOMATION_TOKEN_{instance}"
    claim = _slot_claim(token)
    clash = _slot_clash(instance, claim)
    if clash:
        return JSONResponse({"ok": False, "error": clash})
    try:
        update_machine_env(_slot_values(instance, token, claim))
    except Exception as exc:
        return JSONResponse(
            {"ok": False, "error": f"Failed to save machine settings: {exc}"},
            status_code=500,
        )

    return JSONResponse({"ok": True, "instance": instance, "env_key": env_key})


def _slot_work(instance: str) -> tuple[list[str], list[str]]:
    """Работа только этого слота: (что идёт — с именами, аккаунты с оставленным окном).

    Задания и прогрев другого слота выход не держат. Оставленное окно — не причина
    отказа: выход сам его закрывает (`_close_slot_windows`).
    """
    from src.fb_api import mlx_session
    from src.web.publish_jobs import slot_work

    busy, kept = slot_work(instance)
    try:
        from src.web import warm_api

        busy += [f"{label} (profile warm-up)" for label in warm_api.running_labels()
                 if mlx_session.instance_of(label) == instance]
    except Exception:
        pass
    return busy, kept


def _slot_busy_text(busy: list[str]) -> str:
    shown = ", ".join(busy[:5]) + (f" and {len(busy) - 5} more" if len(busy) > 5 else "")
    return f"Still running on this connection: {shown}. Log out when it finishes."


def _close_slot_windows(labels: list[str]) -> str:
    """Закрыть оставленные окна слота тем же путём, что «Close window». Пусто — всё закрыто."""
    from src.web.publish_jobs import close_kept_window

    for label in labels:
        res = close_kept_window(label)
        if not res.get("ok") and res.get("code") != "not_found":
            return f"Could not close the open profile of {label}: {res.get('error') or 'unknown error'}"
    return ""


def _slot_claim(token: str) -> str:
    from src.web import mlx_slots

    return mlx_slots.token_workspace(token)


def _slot_values(instance: str, token: str, claim: str) -> dict:
    """Machine-env values for a pasted token: the id always follows the token.

    The remembered name is kept only when it already belonged to this same
    workspace; otherwise it is stale and is blanked together with the id.
    """
    key_ws, key_id = f"MULTILOGIN_WORKSPACE_{instance}", f"MULTILOGIN_WORKSPACE_ID_{instance}"
    values = {f"MULTILOGIN_AUTOMATION_TOKEN_{instance}": token, key_id: claim}
    if not claim or (os.environ.get(key_id) or "").strip().lower() != claim:
        values[key_ws] = ""
    return values


def _slot_clash(instance: str, workspace: str) -> str:
    """Why this token must not go into `instance`: the other slot already has it.

    The two slots are two different Multilogin accounts by design. The same
    workspace in both is what happened when the KLD login was typed under
    Inhouse — every later publish then went to the wrong account.
    """
    from src.web import mlx_slots

    other = mlx_slots.other_slot_with(workspace, instance)
    if not other:
        return ""
    labels = mlx_instance_labels()
    return (f"This login belongs to the same Multilogin workspace as {labels.get(other, other)}, "
            f"which is already connected. {labels.get(instance, instance)} needs its own account — "
            f"nothing was saved.")


@app.post("/multilogin-slots-repair")
async def multilogin_slots_repair() -> JSONResponse:
    """Fix "both slots are the same workspace" if this machine is in that state.

    The page calls it once on load. Nothing changes when the slots are fine, so
    it is safe to call every time; when it does change something the answer says
    what and why, and the page shows it.
    """
    from src.web import mlx_slots

    try:
        labels = mlx_instance_labels()
        cleared = mlx_slots.repair_plan(labels) if mlx_slots.duplicate(claims_only=True) else []
        work = {s: _slot_work(s) for s in cleared}
        if any(busy for busy, _kept in work.values()) or any(
                _close_slot_windows(kept) for _busy, kept in work.values()):
            return JSONResponse({"ok": True, "repaired": False, "deferred": True,
                                 "message": mlx_slots.deferred_message()},
                                headers={"Cache-Control": "no-store"})
        result = mlx_slots.repair(labels)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"Could not repair Multilogin connections: {exc}"})
    return JSONResponse({"ok": True, **result}, headers={"Cache-Control": "no-store"})


@app.post("/multilogin-logout")
async def multilogin_logout(request: Request) -> JSONResponse:
    """Disconnect one Multilogin slot on this machine. Body: {instance: 'A'|'B'}."""
    from src.web import mlx_slots

    try:
        data = await request.json()
    except Exception:
        data = {}
    instance = str((data or {}).get("instance") or "").strip().upper()
    if instance not in ("A", "B"):
        return JSONResponse({"ok": False, "error": "Say which Multilogin account to log out of."},
                            status_code=400)
    # Только работа этого слота; окна, оставленные открытыми, выход закрывает сам.
    busy, kept = _slot_work(instance)
    if busy:
        return JSONResponse({"ok": False, "error": _slot_busy_text(busy)}, status_code=409)
    failed = await asyncio.to_thread(_close_slot_windows, kept)
    if failed:
        return JSONResponse({"ok": False, "error": failed}, status_code=409)
    try:
        mlx_slots.disconnect(instance)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"Could not change this machine's settings: {exc}"},
                            status_code=500)
    return JSONResponse({"ok": True, "instance": instance})


def _hide_typed(signed, email: str, password: str) -> None:
    """ACL-3600: Multilogin's error texts may repeat what was sent; never pass that on."""
    import hashlib

    # ACL-3615: a few characters are no Multilogin password, and masking them would mangle ordinary words.
    typed = [v for v in (email, password if len(password) >= 6 else "",
                         hashlib.md5(password.encode("utf-8")).hexdigest()) if v]
    for field in ("error", "token_error"):
        text = str(getattr(signed, field, "") or "")
        for value in typed:
            text = re.sub(re.escape(value), "***", text, flags=re.IGNORECASE)
        setattr(signed, field, text)


def _log_renewal(instance: str, role: str) -> None:
    from datetime import datetime, timezone

    from src.web import mlx_slots

    logging.getLogger(__name__).warning(
        "Multilogin connection %s (workspace %s) renewed on the Web by %s (%s) at %s",
        mlx_instance_labels().get(instance, instance), mlx_slots.workspace_name(instance) or "?",
        _web_child.web_user(), role, datetime.now(timezone.utc).isoformat(timespec="seconds"))


def _multilogin_renewal(email, password, instance, role, sign_in, requests_module) -> JSONResponse:
    """ACL-3600: a buyer or team lead renews the shared sign-in of one slot.

    The workspace is the saved one, whatever the page sent; only the token changes. No folders,
    profiles or workspace list in the answer.
    """
    from config.paths import SharedEnvRefused
    from src.web import mlx_renewal, mlx_signin_limit

    def refused(reason: str) -> JSONResponse:
        return JSONResponse({"ok": False, "error": reason})

    reason = mlx_renewal.why_not(instance)
    if reason:
        return refused(reason)
    signed = mlx_signin_limit.guarded(email, lambda: sign_in(
        email, password, only_workspace=mlx_renewal.saved_workspace(instance), requests_module=requests_module))
    _hide_typed(signed, email, password)
    if not signed.ok:
        return refused(signed.error)
    if signed.other_workspace:
        return refused(mlx_renewal.other_workspace(instance))
    if signed.unconfirmed:
        return refused(mlx_renewal.UNCONFIRMED)
    token = signed.automation_token
    if not token:
        return refused(f"{signed.token_error} Nothing was changed.")
    try:
        update_machine_env({f"MULTILOGIN_AUTOMATION_TOKEN_{instance}": token},
                           only_if=lambda now: mlx_renewal.why_not_save(instance, token, now)
                           or mlx_renewal.keeps_saved(instance, token, now))
    except SharedEnvRefused as exc:
        return refused(str(exc))
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"Signed in, but failed to save machine settings: {exc}"},
                            status_code=500)
    _log_renewal(instance, role)
    return JSONResponse({"ok": True, "instance": instance, "token_saved": True, "token_error": "",
                         "workspace": os.environ.get(f"MULTILOGIN_WORKSPACE_{instance}") or "",
                         "workspace_role": "", "workspaces": [], "folders": [], "profiles": []})


@app.post("/multilogin-signin")
async def multilogin_signin(request: Request) -> JSONResponse:
    """Sign in to Multilogin, return folders + profiles list.

    Body JSON: {email, password, save_token?: bool, instance?, workspace_id?}
    Credentials are used for a single sign-in and never persisted.
    ACL-1441: when the login has several workspaces with automation and none
    is chosen or remembered, answers {choose_workspace: true, workspaces} and
    the page re-sends with workspace_id.
    If save_token is true, updates the token in machine-local settings.

    ACL-3600: on the Web a buyer or team lead only renews, see `_multilogin_renewal`.
    """
    try:
        data = await request.json()
    except Exception:
        data = None
    if not isinstance(data, dict):
        return JSONResponse({"ok": False, "error": "Invalid JSON body"}, status_code=400)

    email = str(data.get("email") or "").strip()
    password = str(data.get("password") or "").strip()
    save_token = bool(data.get("save_token", True))
    instance = (data.get("instance") or "A").strip().upper()
    if instance not in ("A", "B"):
        instance = "A"

    if not email or not password:
        return JSONResponse({"ok": False, "error": "email and password are required"}, status_code=400)

    import requests as _req

    from src.web.multilogin_auth import MLX_API, sign_in

    role = _web_role(request)
    try:
        if role not in ("", "admin"):
            return _multilogin_renewal(email, password, instance, role, sign_in, _req)
    except Exception as exc:
        # Nothing of the exception text: it could carry what was typed.
        logging.getLogger(__name__).error("Multilogin renewal failed: %s", type(exc).__name__)
        return JSONResponse({"ok": False, "error": "Sign-in failed. Nothing was changed - try again."},
                            status_code=500)

    # Вход живёт одним местом на дешборд и мастер установки (ACL-1303):
    # мастер работает до того, как дешборд существует, а две копии одного
    # входа однажды разъедутся — починят одну и забудут вторую.
    #
    # ACL-1441: токен выдаётся в выбранном рабочем пространстве. Слот помнит
    # своё (имя и id в машинном .env) — повторное подключение не спрашивает.
    # Пространств с автоматизацией несколько и ни одно не названо — ответ
    # `choose_workspace`, ничего не сохраняется, страница присылает выбор.
    ws_key, ws_id_key = f"MULTILOGIN_WORKSPACE_{instance}", f"MULTILOGIN_WORKSPACE_ID_{instance}"
    workspace_id = str(data.get("workspace_id") or "").strip()
    remembered = (os.environ.get(ws_id_key) or os.environ.get(ws_key) or "").strip()
    from config.paths import SharedEnvRefused
    from src.web import mlx_renewal, mlx_signin_limit

    signed = mlx_signin_limit.guarded(email, lambda: sign_in(
        email, password, workspace_id=workspace_id, remembered_workspace=remembered, requests_module=_req))
    _hide_typed(signed, email, password)
    password = ""
    if not signed.ok:
        return JSONResponse({"ok": False, "error": signed.error})
    workspaces = [{"workspace_id": w["workspace_id"], "name": w["name"], "role": w["role"],
                   "automation": w.get("automation")} for w in signed.workspaces]
    if signed.needs_choice:
        return JSONResponse({
            "ok": True, "instance": instance, "choose_workspace": True,
            "token_saved": False, "token_error": signed.token_error,
            "workspaces": workspaces,
        })
    bearer = signed.bearer
    auto_token = signed.automation_token
    token_error = signed.token_error
    H = {"Accept": "application/json", "Content-Type": "application/json"}

    working_token = auto_token or bearer

    # Step 3 — save token outside the checkout. Never claim success when the
    # token works for this request but could not be persisted for next launch.
    env_key = f"MULTILOGIN_AUTOMATION_TOKEN_{instance}"
    if save_token and auto_token:
        clash = _slot_clash(instance, signed.workspace_id or _slot_claim(auto_token))
        if clash:
            return JSONResponse({"ok": False, "error": clash})
        values = _slot_values(instance, auto_token, _slot_claim(auto_token))
        if signed.workspace_id:
            values.update({ws_key: signed.workspace_name, ws_id_key: signed.workspace_id})
        kept = mlx_renewal.keeps_saved(instance, auto_token, os.environ)
        if kept:
            return JSONResponse({"ok": False, "error": kept})
        try:
            if role:   # Web: the same question again on the shared file, under its lock
                update_machine_env(values, only_if=lambda now: mlx_renewal.keeps_saved(instance, auto_token, now))
            else:
                update_machine_env(values)
        except SharedEnvRefused as exc:
            return JSONResponse({"ok": False, "error": str(exc)})
        except Exception as exc:
            return JSONResponse(
                {
                    "ok": False,
                    "error": f"Signed in, but failed to save machine settings: {exc}",
                },
                status_code=500,
            )
        if role:
            _log_renewal(instance, role)

    auth_h2 = {**H, "Authorization": f"Bearer {working_token}"}

    # Step 4 — list folders
    folders: list[dict] = []
    try:
        rf = _req.get(f"{MLX_API}/workspace/folders", headers=auth_h2, timeout=20)
        if rf.status_code == 200:
            fd = rf.json().get("data") or {}
            raw = fd.get("folders") if isinstance(fd, dict) else fd
            folders = [
                {"folder_id": f.get("folderID") or f.get("folder_id") or f.get("id") or "",
                 "name": f.get("name") or f.get("folder_name") or ""}
                for f in (raw if isinstance(raw, list) else [])
            ]
    except Exception:
        pass

    # Step 5 — list profiles.
    #
    # One request, paged. The three fallbacks that used to live here were built
    # around a mystery — "sub-accounts may need a search term", "some MLX
    # versions" — and none of them was the answer: every attempt asked for 200
    # profiles, and Multilogin refuses anything over 100 with a flat
    # "limit invalid". So all three failed identically, for the same reason, and
    # the panel reported "No profiles found" for workspaces that were full.
    profiles, profiles_error = _mlx_search_all(_req, auth_h2, "")
    profile_debug: list[str] = []
    if profiles_error:
        profile_debug.append(f"search -> {profiles_error}")

    return JSONResponse({
        "ok": True,
        "instance": instance,
        "token_saved": save_token and bool(auto_token),
        # Why there is no token, in the account's own words. Without this the
        # page could only say "not saved", which reads as a detail rather than
        # as the reason the next Publish will fail.
        "token_error": token_error if (save_token and not auto_token) else "",
        "workspace": signed.workspace_name,
        "workspace_role": signed.workspace_role,
        # С выбранным не вышло — список остаётся, чтобы выбрать другое.
        "workspaces": workspaces if not auto_token else [],
        "folders": folders,
        "profiles": profiles,
        "debug": profile_debug,
    })

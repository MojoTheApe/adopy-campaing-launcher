"""Invented account maps for the Home tests: the real `_build_account_map_view` over made-up accounts."""
from __future__ import annotations

from datetime import date, timedelta

def iso(days_ago: int) -> str:
    return (date.today() - timedelta(days=days_ago)).isoformat() + "T10:00:00"


def build_amap(web, links, monkeypatch, spec: dict[str, list[tuple]], status_extra: dict | None = None):
    """spec: {страна: [(аккаунт, спенд|None, статус, текст статуса, дней назад, in_workbook)]} → amap-представление."""
    statuses, report_countries, not_in_book = {}, [], set()
    for country, accounts in spec.items():
        links.add_value("country", country)
        rows = []
        for acc, spend, status, text, ago, *rest in accounts:
            links.link(acc, "country", country)
            if rest and rest[0] is False:
                not_in_book.add(acc)
            if status:
                statuses[acc] = {"status": status, "status_text": text, "at": iso(ago),
                                 "at_short": "", "stale": "", "tried_at": "", "tried_error": ""}
                if status in ("restricted", "disabled", "review", "blocked"):
                    # ACL-2649: a heavy status is a fact only while fresh. The fixture keeps "red, read before
                    # the last failed read": a fresh API read stamped today, marked as not refreshed.
                    statuses[acc].update({"at": iso(0), "source": "api", "stale": "1" if ago else ""})
            if acc in not_in_book:
                continue  # книга аккаунт не знает — в её строках его нет
            rows.append({"account_label": acc, "account_excel": {
                "has_data": spend is not None, "spend": spend, "leads": 12 if spend else 0,
                "deposits": 1 if spend and spend > 100 else 0, "cpl": 4.0, "cpa": 40.0, "cr": 8.0}})
        report_countries.append({"country": country, "account_rows": rows,
                                 "my_spend": sum(a[1] or 0 for a in accounts),
                                 # книжные тоталы страны: из них _amap_totals строит «Total · all countries»
                                 "my_totals": {"spend": sum(a[1] or 0 for a in accounts), "leads": 12 * len(accounts), "deposits": len(accounts)}})
    for acc, extra in (status_extra or {}).items():
        statuses[acc] = {**statuses.get(acc, {}), **extra}
    monkeypatch.setattr(web, "_account_status", lambda a: statuses.get(a, {}))
    monkeypatch.setattr(web, "_workbook_has_account", lambda df, country, label: label not in not_in_book)
    return web._build_account_map_view({"countries": report_countries})

"""ACL-3164 (T3, D4, §7a.6): with no Logged-as and no MY_CM_NAME the morning report has no fixed person.

Section 1 reads "My accounts vs Team" and highlights nobody; the GSheet rows are asked for with no CM
filter, so sections 6-9 list every CM's accounts (accepted, stated in the changelog).
"""
from __future__ import annotations

import pandas as pd
import pytest

from src.analysis_agent import morning_markdown, morning_report, morning_service

DF = pd.DataFrame([
    {"Country Final": "Mexico", "CM": "Alex Alpha", "# FTDs": 3, "# Leads": 10, "$ Spend": 100.0, "$ Net": 0.0},
    {"Country Final": "Mexico", "CM": "Blake Bravo", "# FTDs": 1, "# Leads": 4, "$ Spend": 50.0, "$ Net": 0.0},
    {"Country Final": "Mexico", "CM": "", "# FTDs": 0, "# Leads": 1, "$ Spend": 5.0, "$ Net": 0.0},
])


def test_resolve_falls_back_to_empty(monkeypatch):
    monkeypatch.delenv("MY_CM_NAME", raising=False)
    assert morning_service._resolve_my_cm(None) == ""
    monkeypatch.setenv("MY_CM_NAME", "Blake Bravo")
    assert morning_service._resolve_my_cm(None) == "Blake Bravo"
    assert morning_service._resolve_my_cm("Alex Alpha") == "Alex Alpha"


def test_build_morning_report_defaults_to_no_person():
    import inspect

    assert inspect.signature(morning_report.build_morning_report).parameters["my_cm"].default == ""


def test_no_row_is_highlighted_without_a_person():
    rows = morning_report.build_cm_comparison(DF, "Mexico", "")
    assert rows and not any(r["is_me"] for r in rows)  # not even the row with an empty CM
    mine = morning_report.build_cm_comparison(DF, "Mexico", "blake bravo")
    assert [r["cm"] for r in mine if r["is_me"]] == ["Blake Bravo"]


@pytest.mark.parametrize("my_cm, title", [("", "### 1. My accounts vs Team"), ("Alex Alpha", "### 1. Alex Alpha vs Team")])
def test_section_one_title(my_cm, title):
    text = morning_markdown._render_cm_comparison(morning_report.build_cm_comparison(DF, "Mexico", my_cm), my_cm)
    assert text.splitlines()[0] == title


def test_gsheet_rows_are_asked_for_without_a_cm_filter(monkeypatch):
    """§7a.6: ``my_cm=""`` reaches ``fetch_account_rows``, which then returns every CM's accounts."""
    monkeypatch.delenv("MY_CM_NAME", raising=False)
    asked = []
    monkeypatch.setattr(morning_service, "fetch_account_rows", lambda my_cm=None: asked.append(my_cm) or [])
    monkeypatch.setattr(morning_service, "_fallback_accounts_from_csv", lambda cm: [])

    def stop(*args, **kwargs):
        raise LookupError(kwargs.get("my_cm"))

    monkeypatch.setattr(morning_service, "build_morning_report", stop)
    with pytest.raises(LookupError) as raised:
        morning_service.load_morning_report(my_cm=None, enriched_df=DF)
    assert asked and asked[0] == "" and raised.value.args[0] == ""


def test_the_header_says_the_cm_is_not_set():
    md = morning_markdown.render_morning_report_md({"date": "2026-12-12", "my_cm": "", "countries": []})
    assert "- **CM:** not set" in md


@pytest.mark.parametrize("my_cm, env, warned", [(None, None, True), ("  ", None, True),
                                                 ("Alex Alpha", None, False), (None, "Blake Bravo", False)])
def test_the_not_set_warning_appears_only_without_a_cm(monkeypatch, my_cm, env, warned):
    """Review T2: the changelog promises this warning when no CM is set, and only then."""
    if env is None:
        monkeypatch.delenv("MY_CM_NAME", raising=False)
    else:
        monkeypatch.setenv("MY_CM_NAME", env)
    monkeypatch.setattr(morning_service, "build_morning_report", lambda *a, **k: {"countries": []})
    _report, _df, warnings = morning_service.load_morning_report(my_cm=my_cm, enriched_df=DF, skip_gsheet=True)
    hits = [w for w in warnings if w.startswith("Your CM name is not set")]
    assert len(hits) == (1 if warned else 0)

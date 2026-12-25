"""ACL-3528: свои цели на страницах страны (в Web — только вошедшего) и полные имена креативов в Trend."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_acl1799_workbench_browser import PANEL, _html, browser  # noqa: E402,F401

from src.analysis_agent import metric_columns  # noqa: E402
from src.web import app as web, goals, web_child  # noqa: E402

MANAGE = "#view-country-saudi-arabia-manage"


def _goal(ftd, cpa):
    return {"country": "Saudi Arabia", "code": "SA", "market": "GCC", "ftd": ftd, "cpa": cpa, "cr": None, "leads_per_day": None}


@pytest.fixture
def web_page(browser, monkeypatch):  # noqa: F811
    """Страница Web: в самом отчёте лежит чужая цель (CPA 120), /goals отвечает тем, что в state."""
    monkeypatch.setitem(web.templates.env.globals, "web_storage_ns", lambda: "test")
    html = _html()
    state = {"status": 200, "body": {"ok": True, "actor": "me@x.test", "cm": "me@x.test", "goals": [_goal(7, 1250)]}, "urls": []}
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    p = ctx.new_page()
    errors: list[str] = []
    p.on("pageerror", lambda e: errors.append(str(e)))

    def route(r):
        if r.request.resource_type == "document":
            r.fulfill(content_type="text/html", body=html)
        elif re.search(r"/goals(\?|$)", r.request.url):
            state["urls"].append(r.request.url)
            r.fulfill(status=state["status"], json=state["body"])
        else:
            r.fulfill(json={"files": [], "texts": [], "rows": [], "profiles": [], "waiting": False})

    p.route("**/*", route)
    p.goto("http://acl.test/#country-saudi-arabia-workbench")
    yield p, state
    assert not errors, errors
    ctx.close()


def _wait_goal(p, text):
    p.wait_for_function("([s, t]) => document.querySelector(s).textContent.includes(t)", arg=[f"{PANEL} [data-ref='goal']", text])


def _reload_goals(p):
    p.evaluate("document.dispatchEvent(new CustomEvent('acl:viewchange', { detail: {} }))")


def test_web_country_pages_show_the_signed_in_persons_goals(web_page):
    p, state = web_page
    _wait_goal(p, "7 FTDs")
    cell = p.locator(f"{PANEL} [data-ref='goal']").inner_text()
    assert "CPA ≤ $1,250" in cell and "$120" not in cell, cell
    slot = p.locator(f"{MANAGE} .goals-country-slot").text_content()
    assert "goal ≤ $1,250" in slot and "My Goals" not in slot, slot
    assert state["urls"] and not any(re.search(r"cm=[^&]", u) for u in state["urls"]), "страница спросила цели по имени"


def test_web_never_shows_goals_of_another_person(web_page):
    p, state = web_page
    _wait_goal(p, "7 FTDs")
    state["body"] = {"ok": True, "actor": "me@x.test", "cm": "other@x.test", "goals": [_goal(99, 5)]}
    _reload_goals(p)
    _wait_goal(p, "unavailable")
    assert "99" not in p.locator(f"{PANEL} [data-ref='goal']").inner_text()
    assert "/ 99" not in p.locator(f"{MANAGE} .goals-country-slot").text_content()


@pytest.mark.parametrize("status", [401, 403, 503])
def test_web_drops_the_goals_when_access_is_gone(web_page, status):
    p, state = web_page
    _wait_goal(p, "7 FTDs")
    state.update(status=status, body={"ok": False, "error": "no"})
    _reload_goals(p)
    _wait_goal(p, "unavailable")
    assert "1,250" not in p.locator(f"{MANAGE} .goals-country-slot").text_content()


def test_web_country_without_a_goal_says_so_quietly(web_page):
    p, state = web_page
    _wait_goal(p, "7 FTDs")
    state["body"] = {**state["body"], "goals": []}
    _reload_goals(p)
    _wait_goal(p, "No goal set")


def test_the_reusable_web_report_still_carries_no_goals(monkeypatch, tmp_path):
    monkeypatch.setattr(goals, "get_local_config_dir", lambda: str(tmp_path))
    goals.save("Kai Kilo", [_goal(7, 1250)])
    report = {"my_cm": "Kai Kilo", "countries": [{"country": "Saudi Arabia", "my_totals": {"spend": 5.0}}]}
    assert web._workbench_goals(web._build_goals_view(report))["saudi arabia"]["cpa"] == 1250
    monkeypatch.setattr(web_child, "is_web_child", lambda: True)
    view = web._build_goals_view(report)
    assert view["rows"] == [] and view["cm"] == "" and web._workbench_goals(view) == {}
    assert "1250" not in json.dumps(view)


def test_trend_rows_carry_the_whole_creative_name():
    from src.analysis_agent import morning_report

    name = "news_anchor_2026_with_a_really_long_title_that_never_ends_v3.mp4"
    df = pd.DataFrame([["Colombia", "2026-06-08", "Alpha", "All", "FX", name, 2, 20, 100.0]], columns=[
        "Country Final", "Date", "Offer", "Device", "Interest", "Creative", "# FTDs", "# Leads", "$ Spend"])
    trend = morning_report.build_trend(df, "Colombia", 7)
    rows = trend["trending_up"] + trend["stable"] + trend["trending_down"]
    assert [r["creative"] for r in rows] == [name]
    assert morning_report._creative_matches_trend_row(name[:40], name), "старые обрезанные строки тоже находят полное имя"


def test_counts_have_the_same_thousands_separator_as_money():
    assert metric_columns.fmt_count(1234) == "1,234" and metric_columns.fmt_count(None) == "0"

"""ACL-3528: сравнение периодов читается на экране (значения не слипаются, строка не рвётся), цели согласны с числами."""
from __future__ import annotations

import re
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_acl1799_workbench_browser import browser  # noqa: E402,F401
from test_acl1799_country_workbench import fixture_df  # noqa: E402
from test_acl110_missing_rows import metrics, workbench_fixture  # noqa: E402

from src.analysis_agent import country_workbench as cw  # noqa: E402
from src.analysis_agent.morning_report import build_trend  # noqa: E402
from src.web import app as web  # noqa: E402

NAME = "news_anchor_2026_with_a_really_long_title_that_never_ends_v3.mp4"


def _trend(scale):
    return build_trend(pd.DataFrame([["Costa Rica", d, "Aramco Form", "Android", "Investors_Interests_2026", NAME, 2 * scale, 200 * scale, 33000.0 * scale]
                                     for d in ("2026-10-08", "2026-10-14")], columns=[
        "Country Final", "Date", "Offer", "Device", "Interest", "Creative", "# FTDs", "# Leads", "$ Spend"]), "Costa Rica", 7)


def _render(*, compare=True, date_from="2026-10-08", date_to="2026-10-14", dates=None, goal=None, mine=None):
    report, amap, cmp_, _ = workbench_fixture()
    report["trend_days"] = 7
    now, was = report["countries"][0], cmp_._report["countries"][0]
    now["trend"], was["trend"] = _trend(3), _trend(1)
    if mine:
        now["cm_comparison"] = [{**now["cm_comparison"][0], **mine}]
    for country, k in ((now, 200), (was, 170)):          # шестизначные суммы, как у большой страны за месяц
        frame = fixture_df().assign(**{"Country Final": "Costa Rica"})
        frame[["$ Spend", "# Leads", "# FTDs"]] *= k
        country["workbench"] = cw.build_country_workbench(frame, "Costa Rica", "Eva")
    if dates is not None:
        amap["dates"] = dates
    return web.templates.env.get_template("report.html").render(
        request=MagicMock(), report=report, mlx_labels={}, warnings=[], built_at="2026-10-23", upload_errors={},
        account_map=amap, account_preflight={}, account_preflight_json={}, ref_options={}, ref_options_json={},
        account_alias_map_json={}, draft_status={}, period={"date_from": date_from, "date_to": date_to, "span": ""},
        goals={"rows": [goal] if goal else [], "target": 0, "deposits": 0, "pct": None, "cm": "", "team_lead": False},
        compare=cmp_ if compare else None, compare_note="", compare_pick={}, home_kpis=web._home_kpis(report),
        sidebar_countries=web._sidebar_countries(report, amap))


def _open(browser, html, view, width=1280, theme="dark"):  # noqa: F811
    ctx = browser.new_context(viewport={"width": width, "height": 900}, color_scheme=theme)
    p = ctx.new_page()
    p.route("**/*", lambda r: r.fulfill(content_type="text/html", body=html) if r.request.resource_type == "document"
            else r.fulfill(json={"files": [], "texts": [], "rows": [], "profiles": [], "waiting": False}))
    p.goto("http://acl.test/#country-costa-rica-" + view)
    p.wait_for_selector(f".view-panel.active #view-country-costa-rica-{view}, #view-country-costa-rica-{view}.active")
    return p


@pytest.mark.parametrize("width", [1280, 1885])
def test_earlier_values_and_changes_never_run_together(browser, width):  # noqa: F811
    p = _open(browser, _render(), "trend", width)
    cells = p.evaluate("""() => [...document.querySelectorAll('.view-panel.active td.num.two small.cmp')].map(e => {
      const a = e.querySelector('.cmp-prev').getBoundingClientRect(), d = e.querySelector('.cmp-delta');
      const b = d.getBoundingClientRect();
      return { gap: b.left - a.right, sameLine: Math.abs(a.top - b.top) < 2 && b.height < 22, dot: getComputedStyle(d, '::before').content }; })""")
    assert len(cells) >= 12, cells
    assert all(c["gap"] >= 4 and c["sameLine"] and "·" in c["dot"] for c in cells), cells
    # Workbench: одно значение со своим прошлым и изменением — одна строка.
    p.goto("about:blank")
    p.goto("http://acl.test/#country-costa-rica-workbench")
    p.wait_for_selector("#view-country-costa-rica-workbench.active .cw-kpis.cw-compare")
    lines = p.evaluate("""() => [...document.querySelectorAll('.cw-panel.active .cw-kpi')].flatMap(t =>
      [...t.querySelectorAll('.cw-kpi-you, .cw-kpi-peer > span')].map(e => {
        const r = document.createRange(); r.selectNodeContents(e);
        const mids = [...r.getClientRects()].filter(q => q.width).map(q => q.bottom), box = r.getBoundingClientRect();
        return { text: e.textContent, spread: Math.max(...mids) - Math.min(...mids), out: box.right - t.getBoundingClientRect().right }; }))""")
    text = " | ".join(x["text"] for x in lines)
    assert re.search(r"Your spend \$\d{3},\d{3} · was \$\d{2,3},\d{3} · \+", text), text
    assert "Others’ spend $" in text, text
    assert all(x["spread"] < 12 and x["out"] <= 0 for x in lines), lines
    p.context.close()


def _slot(browser, **kw):  # noqa: F811
    p = _open(browser, _render(compare=False, **kw), "manage")
    boxes = p.evaluate("""() => Object.fromEntries([...document.querySelectorAll('.view-panel.active .gcs-metric-box')].map(b =>
      [b.querySelector('.gcs-metric-label').textContent, b.textContent]))""")
    p.context.close()
    return boxes


DATES = [f"2026-10-{d:02d}" for d in range(5, 15)]


@pytest.mark.parametrize("date_from,date_to,dates,expected", [
    ("2026-10-08", "2026-10-14", DATES, "10.0"),   # 70 лидов / 7 дней
    ("", "", DATES, "7.0"),                        # Maximum: все 10 дней статистики
    ("2026-10-10", "", DATES, "14.0"),             # от даты до последнего дня
    ("", "2026-10-06", DATES, "35.0"),             # с первого дня до даты
    ("", "", [], "—"),                             # дни неизвестны
])
def test_leads_per_day_use_the_days_with_statistics(browser, date_from, date_to, dates, expected):  # noqa: F811
    goal = {"country": "Costa Rica", "code": "CR", "ftd": 1200, "cpa": None, "cr": None, "leads_per_day": 9}
    boxes = _slot(browser, date_from=date_from, date_to=date_to, dates=dates, goal=goal, mine=metrics(700, leads=70, deposits=960))
    value = boxes["L/Day"].removeprefix("L/Day").split("goal")[0]
    assert value.strip("✓✗") == expected, boxes
    assert ("✓" in value or "✗" in value) == (expected != "—"), boxes
    # 960 из 1200 — 80 %, но цель ещё не достигнута: галочки нет.
    assert "960 / 1,200✗" in boxes["FTDs"] and "goal 1,200 total" in boxes["FTDs"], boxes


@pytest.mark.parametrize("spend,mark", [(1853.0, "✓"), (1861.0, "✗")])
def test_the_goal_mark_agrees_with_the_numbers_on_screen(browser, spend, mark):  # noqa: F811
    goal = {"country": "Costa Rica", "code": "CR", "ftd": 10, "cpa": 185.2, "cr": 4.5, "leads_per_day": None}
    boxes = _slot(browser, goal=goal, mine=metrics(spend, leads=224, deposits=10))
    shown = "$186" if mark == "✓" else "$187"
    assert boxes["CPA"].startswith("CPA" + shown + mark) and "≤ $186" in boxes["CPA"], boxes
    assert boxes["CR"].startswith("CR4.5%✓"), boxes            # 10 / 224 = 4.46 %, на экране 4.5 %

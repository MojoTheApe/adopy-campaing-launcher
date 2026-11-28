# -*- coding: utf-8 -*-
"""ACL-2672: билдер страны строится при первом открытии, черновики не стираются.

Страница рендерится настоящим шаблоном на данных-образцах; сеть и браузер здесь не
нужны (браузерная часть — test_acl2672_lazy_builder_browser.py). Проверяется:
у страны без черновиков на странице нет форм, у страны с черновиками форма есть сразу,
тело, которое отдаёт /builder-panel, — тот же блок, что стоит на странице, а размер
страницы и число узлов при загрузке падают минимум вдвое.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from src.web import app as web  # noqa: E402
from src.web import builder_drafts as bd  # noqa: E402


@pytest.fixture(autouse=True)
def _local_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    return tmp_path


def _report(names, accounts_each):
    from test_web_drill import _MOCK_REPORT

    base = _MOCK_REPORT["countries"][0]
    countries = [
        {**base, "country": n, "close_recs": {},
         "open_recs": {f"KLD_{n[:3]}_{i}": [] for i in range(accounts_each)}}
        for n in names
    ]
    return {**_MOCK_REPORT, "countries": countries}


def _render(report, *, lazy, eager=()):
    from test_web_drill import _render_html

    g = web.templates.env.globals
    saved = {k: g.get(k, KeyError) for k in ("lazy_builders", "eager_builder_ids")}
    g["lazy_builders"] = lazy
    g["eager_builder_ids"] = list(eager)
    try:
        return _render_html(report)
    finally:
        for k, v in saved.items():
            if v is KeyError:
                g.pop(k, None)
            else:
                g[k] = v


class _Count(HTMLParser):
    def __init__(self):
        super().__init__()
        self.n = 0

    def handle_starttag(self, tag, attrs):
        self.n += 1


def _nodes(html):
    c = _Count()
    c.feed(html)
    return c.n


def _forms(html):
    return re.findall(r'<form class="open-account-form"', html)


def _stub_rows(html):
    return re.findall(r'class="cb-acc-row cb-acc-lazy" data-acc-label="([^"]*)"', html)


# ── страница ─────────────────────────────────────────────────────────────

def test_a_country_that_was_not_opened_has_no_builder_forms_on_the_page():
    html = _render(_report(["Mexico", "Chile"], 3), lazy=True)
    assert _forms(html) == [], "форма билдера попала на страницу до открытия страны"
    assert html.count("data-lazy-builder=") == 2
    # Аккаунты страны остаются видны списками и деревом: у них есть строки без форм.
    assert sorted(_stub_rows(html)) == sorted(
        [f"KLD_Mex_{i}" for i in range(3)] + [f"KLD_Chi_{i}" for i in range(3)])


def test_a_country_with_saved_drafts_is_built_right_away():
    html = _render(_report(["Mexico", "Chile"], 2), lazy=True, eager=["chile"])
    assert len(_forms(html)) == 2, "у страны с черновиками форм нет — её кампании не увидит ни дерево, ни Publish all"
    assert html.count("data-lazy-builder=") == 1
    assert 'id="manage-builder-chile"' in html
    chile = html[html.index('id="manage-builder-chile"'):]
    assert "data-lazy-builder" not in chile[: chile.index(">")]


def test_without_the_flag_the_page_is_what_it_always_was():
    html = _render(_report(["Mexico"], 2), lazy=False)
    assert len(_forms(html)) == 2 and "data-lazy-builder=" not in html and not _stub_rows(html)


def test_a_page_with_no_countries_renders():
    html = _render(_report([], 0), lazy=True)
    assert _forms(html) == [] and "data-lazy-builder=" not in html


def test_a_country_with_no_accounts_says_what_to_do_and_is_not_lazy():
    rep = _report(["Mexico"], 0)
    html = _render(rep, lazy=True)
    assert "No accounts connected to Mexico yet" in html
    assert "data-lazy-builder=" not in html


# ── тело, которое приходит с сервера ─────────────────────────────────────

def _inline_body(html, cid):
    head = html.index('id="manage-builder-%s"' % cid)
    start = html.index("</summary>", head) + len("</summary>")
    end = html.index("</details>", start)
    return html[start:end]


def _norm(s):
    return re.sub(r"\s+", " ", s).strip()


def test_the_fragment_is_the_block_the_page_renders_inline():
    rep = _report(["Mexico", "Chile"], 2)
    eager = _render(rep, lazy=False)
    chile = next(c for c in rep["countries"] if c["country"] == "Chile")
    fragment = web._render_builder_panel(chile, report=rep, compare=None, account_preflight={}, draft_status={})
    assert _norm(fragment) == _norm(_inline_body(eager, "chile")), "шаблон страницы и /builder-panel разошлись"
    assert len(_forms(fragment)) == 2


def test_the_fragment_of_a_country_without_accounts_is_the_empty_hint():
    rep = _report(["Mexico"], 0)
    fragment = web._render_builder_panel(rep["countries"][0], report=rep, compare=None,
                                         account_preflight={}, draft_status={})
    assert "No accounts connected to Mexico yet" in fragment and not _forms(fragment)


def _serve(monkeypatch, rep):
    monkeypatch.setattr(web, "get_cached_report", lambda: (rep, None, []))
    monkeypatch.setattr(web, "resolve_period", lambda df, a, b, c: (a, b))
    monkeypatch.setattr(web, "report_for_period", lambda r, df, a, b: r)
    monkeypatch.setattr(web, "_add_linked_accounts_to_builder", lambda r: None)
    monkeypatch.setattr(web, "_drop_other_buyers_builder_rows", lambda r: None)
    monkeypatch.setattr(web, "_build_account_preflight", lambda labels: {})
    monkeypatch.setattr(web, "_load_draft_status", lambda: {})


def _call(**q):
    r = asyncio.run(web.builder_panel_fragment(MagicMock(), **q))
    return r.status_code, r.body.decode("utf-8")


def test_the_endpoint_returns_one_countrys_forms(monkeypatch):
    rep = _report(["Mexico", "Chile"], 2)
    _serve(monkeypatch, rep)
    status, body = _call(country="chile")
    assert status == 200 and len(_forms(body)) == 2 and "KLD_Chi_0" in body and "KLD_Mex_0" not in body


def test_the_endpoint_says_so_for_a_country_that_is_not_in_the_report(monkeypatch):
    _serve(monkeypatch, _report(["Mexico"], 1))
    status, body = _call(country="atlantis")
    assert status == 404 and "not in the report" in body


def test_the_endpoint_survives_an_unreadable_workbook(monkeypatch):
    def boom():
        raise FileNotFoundError("no workbook")
    monkeypatch.setattr(web, "get_cached_report", boom)
    status, body = _call(country="chile")
    assert status == 503 and "Could not read" in body


# ── какие страны строятся сразу ──────────────────────────────────────────

def _keep(forms):
    return {"v": 4, "forms": forms, "removed": {}}


def test_countries_with_saved_campaigns_are_the_eager_ones():
    camp = {"id": "c1", "fields": {}, "touched": 5}
    bd.save("keep", 1000, _keep({
        "chile|KLD_Chi_0": {"touched": 5, "campaigns": [camp], "tracking": ""},
        "peru|KLD_Per_0": {"touched": 5, "campaigns": [], "tracking": ""},   # форма без кампаний
    }))
    assert web._eager_builder_ids() == ["chile"]


def test_no_saved_drafts_means_nothing_is_eager():
    assert web._eager_builder_ids() == []


# ── вес страницы ─────────────────────────────────────────────────────────

def test_page_size_and_node_count_at_load_drop_by_at_least_half(capsys):
    """Одни и те же данные, до и после: 12 стран × 40 аккаунтов, черновиков нет."""
    names = ["Mexico", "Chile", "Peru", "Egypt", "UAE", "Kuwait", "Saudi Arabia", "Qatar",
             "Oman", "Bahrain", "Jordan", "Libya"]
    rep = _report(names, 40)
    before = _render(rep, lazy=False)
    after = _render(rep, lazy=True)
    b_bytes, a_bytes = len(before.encode("utf-8")), len(after.encode("utf-8"))
    b_nodes, a_nodes = _nodes(before), _nodes(after)
    with capsys.disabled():
        print("\nACL-2672 12 countries x 40 accounts, no drafts: bytes %d -> %d (%.0f%%), nodes %d -> %d (%.0f%%)" % (
            b_bytes, a_bytes, 100.0 * a_bytes / b_bytes, b_nodes, a_nodes, 100.0 * a_nodes / b_nodes))
    assert a_bytes * 2 <= b_bytes, "страница при загрузке не стала вдвое легче"
    assert a_nodes * 2 <= b_nodes, "узлов при загрузке не стало вдвое меньше"


def test_a_country_with_upload_errors_is_rendered_in_full_with_the_errors():
    """Ошибки /build-upload видны в самой форме: страна с ними не заглушка (F1)."""
    from unittest.mock import MagicMock as _M
    from test_web_drill import _enrich_country_overview

    rep = _report(["Mexico", "Chile"], 1)
    rep = {**rep, "countries": [dict(c) for c in rep["countries"]]}
    _enrich_country_overview(rep)
    g = web.templates.env.globals
    g["lazy_builders"] = True
    g["eager_builder_ids"] = []
    try:
        html = web.templates.env.get_template("report.html").render(
            mlx_labels={}, request=_M(), report=rep, warnings=[], built_at="x",
            upload_errors={"Chile": {"KLD_Chi_0": ["Add at least one campaign slot."]}},
            account_preflight={}, account_preflight_json={}, ref_options={}, ref_options_json={},
            account_alias_map_json={}, draft_status={}, fb_backend="rpa")
    finally:
        g.pop("lazy_builders", None)
        g.pop("eager_builder_ids", None)
    assert "Add at least one campaign slot." in html and "Cannot build upload" in html
    chile = html[html.index('id="manage-builder-chile"'):]
    assert "data-lazy-builder" not in chile[: chile.index(">")]
    mexico = html[html.index('id="manage-builder-mexico"'):]
    assert "data-lazy-builder" in mexico[: mexico.index(">")], "страна без ошибок должна остаться заглушкой"

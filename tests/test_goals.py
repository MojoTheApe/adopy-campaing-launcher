"""Goals per campaign manager: stored, edited, deleted.

They used to be a JavaScript literal in report.html, so adding a country meant
editing HTML and every machine carried the same numbers regardless of whose they
were. These tests hold what changed and, more importantly, what must not: a
machine that has been showing these numbers for months must not open the new
screen empty.
"""
from __future__ import annotations

import pytest

from src.web import goals


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(goals, "get_local_config_dir", lambda: str(tmp_path))
    monkeypatch.delenv("ACL_TEAM_LEAD", raising=False)
    yield


def test_a_new_manager_starts_with_their_own_countries_at_ten():
    """30.09 установка «от имени Алекса» показала цели владельца (ACL-1452)."""
    got = goals.for_cm("Alex", ["Chile", "Kuwait", "Atlantis"])
    assert [(g["country"], g["code"], g["market"], g["ftd"]) for g in got] == [
        ("Kuwait", "KW", "GCC", 10), ("Chile", "CL", "Latam", 10), ("Atlantis", "", "Other", 10)]
    assert all(g["cpa"] is None and g["cr"] is None and g["leads_per_day"] is None for g in got)
    assert not goals.goals_path().exists(), "reading must not create a file"


def test_a_new_manager_without_countries_starts_empty():
    assert goals.for_cm("Alex") == []
    assert goals.for_cm("Alex", []) == []


def test_nobody_inherits_the_owners_numbers():
    got = goals.for_cm("Alex", ["Kuwait", "Mexico"])
    assert {g["ftd"] for g in got} == {10}
    assert not hasattr(goals, "DEFAULT_GOALS"), "чьи-то цели снова вшиты как старт"


def test_stored_goals_are_returned_as_stored():
    goals.save("Kai Kilo", [{"country": "Kuwait", "code": "KW", "market": "GCC", "ftd": 15, "cpa": 3000}])
    got = goals.for_cm("Kai Kilo", ["Chile", "Mexico"])
    assert [(g["country"], g["ftd"], g["cpa"]) for g in got] == [("Kuwait", 15, 3000.0)]


def test_the_first_edit_keeps_the_starting_countries():
    """Человек видел свои страны по 10 — правка одной не стирает остальные."""
    goals.upsert("Alex", {"country": "Chile", "ftd": 25}, ["Chile", "Peru"])
    got = {g["country"]: g["ftd"] for g in goals.for_cm("Alex")}
    assert got == {"Chile": 25, "Peru": 10}


def test_each_manager_keeps_their_own():
    goals.upsert("Kai", {"country": "Peru", "code": "PE", "market": "Latam", "ftd": 10})

    assert [g["country"] for g in goals.for_cm("Kai")].count("Peru") == 1
    assert goals.for_cm("Blake") == [], "untouched, no countries known, nothing inherited"


def test_editing_a_country_replaces_it_rather_than_adding_a_second():
    goals.upsert("Kai", {"country": "Kuwait", "code": "KW", "market": "GCC", "ftd": 25})

    kuwait = [g for g in goals.for_cm("Kai") if g["country"] == "Kuwait"]
    assert len(kuwait) == 1
    assert kuwait[0]["ftd"] == 25


def test_deleting_a_country_stops_the_target_and_nothing_else():
    goals.delete("Kai", "Mexico", ["Chile", "Mexico"])

    countries = [g["country"] for g in goals.for_cm("Kai")]
    assert "Mexico" not in countries
    assert "Chile" in countries


def test_the_same_country_twice_is_refused_rather_than_stored():
    with pytest.raises(ValueError, match="listed twice"):
        goals.save("Kai", [
            {"country": "Chile", "ftd": 10},
            {"country": "chile", "ftd": 20},
        ])


def test_a_goal_needs_a_country_and_numbers_that_are_numbers():
    with pytest.raises(ValueError, match="country is required"):
        goals.upsert("Kai", {"country": "  ", "ftd": 5})
    with pytest.raises(ValueError, match="must be a number"):
        goals.upsert("Kai", {"country": "Peru", "ftd": "many"})
    with pytest.raises(ValueError, match="cannot be negative"):
        goals.upsert("Kai", {"country": "Peru", "ftd": -3})


def test_team_lead_is_an_agreement_and_says_so(monkeypatch):
    """The dashboard has no sign-in; the flag unlocks a UI, not a door."""
    assert goals.is_team_lead() is False
    monkeypatch.setenv("ACL_TEAM_LEAD", "1")
    assert goals.is_team_lead() is True

    module = (goals.__file__)
    text = open(module, encoding="utf-8").read()
    assert "an agreement, not a mechanism" in text


# ── заголовок и страны человека (ACL-1452) ──────────────────────────────

def test_the_panel_title_names_whose_goals_they_are():
    from pathlib import Path
    page = (Path(__file__).resolve().parent.parent / "src" / "web" / "templates" / "report.html").read_text(encoding="utf-8")
    # ACL-3164: both titles are built from GOALS_WHO (the logged-in CM), never from a written-in name
    assert "(GOALS_WHO ? GOALS_WHO + ' — ' : '') + 'Goals Progress" in page
    assert "(GOALS_WHO ? GOALS_WHO + ' — ' : '') + 'My Goals</div>'" in page
    assert "{{ (gv.cm or '') | e | tojson }}" in page


def test_the_persons_countries_come_from_their_numbers_and_their_map(monkeypatch):
    from src.web import account_links, app as web
    monkeypatch.setenv("MY_CM_NAME", "Alex")
    monkeypatch.setattr(account_links, "all_values", lambda kind: ["Peru", "Empty"])
    monkeypatch.setattr(account_links, "accounts_for", lambda kind, v: ["Acc"] if v == "Peru" else [])
    report = {"countries": [
        {"country": "Chile", "my_totals": {"spend": 12.0}},
        {"country": "Kuwait", "my_totals": {}},          # чужая страна: у него там ничего
        {"country": "Mexico", "my_totals": {"leads": 3}},
    ]}
    assert web._my_goal_countries(report) == ["Chile", "Mexico", "Peru"]


def _js_title(cm):
    """Отрисовать строку заголовка из настоящего шаблона и выполнить её в node."""
    import json
    import shutil
    import subprocess
    from pathlib import Path

    from src.web import app as web

    page = (Path(__file__).resolve().parent.parent / "src" / "web" / "templates" / "report.html").read_text(encoding="utf-8")
    start = page.index("  var GOALS_WHO = ")
    end = page.index("\n", page.index("goals-title", start))
    snippet = page[start:end]
    js = web.templates.env.from_string(snippet).render(gv={"cm": cm})
    node = shutil.which("node")
    if node is None:
        pytest.skip("нет node — выполнить заголовок нечем")
    out = subprocess.run([node, "-e", "var h='';" + js + ";process.stdout.write(JSON.stringify(h))"],
                         capture_output=True, text=True, encoding="utf-8", timeout=30, check=True).stdout
    return json.loads(out)


def test_the_rendered_title_names_the_manager_or_nobody():
    """Отрисованный заголовок, а не только исходник шаблона (ревью #453, п.4)."""
    assert ">Alex — Goals Progress" in _js_title("Alex")
    assert ">Goals Progress · FTDs" in _js_title(""), "без имени — без тире и без чужого имени"
    tricky = _js_title('O"Neil</script><b>')
    assert 'O"Neil' not in tricky and "<b>" not in tricky, "имя вставлено без экранирования"


def _post_goals(web, body):
    """POST /goals без TestClient: обработчик вызывается с готовым телом."""
    import asyncio

    class _Req:
        async def json(self):
            return body

    return asyncio.run(web.goals_write(_Req()))


def test_the_panel_and_the_save_seed_from_the_same_countries(monkeypatch, tmp_path):
    """Панель за период и POST /goals берут одни и те же страны (ревью #453, п.1)."""
    from src.web import account_links, app as web

    monkeypatch.setenv("MY_CM_NAME", "Alex")
    monkeypatch.setattr(account_links, "all_values", lambda kind: [])
    full = {"my_cm": "Alex", "countries": [
        {"country": "Chile", "my_totals": {"spend": 5.0}},
        {"country": "Mexico", "my_totals": {"spend": 5.0}},
        {"country": "Peru", "my_totals": {"leads": 2}},       # только в старых днях книги
    ]}
    period = {"my_cm": "Alex", "countries": [
        {"country": "Chile", "my_totals": {"spend": 1.0}},
        {"country": "Mexico", "my_totals": {}},              # в этот день ничего
        {"country": "Peru", "my_totals": {}},
    ]}
    calls = []
    monkeypatch.setattr(web, "get_cached_report", lambda **kw: (calls.append(kw) or full, None, []))

    seed = web._my_goal_countries(full)
    view = web._build_goals_view(period, seed)
    shown = sorted(r["country"] for r in view["rows"])
    assert shown == ["Chile", "Mexico", "Peru"], "панель за период сузила стартовые страны"

    r = _post_goals(web, {"cm": "Alex", "goal": {"country": "Chile", "ftd": 25}})
    assert r.status_code == 200, r.body
    saved = {g["country"]: g["ftd"] for g in goals.for_cm("Alex")}
    assert saved == {"Chile": 25, "Mexico": 10, "Peru": 10}, "сохранено не то, что было на экране"
    assert calls == [{"my_cm": "Alex"}]

    # цели уже свои — отчёт для стартового списка больше не собирается
    _post_goals(web, {"cm": "Alex", "goal": {"country": "Peru", "ftd": 3}})
    assert len(calls) == 1, "сохранение пересобирает книгу, хотя стартовый список не нужен"


def test_a_lead_editing_someone_else_does_not_give_them_this_machines_map(monkeypatch):
    """Карта связей этой машины — страны её хозяина, не того, чьи цели правят (п.3)."""
    from src.web import account_links, app as web

    monkeypatch.setenv("MY_CM_NAME", "Lead")
    monkeypatch.setattr(account_links, "all_values", lambda kind: ["Kuwait"])
    monkeypatch.setattr(account_links, "accounts_for", lambda kind, v: ["Acc"])
    lead_report = {"my_cm": "Lead", "countries": [{"country": "Chile", "my_totals": {"spend": 1.0}}]}
    assert web._my_goal_countries(lead_report, "Alex") == [], "страны тимлида ушли в цели Алекса"
    alex_report = {"my_cm": "Alex", "countries": [{"country": "Peru", "my_totals": {"spend": 1.0}}]}
    assert web._my_goal_countries(alex_report, "Alex") == ["Peru"]
    assert web._my_goal_countries(lead_report) == ["Chile", "Kuwait"]

def test_asset_goals_survive_a_save():
    got = goals.save("Alex", [{"country": "Peru", "cpa": 55, "assets": {"1121": {"cpa": "30"}, "": {"cpa": 1}, "x": {}}}])
    assert got[0]["assets"] == {"1121": {"cpa": 30.0, "cr": None}}
    assert goals.for_cm("Alex")[0]["assets"] == {"1121": {"cpa": 30.0, "cr": None}}
    assert "assets" not in goals.save("Alex", [{"country": "Peru", "cpa": 55}])[0]


def test_upsert_keeps_asset_goals_when_the_edit_has_none():
    """ACL-1816: правка CPA страны из формы не стирает цели по Ad Asset (ревью T1)."""
    goals.save("Alex", [{"country": "Peru", "cpa": 55, "assets": {"1121": {"cpa": "30"}}}])
    got = goals.upsert("Alex", {"country": "Peru", "cpa": 60})
    assert got[0]["cpa"] == 60.0
    assert got[0]["assets"] == {"1121": {"cpa": 30.0, "cr": None}}
    assert goals.for_cm("Alex")[0]["assets"] == {"1121": {"cpa": 30.0, "cr": None}}
    # то же при `assets: None`; новые assets заменяют, пустой словарь очищает явно
    assert goals.upsert("Alex", {"country": "Peru", "cpa": 61, "assets": None})[0]["assets"]
    assert goals.upsert("Alex", {"country": "Peru", "assets": {"2": {"cpa": 9}}})[0]["assets"] == {
        "2": {"cpa": 9.0, "cr": None}}
    assert "assets" not in goals.upsert("Alex", {"country": "Peru", "assets": {}})[0]


def test_upsert_of_a_new_country_does_not_invent_assets():
    goals.save("Alex", [{"country": "Peru", "cpa": 55, "assets": {"1121": {"cpa": 30}}}])
    got = {g["country"]: g for g in goals.upsert("Alex", {"country": "Chile", "cpa": 40})}
    assert "assets" not in got["Chile"] and got["Peru"]["assets"]


# ── ACL-602: the lead sees everyone's goals, a buyer only their own ──────
# Эндпоинты зовутся напрямую: TestClient в этой сборке несовместим с httpx.

def _call(monkeypatch, fn, me="Alex", **kw):
    import asyncio, json
    from src.web import app as web
    monkeypatch.setenv("MY_CM_NAME", me)
    monkeypatch.setattr(web, "_goal_countries_now", lambda who: [])
    resp = asyncio.run(getattr(web, fn)(**kw))
    return resp.status_code, json.loads(resp.body)


def test_overview_lists_every_stored_manager():
    goals.save("Blake", [{"country": "Chile", "ftd": 5}, {"country": "Peru", "ftd": 7}])
    goals.save("Ana", [{"country": "Kuwait", "ftd": 3}])
    got = goals.overview()
    assert [m["cm"] for m in got] == ["Ana", "Blake"]
    assert got[1]["countries"] == 2 and got[1]["ftd_total"] == 12


def test_lead_gets_the_overview_endpoint(monkeypatch):
    goals.save("Ana", [{"country": "Kuwait", "ftd": 3}])
    monkeypatch.setenv("ACL_TEAM_LEAD", "1")
    code, body = _call(monkeypatch, "goals_overview")
    assert code == 200 and [m["cm"] for m in body["managers"]] == ["Ana"]


def test_non_lead_cannot_see_other_peoples_goals(monkeypatch):
    goals.save("Ana", [{"country": "Kuwait", "ftd": 3}])
    code, body = _call(monkeypatch, "goals_overview")
    assert code == 403 and "managers" not in body
    code, body = _call(monkeypatch, "goals_read", cm="Ana")
    assert code == 403 and "Kuwait" not in str(body)
    code, _ = _call(monkeypatch, "goals_read", cm="")
    assert code == 200  # own goals stay readable


def test_lead_can_still_read_one_persons_goals(monkeypatch):
    goals.save("Ana", [{"country": "Kuwait", "ftd": 3}])
    monkeypatch.setenv("ACL_TEAM_LEAD", "1")
    code, body = _call(monkeypatch, "goals_read", cm="Ana")
    assert code == 200 and body["goals"][0]["country"] == "Kuwait"

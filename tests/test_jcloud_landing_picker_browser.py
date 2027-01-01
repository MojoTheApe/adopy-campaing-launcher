"""ACL-2852: реальный account_landings.js в браузере; сервер подменён настоящим хранилищем."""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import parse_qs

import pytest
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.web import account_landings as store  # noqa: E402

JS = (ROOT / "src/web/static/account_landings.js").read_text(encoding="utf-8")
TEMPLATE = (ROOT / "src/web/templates/report.html").read_text(encoding="utf-8")
# Строка из настоящего шаблона: тест видит ту же разметку, что и билдер.
ROW = TEMPLATE[TEMPLATE.index("<div class=\"cb-preflight-row cb-landings\""):TEMPLATE.index("{# Account config row #}")]
ROW = ROW.replace("{{ acc_label | e }}", "Demo")
# Правило окна предпросмотра из настоящего шаблона: позиция считается относительно окна браузера.
PREVIEW_CSS = re.search(r"\.cb-landing-preview \{[^}]*\}", TEMPLATE).group(0)


# ACL-3537: ожидание внутри кнопки Search — настоящие правила из шаблона.
WAIT_CSS = " ".join(re.search(pattern, TEMPLATE).group(0) for pattern in (
    r"\.cbd-pf-spin \{[^}]*\}", r"@keyframes cbd-pf-spin \{[^\n]*\}",
    r"@media \(prefers-reduced-motion: reduce\) \{ \.cbd-pf-spin[^\n]*\}",
    r"\[data-landings-go\]\[aria-busy=\"true\"\] \{[^}]*\}", r"\.cb-landing-sr \{[^}]*\}"))
PENDING = {"ok": True, "state": "pending", "searched_as": "path"}


def _card(lid, title):
    return {"id": lid, "title": title, "count": 2, "url": f"https://lp.example.com/{title}", "domain": "lp.example.com",
            "path": f"/{title}", "template": "react_x", "language": "en", "status": None, "page_type": "funnel"}


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch(executable_path=os.environ.get("ACL_BROWSER_EXECUTABLE") or None)
        yield b
        b.close()


@pytest.fixture
def page(browser, monkeypatch, tmp_path):
    monkeypatch.setattr(store, "_path", lambda: tmp_path / "account_landings.json")
    searches = []
    replies = []          # очередь ответов поиска: dict, "abort" или "hold"; пусто — обычный готовый ответ
    held = []
    pages = {"1": [_card(1, "aaa"), _card(2, "bbb"), _card(3, "ccc"), _card(4, "ddd")]}

    def route(r):
        url = r.request.url
        f = {k: v[0] for k, v in parse_qs(r.request.post_data or "").items()}
        if "multipart" in (r.request.headers.get("content-type") or ""):
            f = dict(re.findall(r'name="([^"]+)"\r\n\r\n(.*?)\r\n--', r.request.post_data or "", re.S))
        if url.endswith("/api/jcloud/stocks/search"):
            assert f["account_label"] == "Demo"
            body = {"ok": True, "stocks": [{"id": 418, "name": "A.I."}]}
        elif url.endswith("/api/jcloud/landings/search"):
            assert f["account_label"] in ("Demo", "Other")
            searches.append(f)
            body = {"ok": True, "state": "ready", "searched_as": "path", "page": 1, "items": pages["1"],
                    "total": 4, "matching_landings": 9, "has_more": False, "snapshot_id": "s", "complete": True, "unclassified_count": 0}
            if replies:
                reply = replies.pop(0)
                if reply == "abort":
                    r.abort()
                    return
                if reply == "hold":
                    held.append((r, body))
                    return
                body = {**body, **reply}
        elif url.endswith("/api/account-landings"):
            op = f.get("op", "get")
            if op == "add":
                body = store.add_landing(f["account_label"], json.loads(f["landing"]))
            elif op == "remove":
                body = store.remove_landing(f["account_label"], f["id"])
            elif op == "percent":
                body = store.set_percent(f["account_label"], f["id"], f["percent"])
            else:
                body = {"ok": True, "landings": store.get_landings(f["account_label"])}
        else:
            r.fulfill(content_type="text/html", body="<!doctype html><html><body></body></html>")
            return
        r.fulfill(content_type="application/json", body=json.dumps(body))

    ctx = browser.new_context()
    ctx.route("**/*", route)
    pg = ctx.new_page()
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto("http://acl.test/")
    pg.set_content("<div>" + ROW + "</div>")
    pg.add_script_tag(content=JS)
    pg.wait_for_selector("[data-landings-open]")
    pg.searches = searches
    pg.replies = replies
    pg.held = held
    yield pg
    assert not errors, errors
    ctx.close()


def _pick(page, query, title):
    page.click("[data-landings-open]")
    page.fill("[data-landings-query]", query)
    page.click("[data-landings-go]")
    page.locator(f'[data-landing-id] .cb-landing-title:text-is("{title}")').wait_for()
    page.locator("[data-landing-id]", has_text=title).locator("[data-landing-select]").click()
    page.wait_for_function("document.querySelector('[data-landings-search]').hidden")


def test_generate_is_visible_and_disabled(page):
    gen = page.get_by_role("button", name="Generate")
    assert gen.is_visible() and gen.is_disabled()


def test_pick_one_gets_100_then_two_get_50_50_then_three_33_33_34(page):
    _pick(page, "aaa", "aaa")
    assert page.locator(".cb-landing-pct").evaluate_all("els => els.map(e => e.value)") == ["100"]
    assert page.locator("[data-landings-open]").inner_text() == "+ Add landing"
    _pick(page, "bbb", "bbb")
    assert page.locator(".cb-landing-pct").evaluate_all("els => els.map(e => e.value)") == ["50", "50"]
    _pick(page, "ccc", "ccc")
    assert page.locator(".cb-landing-pct").evaluate_all("els => els.map(e => e.value)") == ["33", "33", "34"]
    # три — потолок: кнопка добавления исчезает
    assert page.locator("[data-landings-open]").is_hidden()


def test_remove_recalculates_and_brings_the_button_back(page):
    for q in ("aaa", "bbb", "ccc"):
        _pick(page, q, q)
    page.locator(".cb-landing-remove").nth(1).click()
    page.wait_for_function("document.querySelectorAll('.cb-landing-pct').length === 2")
    assert page.locator(".cb-landing-pct").evaluate_all("els => els.map(e => e.value)") == ["50", "50"]
    assert page.locator("[data-landings-open]").is_visible()


def test_editing_percent_is_saved_and_warns_when_not_100(page):
    _pick(page, "aaa", "aaa")
    _pick(page, "bbb", "bbb")
    page.locator(".cb-landing-pct").first.fill("70")
    page.locator(".cb-landing-pct").first.dispatch_event("change")
    page.wait_for_function("document.querySelector('[data-landings-status]').textContent.includes('120%')")
    assert store.get_landings("Demo")[0]["percent"] == 70


def test_chosen_landings_survive_a_reload(page):
    _pick(page, "aaa", "aaa")
    page.reload()
    page.set_content("<div>" + ROW + "</div>")
    page.add_script_tag(content=JS)
    page.wait_for_selector(".cb-landing-chosen")
    assert page.locator(".cb-landing-chosen-name").inner_text() == "aaa"


def test_every_row_has_an_open_in_new_tab_link_and_hover_shows_preview(page):
    page.click("[data-landings-open]")
    page.fill("[data-landings-query]", "x")
    page.click("[data-landings-go]")
    row = page.locator("[data-landing-id]").first
    row.wait_for()
    link = row.locator("a")
    assert link.get_attribute("target") == "_blank" and "noopener" in link.get_attribute("rel")
    assert link.get_attribute("href") == "https://lp.example.com/aaa"
    row.hover()
    page.locator("[data-landings-preview] iframe").wait_for()
    frame = page.locator("[data-landings-preview] iframe")
    assert frame.get_attribute("src") == "https://lp.example.com/aaa"
    assert frame.get_attribute("sandbox") == "allow-scripts allow-same-origin"
    page.locator("[data-landings-query]").hover()
    page.wait_for_function("document.querySelector('[data-landings-preview]').hidden")


def test_use_landing_from_stats_reveals_the_builder_and_searches(page):
    # ACL-3110: the account is the one of the campaign open in the builder drawer (cbTree.active()),
    # not the expanded or the first row of Manage; the stats page stays where it is.
    page.set_content(
        '<a class="sidebar-link" data-view="country-mx-manage" href="#" onclick="window.went=1;return false">Manage</a>'
        '<form class="open-account-form"><div class="cb-preflight cb-preflight-collapsed">' + ROW + '</div>'
        '<div class="cb-slot" id="slot-demo"></div></form>')
    page.add_script_tag(content="window.cbTree = {active: function () { return {country: 'mx', countryName: 'Mexico', "
                                "account: 'Demo', slot: document.getElementById('slot-demo')}; }};"
                                "window.cbDrawer = {open: function () { window.drawer = 1; }};")
    page.add_script_tag(content=JS)
    assert page.evaluate("cbUseLandingFromStats('mx', 'aipl_en_1_lp')") is True
    assert page.evaluate("window.went") is None
    assert page.evaluate("window.drawer") == 1
    assert page.locator(".cb-preflight-collapsed").count() == 0
    page.locator("[data-landing-id]").first.wait_for()
    assert page.locator("[data-landings-query]").input_value() == "aipl_en_1_lp"
    # another country has no open campaign here: a note, nothing opened
    assert page.evaluate("cbUseLandingFromStats('zz', 'x')") is False
    assert "Open a zz campaign" in page.locator(".cb-landing-use-note").inner_text()
    assert len(page.searches) == 1


def test_asset_chip_is_not_visible_until_an_asset_is_chosen(page):
    # ACL-2859: display:inline-flex перебивал атрибут hidden, пустой «×» был виден всегда.
    page.click("[data-landings-open]")
    assert page.locator("[data-landings-asset-chip]").is_visible() is False
    page.fill("[data-landings-asset]", "a.")
    page.locator("[data-asset-id='418']").click()
    assert page.locator("[data-landings-asset-chip]").is_visible() is True


def test_hidden_account_blocks_do_not_ask_the_server_until_shown(browser, monkeypatch, tmp_path):
    monkeypatch.setattr(store, "_path", lambda: tmp_path / "account_landings.json")
    store.add_landing("Demo", _card(7, "kept"))
    gets = []

    def route(r):
        if r.request.url.endswith("/api/account-landings"):
            f = dict(re.findall(r'name="([^"]+)"\r\n\r\n(.*?)\r\n--', r.request.post_data or "", re.S))
            gets.append(f.get("op"))
            r.fulfill(content_type="application/json",
                      body=json.dumps({"ok": True, "landings": store.get_landings("Demo")}))
        else:
            r.fulfill(content_type="text/html", body="<!doctype html><html><body></body></html>")

    ctx = browser.new_context()
    ctx.route("**/*", route)
    pg = ctx.new_page()
    pg.goto("http://acl.test/")
    pg.set_content('<div id="wrap" style="display:none">' + ROW + "</div>")
    pg.add_script_tag(content=JS)
    pg.wait_for_timeout(400)
    assert gets == [] and pg.locator(".cb-landing-chosen").count() == 0
    pg.evaluate("document.getElementById('wrap').style.display = 'block'")
    pg.wait_for_selector(".cb-landing-chosen")
    assert gets == ["get"] and pg.locator(".cb-landing-chosen-name").inner_text() == "kept"
    ctx.close()


def test_asset_filter_suggests_then_searches_by_asset_without_text(page):
    page.click("[data-landings-open]")
    page.fill("[data-landings-asset]", "a.")
    page.locator("[data-asset-id='418']").click()
    page.locator("[data-landing-id]").first.wait_for()
    assert page.searches[-1]["stock_id"] == "418" and page.searches[-1]["query"] == ""
    assert page.locator("[data-landings-asset-name]").inner_text() == "A.I."
    # текст + ассет вместе
    page.fill("[data-landings-query]", "aaa")
    page.click("[data-landings-go]")
    page.wait_for_timeout(500)
    assert page.searches[-1]["stock_id"] == "418" and page.searches[-1]["query"] == "aaa"
    # снять ассет: без текста поиск не идёт, с текстом идёт без ассета
    page.locator("[data-landings-asset-clear]").click()
    page.wait_for_function("!document.querySelector('[data-landings-asset-chip]') || document.querySelector('[data-landings-asset-chip]').hidden")
    assert page.locator("[data-landings-asset]").is_visible()


def test_use_landing_opens_the_picker_prefilled_and_searches(page):
    assert page.evaluate("cbUseLanding('Demo', 'aipl_en_1_lp')") is True
    page.locator("[data-landing-id]").first.wait_for()
    assert page.locator("[data-landings-query]").input_value() == "aipl_en_1_lp"
    assert page.searches[-1]["query"] == "aipl_en_1_lp"
    assert page.evaluate("cbUseLanding('Other', 'x')") is False


THUMB_CSS = re.search(r"\.cb-landing-preview \{ width: 253px[^}]*\}\s*\.cb-landing-preview iframe \{[^}]*\}", TEMPLATE).group(0)


def _hover_first_row(page):
    page.add_style_tag(content=PREVIEW_CSS + " " + THUMB_CSS + " .cb-landing-preview iframe { border: 0; } .cb-landing-popup { width: 300px; }")
    page.click("[data-landings-open]")
    page.fill("[data-landings-query]", "x")
    page.click("[data-landings-go]")
    row = page.locator("[data-landing-id]").first
    row.wait_for()
    row.hover()
    page.locator("[data-landings-preview] iframe").wait_for()
    page.wait_for_function("document.querySelector('[data-landings-preview]').style.left !== ''")
    return page.evaluate("""() => {
        const p = document.querySelector('[data-landings-preview]').getBoundingClientRect();
        const l = document.querySelector('[data-landings-results]').getBoundingClientRect();
        return {p: [p.left, p.top, p.right, p.bottom], l: [l.left, l.right], w: innerWidth, h: innerHeight};
    }""")


def test_preview_frame_is_phone_sized_and_scaled_into_the_box(page):
    # ACL-2883: миниатюра всей страницы, а не обрезок узкого окна.
    _hover_first_row(page)
    box = page.locator("[data-landings-preview]").bounding_box()
    frame = page.locator("[data-landings-preview] iframe").bounding_box()
    assert abs(frame["width"] - 390 * 0.65) < 1 and abs(frame["height"] - 844 * 0.65) < 1
    assert frame["width"] <= box["width"] + 1 and frame["height"] <= box["height"] + 1


def test_preview_stays_inside_the_window_in_a_narrow_panel(page):
    page.set_viewport_size({"width": 600, "height": 700})
    r = _hover_first_row(page)
    assert r["p"][0] >= 0 and r["p"][2] <= r["w"] and r["p"][1] >= 0 and r["p"][3] <= r["h"]


def test_preview_sits_beside_the_list_when_there_is_room(page):
    page.set_viewport_size({"width": 1400, "height": 800})
    r = _hover_first_row(page)
    assert r["p"][0] >= r["l"][1] and r["p"][2] <= r["w"]


def test_cards_show_instance_count_and_the_grouped_totals(page):
    page.click("[data-landings-open]")
    page.fill("[data-landings-query]", "x")
    page.click("[data-landings-go]")
    page.locator("[data-landing-id]").first.wait_for()
    assert page.locator("[data-landings-summary]").inner_text() == "4 unique configurations · 9 landings"
    assert "2 pages" in page.locator("[data-landing-id]").first.inner_text()


def test_landing_picked_under_an_asset_filter_keeps_the_asset(page):
    # ACL-3045: название ассета потом идёт в имя Keitaro.
    page.click("[data-landings-open]")
    page.fill("[data-landings-asset]", "a.")
    page.locator("[data-asset-id='418']").click()
    page.locator("[data-landing-id]", has_text="aaa").locator("[data-landing-select]").click()
    page.wait_for_function("document.querySelector('[data-landings-search]').hidden")
    assert store.get_landings("Demo")[0]["asset"] == "A.I."


GO = "[data-landings-go]"
# Считаем живые интервалы: после ответа, Close и ошибки часы кнопки не должны тикать.
COUNT_TIMERS = """() => {
    window.liveTimers = new Set();
    const start = window.setInterval.bind(window), stop = window.clearInterval.bind(window);
    window.setInterval = (fn, ms) => { const id = start(fn, ms); liveTimers.add(id); return id; };
    window.clearInterval = id => { liveTimers.delete(id); stop(id); };
}"""


def _search(page, text="aaa"):
    page.add_style_tag(content=WAIT_CSS)
    page.evaluate(COUNT_TIMERS)
    page.click("[data-landings-open]")
    page.fill("[data-landings-query]", text)
    page.click(GO)


def _wait_label(page, text):
    page.wait_for_function("t => document.querySelector('[data-landings-go]').textContent.startsWith(t)", arg=text)


def _idle(page):
    _wait_label(page, "Search")
    page.wait_for_function("!document.querySelector('[data-landings-go]').hasAttribute('aria-busy')")
    assert page.locator(GO).inner_text() == "Search"
    assert page.evaluate("liveTimers.size") == 0


def test_several_preparing_answers_keep_the_button_steady_and_the_time_grows(page):
    page.add_style_tag(content=WAIT_CSS)
    page.click("[data-landings-open]")
    page.fill("[data-landings-query]", "aaa")
    page.replies.extend([PENDING] * 4)
    # Наблюдаем непрерывно: каждое изменение кнопки и списка, а не выборочные снимки.
    page.evaluate("""() => {
        const go = document.querySelector('[data-landings-go]');
        const results = document.querySelector('[data-landings-results]');
        const live = document.querySelector('.cb-landing-sr');
        window.seen = [];
        window.spoken = [];
        let spinner = null;
        new MutationObserver(() => {
            if (go.getAttribute('aria-busy') === 'true') spinner = spinner || go.firstElementChild;
            seen.push({text: go.textContent, busy: go.getAttribute('aria-busy') === 'true',
                sameSpinner: !!spinner && go.firstElementChild === spinner,
                rows: results.querySelectorAll('[data-landing-id]').length,
                lines: results.hidden ? '' : results.textContent});
        }).observe(document.querySelector('[data-landings-search]'),
                   {subtree: true, childList: true, characterData: true, attributes: true});
        if (live) new MutationObserver(() => spoken.push(live.textContent)).observe(live, {childList: true});
    }""")
    page.click(GO)
    page.locator("[data-landing-id]").first.wait_for(timeout=15000)
    seen = page.evaluate("seen")
    # до ответа под полями нет ни строки, ни мигания: список пуст при каждом изменении
    assert [s["lines"] for s in seen if not s["rows"] and s["lines"]] == []
    waiting = [s for s in seen if not s["rows"] and s["text"] != "Search"]
    assert waiting, seen
    end = seen.index(waiting[-1])
    # от первого состояния ожидания до ответа кнопка ни разу не вернулась в Search и спиннер не пересоздан
    start = seen.index(waiting[0])
    assert all(s["busy"] and s["sameSpinner"] for s in seen[start:end + 1]), seen
    labels = [s["text"] for s in waiting]
    first_preparing = next(i for i, t in enumerate(labels) if t.startswith("Preparing"))
    times = []
    for label in labels[first_preparing:]:
        m = re.fullmatch(r"Preparing catalog (\d+):(\d\d)", label)
        assert m, labels
        times.append(int(m[1]) * 60 + int(m[2]))
    assert times == sorted(times) and times[-1] >= 3
    assert all(b - a <= 1 for a, b in zip(times, times[1:])), times
    assert len(page.searches) == 5
    assert page.evaluate("spoken") == ["Searching…", "Preparing catalog", ""]
    assert page.locator(GO).inner_text() == "Search"


def test_searching_label_shows_until_the_first_answer_and_a_second_press_is_ignored(page):
    page.replies.append("hold")
    _search(page)
    _wait_label(page, "Searching…")
    assert page.locator("[data-landings-results]").is_hidden()
    page.click(GO)
    page.press("[data-landings-query]", "Enter")
    page.wait_for_timeout(200)
    assert len(page.searches) == 1
    route, body = page.held[0]
    route.fulfill(content_type="application/json", body=json.dumps(body))
    page.locator("[data-landing-id]").first.wait_for()
    _idle(page)
    page.click(GO)   # после ответа кнопка снова ищет
    page.wait_for_timeout(200)
    assert len(page.searches) == 2


@pytest.mark.parametrize("reply,expected", [
    ({"items": []}, "Nothing found."),
    ({"ok": False, "message": "JCloudFront is down."}, "JCloudFront is down."),
    ("abort", "Search failed. Try again."),
])
def test_no_results_and_errors_return_the_button_to_search(page, reply, expected):
    page.replies.extend([PENDING, reply])
    _search(page)
    _wait_label(page, "Preparing catalog 0:0")
    page.get_by_text(expected).wait_for()
    _idle(page)
    assert page.locator("[data-landings-results]").inner_text() == expected


def test_new_text_during_the_wait_starts_a_new_time_and_drops_the_old_answer(page):
    page.replies.extend([PENDING, "hold"])
    _search(page, "old")
    _wait_label(page, "Preparing catalog 0:01")
    page.replies.extend([PENDING] * 2 + [{"items": [_card(9, "fresh")]}])
    page.fill("[data-landings-query]", "new")
    page.click(GO)
    assert not page.locator(GO).inner_text().endswith("0:01")
    _wait_label(page, "Preparing catalog 0:00")
    route, body = page.held[0]     # старый ответ приходит после нового поиска
    route.fulfill(content_type="application/json", body=json.dumps(body))
    page.locator("[data-landing-id]").first.wait_for()
    _idle(page)
    assert page.locator(".cb-landing-title").all_inner_texts() == ["fresh"]
    assert [s["query"] for s in page.searches] == ["old", "old", "new", "new", "new"]


def test_close_stops_the_wait_and_the_requests(page):
    page.replies.extend([PENDING] * 10)
    _search(page)
    _wait_label(page, "Preparing catalog")
    page.click("[data-landings-close]")
    asked = len(page.searches)
    page.wait_for_timeout(1400)
    assert len(page.searches) == asked
    assert page.evaluate("liveTimers.size") == 0
    page.click("[data-landings-open]")
    assert page.locator(GO).inner_text() == "Search"
    assert page.locator(GO).get_attribute("aria-busy") is None


def test_removing_the_asset_without_text_stops_the_wait(page):
    page.replies.extend([PENDING] * 10)
    page.add_style_tag(content=WAIT_CSS)
    page.evaluate(COUNT_TIMERS)
    page.click("[data-landings-open]")
    page.fill("[data-landings-asset]", "a.")
    page.locator("[data-asset-id='418']").click()
    _wait_label(page, "Preparing catalog")
    page.locator("[data-landings-asset-clear]").click()
    _idle(page)


def test_load_more_waits_in_the_button_and_keeps_the_rows(page):
    page.replies.append({"has_more": True, "complete": False, "unclassified_count": 2})
    _search(page)
    page.locator("[data-landing-id]").first.wait_for()
    page.replies.extend([PENDING] * 2 + [{"items": [_card(5, "eee")]}])
    page.evaluate("""() => {
        const results = document.querySelector('[data-landings-results]');
        window.rowCounts = [];
        window.removed = [];
        new MutationObserver(records => {
            rowCounts.push(results.querySelectorAll('[data-landing-id]').length);
            records.forEach(r => r.removedNodes.forEach(n => removed.push(n.textContent)));
        }).observe(results, {childList: true});
    }""")
    page.get_by_role("button", name="Load more").click()
    _wait_label(page, "Preparing catalog 0:0")
    assert page.locator("[data-landing-id]").count() == 4
    assert page.get_by_text("2 landings could not be checked.").is_visible()
    page.locator(".cb-landing-title", has_text="eee").wait_for()
    _idle(page)
    assert min(page.evaluate("rowCounts")) >= 4
    assert page.evaluate("removed") == ["Load more", "2 landings could not be checked."]


def test_two_account_blocks_wait_on_their_own_and_a_redrawn_block_starts_clean(page):
    page.add_style_tag(content=WAIT_CSS)
    page.evaluate("row => document.body.insertAdjacentHTML('beforeend', row)",
                  ROW.replace('data-landings-account="Demo"', 'data-landings-account="Other"'))
    page.evaluate("document.dispatchEvent(new Event('acl:builder-hydrated'))")
    page.evaluate(COUNT_TIMERS)
    first, second = page.locator(".cb-landings").nth(0), page.locator(".cb-landings").nth(1)
    page.replies.extend(["hold", "hold"])
    for block in (first, second):
        block.locator("[data-landings-open]").click()
        block.locator("[data-landings-query]").fill("aaa")
        block.locator(GO).click()
    first.locator("[data-landings-close]").click()
    assert second.locator(GO).inner_text() == "Searching…"
    # блок перерисован во время ожидания: новый начинает с обычной кнопки, старые часы останавливаются
    page.replies.extend([PENDING] * 3)
    route, _ = page.held[1]
    route.fulfill(content_type="application/json", body=json.dumps(PENDING))
    page.wait_for_function("liveTimers.size === 1")
    page.evaluate("""row => { const old = document.querySelectorAll('.cb-landings')[1];
        old.insertAdjacentHTML('afterend', row); old.remove();
        document.dispatchEvent(new Event('acl:builder-hydrated')); }""",
                  ROW.replace('data-landings-account="Demo"', 'data-landings-account="Other"'))
    page.wait_for_function("liveTimers.size === 0")
    second.locator("[data-landings-open]").click()
    assert second.locator(GO).inner_text() == "Search"


def test_reduced_motion_stops_the_spinner(page):
    page.emulate_media(reduced_motion="reduce")
    page.replies.append("hold")
    _search(page)
    assert page.eval_on_selector(GO + " .cbd-pf-spin", "e => getComputedStyle(e).animationName") == "none"
    page.emulate_media(reduced_motion="no-preference")
    assert page.eval_on_selector(GO + " .cbd-pf-spin", "e => getComputedStyle(e).animationName") == "cbd-pf-spin"

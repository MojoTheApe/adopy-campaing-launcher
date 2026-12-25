"""ACL-3535: страница Best builds на данных контракта ACL-3534 (двойник в best_builds_double)."""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
import best_builds_double as bb  # noqa: E402
from test_drawer_review_browser import browser  # noqa: E402,F401

TODAY = date.today().strftime("%d.%m")
PEMEX, ARAMCO = "https://pemex.example/lp", "https://aramco.example/lp"
SLOTS = "Array.from(document.querySelectorAll('form.open-account-form')).map(f => [f.querySelector('[name=\"account_label\"]').value, Array.from(f.querySelectorAll('.cb-slot')).map(s => cbKeep.readSlot(s).fields)])"


@pytest.fixture(scope="module")
def html():
    return bb.page_html()


@pytest.fixture
def ui(browser, html):  # noqa: F811
    made = []

    def make(**kw):
        double = bb.Double(kw.pop("html", html))
        for k in ("status", "data", "form_status", "form"):
            if k in kw:
                setattr(double, k, kw.pop(k))
        page = bb.open_page(browser, double, **kw)
        page.double = double
        made.append(page)
        return page

    yield make
    for p in made:
        assert not p.errors, p.errors
        p.context.close()


def names(p) -> list[str]:
    return p.locator(".bb.active [data-bb-row] input[data-bb-tick]").evaluate_all("els => els.map(e => e.dataset.bbTick)")


def ready(p):
    p.wait_for_selector(".bb.active .bb-row")
    return p


def test_the_menu_has_three_items_and_the_page_asks_only_when_opened(ui):
    p = ui(view="workbench")
    p.wait_for_selector(".cw-panel.active")
    assert p.locator(".sidebar-country.expanded .sidebar-link").all_text_contents() == ["Workbench", "Best builds", "Accounts"]
    assert p.double.asked == []
    p.click(f'.sidebar-link[data-view="country-{bb.CID}-builds"]')
    ready(p)
    assert p.double.asked == [bb.COUNTRY] and p.url.endswith(f"#country-{bb.CID}-builds")


def test_builds_are_grouped_by_asset_with_dated_names_labels_and_dashes(ui):
    p = ready(ui())
    heads = p.locator(".bb-asset").all_inner_texts()
    assert [" ".join(h.replace("▶", "").split()) for h in heads] == ["Pemex 3 builds · 44 FTDs", "Aramco 2 builds · 24 FTDs", "CFE 1 build · 12 FTDs"]
    first = p.locator('[data-bb-row="b1"]').first
    assert f"MX_PeF_All_Image_Broad_35_{TODAY}" in first.inner_text()
    assert first.locator(".bb-chip").all_text_contents() == ["Stable", "High CR"]
    assert first.locator(".bb-n").all_text_contents() == ["28", "$186", "$11", "5.9%", "$5,208"]
    assert "Pemex · $50 / day · 5 launches" in first.inner_text()
    unknown = p.locator('[data-bb-row="b6"]').first
    assert unknown.locator(".bb-n").all_text_contents() == ["12", "—", "—", "—", "—"]
    assert unknown.locator(".bb-chip").all_text_contents() == ["Partly restored"], "3+ FTDs without a label: shown, unlabelled"
    assert "Dec 1–24" in p.locator('[data-bb="period"]').inner_text()


def test_tabs_filters_and_folding_show_the_right_rows(ui):
    p = ready(ui())
    assert names(p) == ["b1", "b2", "b3", "b4", "b5", "b6", "b7"]
    for tab, want in (("stable", ["b1", "b3", "b4"]), ("new", ["b2", "b5"]), ("high_cr", ["b1", "b5"]), ("", ["b1", "b2", "b3", "b4", "b5", "b6", "b7"])):
        p.click(f'[data-bb-tab="{tab}"]')
        assert names(p) == want, tab
    p.select_option('[data-bb="asset"]', "ArF")
    assert names(p) == ["b4", "b5"]
    p.select_option('[data-bb="person"]', "p2")
    assert names(p) == ["b5"]
    p.click('[data-bb-tab="stable"]')
    assert names(p) == [] and p.get_by_text("No builds match these filters.").is_visible()
    p.click('[data-bb-tab=""]')
    p.select_option('[data-bb="asset"]', "")
    assert names(p) == ["b1", "b2", "b5", "b7"]
    p.select_option('[data-bb="person"]', "")
    p.click('[data-bb-shut="PeF"]')
    assert names(p) == ["b4", "b5", "b6", "b7"]
    assert p.locator('[data-bb-shut="PeF"]').get_attribute("aria-expanded") == "false"


def test_a_campaign_opens_into_ad_sets_and_ads(ui):
    p = ready(ui())
    p.click('[data-bb-open="b1"]')
    text = p.locator(".bb-table").first.inner_text()
    assert "pemex_calc_01" in text and "pemex_calc_02" in text and "Broad · 35-65 · Spanish" in text
    assert p.locator('[data-bb-row="b1"]').first.locator(".bb-date").inner_text() == TODAY
    p.click('[data-bb-open="b1#0"]')
    assert "pemex_calc_01" not in p.locator(".bb-table").first.inner_text()


def _two(p):
    p.check('[data-bb-tick="b1"]')
    p.check('[data-bb-tick="b4"]')
    p.fill('[data-bb-link="PeF"]', PEMEX)
    p.fill('[data-bb-link="ArF"]', ARAMCO)


def test_changing_the_highlighted_campaign_or_ad_keeps_ticks_and_links(ui):
    p = ready(ui())
    _two(p)
    panel = p.locator(".bb-panel")
    assert "2 campaigns selected" in panel.inner_text() and panel.locator(".bb-pick").count() == 2
    assert panel.locator(".bb-link").count() == 2 and panel.locator(".fb-feed-link-title").inner_text() == "Regístrate"
    panel.locator('[data-bb-show="b1"]').click()
    assert panel.locator(".fb-feed-link-title").inner_text() == "Empieza hoy" and "Ad 1 of 2 · 17 FTDs" in panel.inner_text()
    panel.locator('[data-bb-act="next"]').click()
    assert panel.locator(".fb-feed-link-title").inner_text() == "Haz tu cálculo"
    p.click('[data-bb-show="b2"]')                         # a campaign that is not ticked
    assert panel.locator(".fb-feed-link-title").inner_text() == "Ver más"
    p.click('[data-bb-tab="new"]')                         # and a tab that hides both ticked rows
    p.click('[data-bb-tab=""]')
    assert p.is_checked('[data-bb-tick="b1"]') and p.is_checked('[data-bb-tick="b4"]')
    assert p.input_value('[data-bb-link="PeF"]') == PEMEX and p.input_value('[data-bb-link="ArF"]') == ARAMCO
    assert panel.locator(".bb-use").inner_text() == "Use 2 builds"
    panel.locator('[data-bb-drop="b4"]').click()
    assert panel.locator(".bb-link").count() == 1 and panel.locator(".bb-use").inner_text() == "Use build"
    p.check('[data-bb-tick="b4"]')
    assert p.input_value('[data-bb-link="ArF"]') == ARAMCO


def test_use_two_builds_adds_two_filled_cards_and_nothing_else(ui):
    p = ready(ui())
    p.evaluate("""() => { const f = Array.from(document.querySelectorAll('form.open-account-form')).find(x => x.querySelector('[name="account_label"]').value === 'Demo_DQ_214');
      cbAddSlot(f); const s = f.querySelector('.cb-slot'); s.querySelector('[name$="_asset"]').value = 'Mine'; cbUpdateName(s);
      f.querySelector('[name="tracking_link"]').value = 'https://account.example/lp'; cbKeep.save(); }""")
    before = dict(p.evaluate(SLOTS))
    _two(p)
    assert p.locator(".bb-use").is_disabled(), "no account is chosen for the person when there are two"
    p.select_option('[data-bb-act="account"]', bb.ACCOUNT)
    p.double.writes.clear()
    p.click(".bb-use")
    p.wait_for_selector(".bb-note.bb-good")
    after = dict(p.evaluate(SLOTS))
    assert after[bb.OTHER] == before[bb.OTHER] == []
    mine, one, two = after[bb.ACCOUNT]
    assert mine == before[bb.ACCOUNT][0], "the card that was there is untouched"
    assert one["name"] == f"MX_PeF_All_Image_Broad_35_{TODAY}" and one["tracking_link"] == PEMEX
    assert "MX_Ar" in two["name"] and two["name"].endswith(f"_All_Image_Investors_40_{TODAY}") and two["tracking_link"] == ARAMCO
    assert (one["budget"], one["ad_count"], one["ad_0_creative_file"], one["ad_1_thead1"]) == ("50", "2", "calc_01.png", "Haz tu cálculo")
    assert one["page_id"] == one["pixel_id"] == "", "the Page and the pixel of another account do not come along"
    assert p.evaluate("document.querySelector('form.open-account-form [name=\"tracking_link\"]') && Array.from(document.querySelectorAll('[name=\"tracking_link\"]')).some(i => i.value === 'https://account.example/lp')")
    assert p.evaluate("document.body.classList.contains('cbd-open')") and p.evaluate("cbTree.active().name") == one["name"]
    # /preview-publish - обычная местная проверка черновика при любой правке: без публикации и без Meta
    sent = [w for w in p.double.writes if ("publish" in w or "upload" in w or "preflight" in w) and w != "/preview-publish"]
    assert sent == [], sent
    # черновики живут как обычные
    p.wait_for_timeout(700)
    p.reload()
    p.wait_for_function("document.querySelectorAll('.cb-slot').length === 3")
    assert [f.get("tracking_link") for f in dict(p.evaluate(SLOTS))[bb.ACCOUNT]] == [None, PEMEX, ARAMCO]


def test_a_partly_restored_build_is_marked_and_its_gaps_are_highlighted_in_the_builder(ui):
    p = ready(ui())
    p.click('[data-bb-show="b6"]')
    panel = p.locator(".bb-panel")
    assert "Partly restored. Fill in the Builder: budget, creative file (ad 1)." in panel.inner_text()
    assert "This file is not in the library" in panel.inner_text()
    p.select_option('[data-bb-act="account"]', bb.ACCOUNT)
    p.click(".bb-use")
    p.wait_for_selector(".bb-note.bb-good")
    assert "fill in budget, creative file (ad 1)" in panel.inner_text() and "No link for CFE" in panel.inner_text()
    marked = "Array.from(document.querySelectorAll('.cb-slot .cb-field-error')).map(e => e.className.includes('cb-creative-search') ? 'file' : e.name.replace(/^camp_\\d+_/, '')).sort()"
    assert p.evaluate(marked) == ["budget", "file"]
    # другая карточка открыта и закрыта: редактор собран заново, отметка на месте
    p.evaluate("(() => { const id = cbTree.active().id; cbTree.close(); cbTree.open(id); })()")
    assert p.evaluate(marked) == ["budget", "file"]
    p.locator('.cb-slot input[name$="_budget"]:visible').fill("40")
    p.wait_for_function("!document.querySelector('.cb-slot input[name$=\"_budget\"]').classList.contains('cb-field-error')")
    assert p.evaluate(marked) == ["file"]


def test_a_build_that_cannot_be_read_adds_nothing_and_keeps_the_choice(ui):
    p = ready(ui(form_status=404))
    _two(p)
    p.select_option('[data-bb-act="account"]', bb.ACCOUNT)
    p.click(".bb-use")
    p.wait_for_selector(".bb-note.bb-bad")
    assert "no longer in the list" in p.locator(".bb-panel").inner_text()
    assert p.evaluate("document.querySelectorAll('.cb-slot').length") == 0
    assert p.is_checked('[data-bb-tick="b1"]') and p.input_value('[data-bb-link="PeF"]') == PEMEX and p.locator(".bb-use").is_enabled()


def test_a_build_of_another_account_brings_no_ids_and_keeps_its_button_and_gaps(ui):
    from src.fb_api.preflight_rules import ALLOWED_CTA

    p = ready(ui(form=bb.form_instant()))
    p.evaluate("(cta) => { window.ACL_FB_BACKEND = 'api'; window.CB_PREFLIGHT_RULES = {consts: {allowed_cta: cta}}; }",
               {k: list(v) for k, v in ALLOWED_CTA.items()})
    p.click('[data-bb-show="b1"]')
    p.select_option('[data-bb-act="account"]', bb.ACCOUNT)
    p.click(".bb-use")
    p.wait_for_selector(".bb-note.bb-good")
    [card] = dict(p.evaluate(SLOTS))[bb.ACCOUNT]
    assert "ANOTHER_ACCOUNT" not in str(card), card
    assert (card["page_id"], card["pixel_id"], card["ad_1_form_id"]) == ("", "", "")
    assert card["name"] == card["name_override"] == f"Winter push_{TODAY}" and card["adset_1_name"] == f"Forms_{TODAY}"
    assert "sent_as" not in card and card.get("copy_n", "") == ""
    assert (card["ad_0_cta"], card["ad_1_cta"]) == ("SHOP_NOW", "SEE_DETAILS")
    assert (card["budget_type"], card["end_time"]) == ("lifetime", "")
    note = p.locator(".bb-panel").inner_text()
    assert "fill in end date, language (ad set 2), ad set of the ad (ad 2), Instant Form (ad 2)." in note
    end, label = p.locator('.cb-slot [data-lt-part="end"]'), p.locator(".cb-slot .cb-ad-row-label").nth(1)
    assert "cb-field-error" in end.get_attribute("class") and "cb-field-error" in label.get_attribute("class")
    assert "cb-field-error" in p.locator(".cb-slot .cb-form-select").nth(1).get_attribute("class")
    marked = p.evaluate("Array.from(document.querySelectorAll('.cb-slot .cb-adset-sec')).map(s => Array.from(s.querySelectorAll('.cb-field-error')).filter(e => /language/.test(e.name + e.className + (e.closest('.cb-sel-wrap') || {innerHTML: ''}).innerHTML)).length)")
    assert marked == [0, 1], "the language of ad set 2 is asked for, the known one of ad set 1 is not"
    p.evaluate("([d]) => { const e = document.querySelector('.cb-slot [data-lt-part=\"end\"]'); e.value = d; ['input', 'change'].forEach(n => e.dispatchEvent(new Event(n, {bubbles: true}))); }", ["2031-01-15"])
    p.evaluate("document.querySelectorAll('.cb-slot .cb-ad-row-label')[1].click()")
    p.wait_for_function("!document.querySelector('.cb-slot [data-lt-part=\"end\"]').classList.contains('cb-field-error') && !document.querySelectorAll('.cb-slot .cb-ad-row-label')[1].classList.contains('cb-field-error')")
    # сохранённый черновик возвращает ту же кнопку после перезагрузки
    p.evaluate("cbKeep.save()")
    p.reload()
    p.wait_for_function("document.querySelectorAll('.cb-slot').length === 1")
    assert dict(p.evaluate(SLOTS))[bb.ACCOUNT][0]["ad_1_cta"] == "SEE_DETAILS"


def test_statistics_still_loading_keeps_the_choice_and_the_same_button_repeats(ui):
    p = ready(ui(form_status=503))
    _two(p)
    p.select_option('[data-bb-act="account"]', bb.ACCOUNT)
    p.click(".bb-use")
    p.wait_for_selector(".bb-note.bb-bad")
    assert "Statistics are still loading. Try again in a minute." in p.locator(".bb-panel").inner_text()
    assert p.evaluate("document.querySelectorAll('.cb-slot').length") == 0 and p.input_value('[data-bb-link="ArF"]') == ARAMCO
    p.double.form_status = 200
    p.click(".bb-use")
    p.wait_for_selector(".bb-note.bb-good")
    assert p.evaluate("document.querySelectorAll('.cb-slot').length") == 2


def _state(p, want):
    p.wait_for_function("t => { const b = document.querySelector('.bb.active .bb-msg'); return b && b.innerText.includes(t); }", arg=want)
    return p.locator(".bb.active [data-bb=state]").inner_text()


def test_empty_incomplete_missing_statistics_and_failure_are_different(ui):
    empty = {**bb.answer(), "assets": [], "people": []}
    text = _state(ui(data=empty), "Not enough deposits yet")
    assert "Try again" not in text
    text = _state(ui(data={**empty, "incomplete": True}), "This list may be incomplete.")
    assert "Not enough deposits" not in text and "Try again" in text
    text = _state(ui(data={**empty, "state": "stats_unavailable"}), "Statistics are not available now.")
    assert "Not enough deposits" not in text and "Try again" in text
    only_early = {**empty, "assets": [{"asset": "CfF", "label": "CFE", "ftds": 1, "builds": [], "early": bb.answer()["assets"][2]["early"]}]}
    p = ui(data=only_early)
    assert "Early results are below." in _state(p, "Not enough deposits yet")
    assert p.locator(".bb-early .bb-row").count() == 1 and p.locator(".bb-card").count() == 1
    p = ready(ui(data={**bb.answer(), "incomplete": True}))
    assert "This list may be incomplete." in p.locator(".bb.active [data-bb=state]").inner_text() and names(p)[:2] == ["b1", "b2"]


def test_a_failure_says_so_and_try_again_loads_the_list(ui):
    p = ui(status=500)
    assert "Try again" in _state(p, "Best builds could not be read.")
    p.double.status = 200
    p.click('[data-bb-act="retry"]')
    ready(p)
    assert p.locator(".bb.active .bb-msg").count() == 0


def test_loading_is_shown_before_the_answer(ui):
    p = ui(view="workbench")
    p.evaluate("window.__f = window.fetch; window.fetch = (u, o) => String(u).startsWith('/api/best-builds') ? new Promise(go => { window.__go = () => go(window.__f(u, o)); }) : window.__f(u, o);")
    p.click(f'.sidebar-link[data-view="country-{bb.CID}-builds"]')
    assert "Loading best builds" in _state(p, "Loading best builds")
    p.evaluate("window.__go()")
    ready(p)


def test_a_link_created_in_the_builder_goes_to_the_asset_link_the_person_is_in(ui):
    p = ready(ui())
    _two(p)
    p.select_option('[data-bb-act="account"]', bb.ACCOUNT)
    p.focus('[data-bb-link="PeF"]')
    form = "Array.from(document.querySelectorAll('form.open-account-form')).find(x => x.querySelector('[name=\"account_label\"]').value === '%s')"
    assert p.evaluate(f"(cbCampLink.markedIn({form % bb.ACCOUNT}) || {{dataset: {{}}}}).dataset.bbLink") == "PeF"
    assert p.evaluate(f"cbCampLink.markedIn({form % bb.OTHER})") is None


def test_the_page_works_with_the_keyboard(ui):
    p = ready(ui())
    p.focus('[data-bb-tick="b1"]')
    p.keyboard.press("Space")
    assert p.is_checked('[data-bb-tick="b1"]') and p.evaluate("document.activeElement.dataset.bbTick") == "b1"
    p.keyboard.press("Tab")
    p.keyboard.press("Enter")
    assert p.locator('[data-bb-open="b1"]').get_attribute("aria-expanded") == "true"
    assert p.evaluate("document.activeElement.dataset.bbOpen") == "b1"
    p.focus('.bb-panel [data-bb-act="next"]')
    p.keyboard.press("Enter")
    assert "Ad 2 of 2" in p.locator(".bb-panel").inner_text()


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("width", [390, 1280, 1920])
def test_nothing_overflows_or_overlaps_at_any_width(ui, width, theme):
    p = ready(ui(width=width, theme=theme))
    p.click('[data-bb-open="b1"]')
    _two(p)
    for beside in (False, True):
        if beside:
            p.evaluate("cbDrawer.open()")
        p.wait_for_timeout(250)
        got = p.evaluate("""() => {
          const root = document.querySelector('.bb.active'), R = root.getBoundingClientRect(), bad = [];
          root.querySelectorAll('*').forEach(e => { const r = e.getBoundingClientRect(); if (r.width && r.right > R.right + 1) bad.push(e.className || e.tagName); });
          root.querySelectorAll('.bb-row').forEach(row => {
            const c = Array.from(row.children).map(x => x.getBoundingClientRect()).filter(x => x.width);
            c.forEach((a, i) => c.slice(i + 1).forEach(b => { if (a.right > b.left + 1 && b.right > a.left + 1 && a.bottom > b.top + 1 && b.bottom > a.top + 1) bad.push('overlap'); }));
            row.querySelectorAll('.bb-who, .bb-who *').forEach(n => { if (n.getBoundingClientRect().right > row.children[0].getBoundingClientRect().right + 1) bad.push('name over numbers'); });
            row.querySelectorAll('.bb-n').forEach(n => { if (n.scrollWidth > n.clientWidth + 1) bad.push('cut ' + n.textContent); });
          });
          const list = root.querySelector('.bb-card').getBoundingClientRect(), panel = root.querySelector('.bb-panel').getBoundingClientRect();
          return { bad: bad.slice(0, 5), page: document.documentElement.scrollWidth <= innerWidth, under: panel.top >= list.bottom - 1 };
        }""")
        assert got["bad"] == [] and got["page"], (beside, got)
        if width == 390:
            assert got["under"], "on a phone the panel is under the table"
        elif width == 1920 and not beside:
            assert not got["under"]

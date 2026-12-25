"""ACL-3535: страница Best builds на данных контракта ACL-3534 (двойник в best_builds_double)."""
from __future__ import annotations

import json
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
        for k in ("status", "data", "form_status", "form", "templates"):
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


MARKS = """(() => Array.from(document.querySelectorAll('.cb-slot')).map(s => Array.from(s.querySelectorAll('.cb-field-error'))
  .map(e => (e.name || e.className).replace(/^camp_\\d+_/, '').replace(/ ?cb-field-error/, '')).sort()))()"""
RULES = "(cta) => { window.ACL_FB_BACKEND = 'api'; window.CB_PREFLIGHT_RULES = {consts: {allowed_cta: cta}, rules: []}; }"
LINES = "(i) => cbTree.auditLines(document.querySelectorAll('.cb-slot')[i]).filter(x => /language/i.test(x.label)).map(x => [x.label, x.status])"


def _use(p, bid="b1", account=bb.ACCOUNT, link=None):
    p.click(f'[data-bb-show="{bid}"]')
    p.select_option('[data-bb-act="account"]', account)
    if link:
        p.locator(".bb-link").first.fill(link)
    p.click(".bb-use")
    p.wait_for_selector(".bb-note.bb-good, .bb-note.bb-bad")
    return p.locator(".bb-panel [role=status]").inner_text()


def _cards(p, account=bb.ACCOUNT):
    return dict(p.evaluate(SLOTS))[account]


def _gap_form(**fields):
    got = bb.form("b1")
    got["form"]["fields"].update({"adset_count": "2", "adset_1_language": "", "adset_1_targeting": "Broad", "ad_1_adset": "1", **fields})
    got["form"]["shown"]["adset_1_targeting"] = "Broad"
    got["missing"] = ["adset_1_language", "ad_1_creative_file"]
    got["form"]["fields"]["ad_1_creative_file"] = ""
    return got


def _reopen(p, count=1):
    """The draft is saved and the page starts again; the first campaign is opened."""
    p.wait_for_timeout(500)
    p.evaluate("cbKeep.save()")
    p.reload()
    p.wait_for_function(f"document.querySelectorAll('.cb-slot').length === {count}")
    p.evaluate("cbDrawer.open(); cbTree.open(document.querySelector('.cb-slot').dataset.cbdId)")


@pytest.mark.parametrize("build, account, kept", [("USD", "USD", True), ("EUR", "EUR", True), ("CLP", "USD", False), (None, "USD", False), ("USD", "", False)])
def test_the_budget_is_kept_only_in_the_same_known_currency(ui, build, account, kept):
    data = bb.answer()
    data["assets"][0]["builds"][0]["budget"].update(amount=200000, currency=build)
    got = bb.form("b1")
    got["form"]["fields"].update(budget="200000", adset_1_budget="70000", adset_count="2")
    p = ready(ui(data=data, form=got))
    p.evaluate("([a, c]) => { window.CB_ACCOUNT_FACTS = {[a]: {currency: c}}; }", [bb.ACCOUNT, account])
    shown = {"USD": "$200,000 / day", None: "· 200,000 / day"}.get(build, f"{build} 200,000 / day")
    assert shown in p.locator('[data-bb-row="b1"]').first.inner_text()
    note = _use(p)
    assert _cards(p)[0]["budget"] == ("200000" if kept else "")
    assert "70000" not in str(_cards(p)) or kept
    assert ("fill in budget" in note) is not kept and p.evaluate(MARKS) == [[] if kept else ["budget"]]


def _bid(p):
    return p.evaluate("""() => { const s = document.querySelector('.cb-slot'), v = n => s.querySelector('[name$="_' + n + '"]').value;
      return [v('bid_strategy'), v('target_cpa')]; }""")


def _capped(strategy="COST_CAP", target="20.5", currency="EUR", missing=()):
    data, got = bb.answer(), bb.form("b1")
    first = data["assets"][0]["builds"][0]
    first["budget"].update(currency=currency)
    first.update(bid_strategy=strategy or None, target_cpa=float(target) if target else None)
    got["form"]["fields"].update(bid_strategy=strategy, target_cpa=target)
    got["missing"] = list(missing)
    return {"data": data, "form": got}


BID_LINES = "cbTree.auditLines(document.querySelector('.cb-slot')).filter(l => l.rule === 'target_cpa').map(l => [l.label, l.status, l.field.sel])"
BID_BLOCKS = "cbPreflight.blocks(cbTree.auditLines(document.querySelector('.cb-slot')).filter(l => l.rule === 'target_cpa'))"


def test_use_build_restores_target_cpa_in_the_same_currency(ui):
    p = ready(ui(**_capped()))
    p.evaluate("a => { window.CB_ACCOUNT_FACTS = {[a]: {currency: 'EUR'}}; window.ACL_FB_BACKEND = 'api'; }", bb.ACCOUNT)
    assert "Target CPA EUR 20.5" in p.locator('[data-bb-row="b1"]').first.inner_text()
    assert "Target CPA" not in _use(p) and _bid(p) == ["COST_CAP", "20.5"]
    assert p.evaluate(MARKS) == [[]] and p.evaluate(BID_LINES) == []


@pytest.mark.parametrize("build, account", [("CLP", "EUR"), (None, "EUR"), ("EUR", "")])
def test_target_cpa_of_another_or_unknown_currency_is_asked_for(ui, build, account):
    p = ready(ui(**_capped(currency=build)))
    p.evaluate("([a, c]) => { window.CB_ACCOUNT_FACTS = {[a]: {currency: c}}; window.ACL_FB_BACKEND = 'api'; }", [bb.ACCOUNT, account])
    note = _use(p)
    assert "Target CPA" in note and "budget" in note
    assert _bid(p) == ["COST_CAP", ""] and p.evaluate(MARKS) == [["budget", "target_cpa"]]
    assert p.evaluate(BID_LINES) == [["Enter a positive Target CPA", "error", '[name$="_target_cpa"]']] and p.evaluate(BID_BLOCKS)
    _reopen(p)
    p.evaluate("window.ACL_FB_BACKEND = 'api'")
    assert _bid(p) == ["COST_CAP", ""] and p.evaluate(MARKS) == [["budget", "target_cpa"]]
    p.locator('.cb-slot [name$="_target_cpa"]:visible').fill("15")
    p.wait_for_function("!document.querySelector('.cb-slot [name$=\"_target_cpa\"]').classList.contains('cb-field-error')")
    assert p.evaluate(MARKS) == [["budget"]] and p.evaluate(BID_LINES) == []


def test_choosing_highest_volume_answers_a_missing_target(ui):
    p = ready(ui(**_capped(target="", missing=["target_cpa"])))
    assert "Target CPA" in _use(p) and "target_cpa" in p.evaluate(MARKS)[0]
    p.locator('.cb-slot [name$="_bid_strategy"]:visible').select_option("LOWEST_COST_WITHOUT_CAP")
    p.wait_for_function("!document.querySelector('.cb-slot [name$=\"_target_cpa\"]').classList.contains('cb-field-error')")
    assert "target_cpa" not in p.evaluate(MARKS)[0]


def test_an_unknown_strategy_blocks_publish_and_never_becomes_highest_volume(ui):
    p = ready(ui(**_capped(strategy="", target="", currency="USD", missing=["bid_strategy"])))
    assert "fill in bid strategy" in _use(p)
    for _ in range(2):                                                       # и после перезагрузки черновика
        p.evaluate("window.ACL_FB_BACKEND = 'api'")
        assert _bid(p) == ["", ""] and p.evaluate(MARKS) == [["bid_strategy"]]
        assert p.evaluate(BID_LINES) == [["Choose Highest volume or Target CPA", "error", '[name$="_bid_strategy"]']] and p.evaluate(BID_BLOCKS)
        _reopen(p)
    p.evaluate("window.ACL_FB_BACKEND = 'api'")
    p.locator('.cb-slot [name$="_bid_strategy"]:visible').select_option("LOWEST_COST_WITHOUT_CAP")
    p.wait_for_function("!document.querySelector('.cb-slot [name$=\"_bid_strategy\"]').classList.contains('cb-field-error')")
    assert p.evaluate(BID_LINES) == [] and p.evaluate(MARKS) == [[]]


def test_gaps_stay_after_a_reload_and_in_a_copy_until_they_are_filled(ui):
    p = ready(ui(form=_gap_form()))
    assert "fill in language (ad set 2), creative file (ad 2)" in _use(p)
    gaps = ["adset_1_language", "cb-sel-text cb-creative-search"]
    assert p.evaluate(MARKS) == [gaps]
    whole = p.evaluate("cbKeep.digest(cbKeep.reference(document.querySelector('.cb-slot')))")
    _reopen(p)
    assert p.evaluate(MARKS) == [gaps]
    p.evaluate("cbDuplicateSlot(document.querySelector('.cb-slot'))")
    p.wait_for_function("document.querySelectorAll('.cb-slot').length === 2")
    p.evaluate("cbTree.open(document.querySelectorAll('.cb-slot')[1].dataset.cbdId)")
    p.wait_for_function("document.querySelectorAll('.cb-slot')[1].querySelectorAll('.cb-field-error').length === 2")
    assert p.evaluate(MARKS)[1] == gaps
    # filling the copy leaves the original's gaps alone; an emptied field is a gap again while the person is in it
    lang = "document.querySelectorAll('.cb-slot')[1].querySelector('[name$=\"_adset_1_language\"]')"
    put = "([v, n]) => { const e = %s; e.value = v; e.dispatchEvent(new Event(n, {bubbles: true})); }" % lang
    for text, marked in (("Span", False), ("", True), ("Spanish", False)):
        p.evaluate(put, [text, "input"])
        p.wait_for_function(f"{lang}.classList.contains('cb-field-error') === {str(marked).lower()}")
    p.evaluate(put, ["Spanish", "change"])
    p.wait_for_function("!cbKeep.readSlot(document.querySelectorAll('.cb-slot')[1]).fields.unfilled.includes('language')")
    first, second = _cards(p)
    assert "adset_1_language" in first["unfilled"] and list(json.loads(second["unfilled"])) == ["ad_1_creative_file"]
    assert p.evaluate("cbKeep.digest(cbKeep.reference(document.querySelector('.cb-slot')))") == whole, "the note about gaps is not content"
    _reopen(p, 2)
    assert p.evaluate("cbUnfilled.lines(document.querySelectorAll('.cb-slot')[1]).length") == 0


def test_a_currency_is_shown_as_text(ui):
    data = bb.answer()
    data["assets"][0]["builds"][0]["budget"]["currency"] = '<img src=x onerror="window.__x=1">'
    p = ready(ui(data=data))
    row = p.locator('[data-bb-row="b1"]').first
    assert "<img src=x" in row.inner_text() and row.locator('img[src="x"]').count() == 0 and p.evaluate("window.__x") is None


def test_an_unknown_language_does_not_promise_the_one_of_ad_set_1(ui):
    p = ready(ui(form=_gap_form()))
    _use(p)
    lang = "document.querySelector('[name$=\"_adset_1_language\"]')"
    look = f"[{lang}.placeholder, {lang}.title]"
    unknown = ["Unknown, fill in", "The saved build does not have the language of this ad set. Fill it in."]
    assert p.evaluate(look) == unknown
    p.evaluate("(() => { const id = cbTree.active().id; cbTree.close(); cbTree.open(id); })()")
    assert p.evaluate(look) == unknown
    p.evaluate("(() => { const e = %s; e.value = 'Spanish'; e.dispatchEvent(new Event('change', {bubbles: true})); })()" % lang)
    p.wait_for_function(f"{lang}.placeholder === 'Same as ad set 1' && {lang}.title.includes('Leave empty to skip the Language step')")


def test_a_right_value_is_confirmed_by_typing_it_again_or_leaving_the_field(ui):
    got = _gap_form()
    got["missing"] = ["age", "budget", "adset_1_language", "ad_0_creative_file_vertical"]
    got["form"]["fields"]["ad_0_creative_file_vertical"] = ""
    p = ready(ui(form=got))
    p.evaluate(RULES, {})
    _use(p)
    left = "Object.keys(JSON.parse(document.querySelector('.cb-slot .cb-unfilled').value || '{}')).sort().join()"
    assert p.evaluate(left) == "ad_0_creative_file_vertical,adset_1_language,age,budget"
    level = lambda name: p.locator(f'[data-act="level"][data-level="{name}"]:visible').first.click()  # noqa: E731
    level("adset")
    p.click('.cb-slot [name="camp_0_age"]')                       # shown right and left as it is
    level("campaign")
    p.wait_for_function(left + " === 'ad_0_creative_file_vertical,adset_1_language,budget'")
    p.click('.cb-slot [name="camp_0_budget"]')
    p.keyboard.press("Control+A")
    p.keyboard.type("50")                                          # the same value again
    level("adset")
    p.wait_for_function(left + " === 'ad_0_creative_file_vertical,adset_1_language'")
    p.locator('[data-act="pick-set"][data-set="1"]:visible').first.click()
    p.click('.cb-slot [name="camp_0_adset_1_language"]')          # left empty: still unknown
    p.locator('[data-act="pick-set"][data-set="0"]:visible').first.click()
    level("ad")
    p.locator(".cb-slot .cb-vertical-search:visible").first.click()
    level("adset")                                                 # an optional file may stay empty
    p.wait_for_function(left + " === 'adset_1_language'")
    assert p.evaluate(MARKS) == [["adset_1_language"]]


def test_damaged_and_fieldless_gaps_do_not_break_or_block_a_card(ui):
    p = ready(ui())
    _use(p)
    p.evaluate(RULES, {})
    p.evaluate("""() => { const s = document.querySelector('.cb-slot'), d = cbKeep.readSlot(s);
      d.fields.unfilled = JSON.stringify({'a"] , [x\\\\': '', adset_7_language: '', ad_9_creative_file: '', budget: 3}); cbKeep.writeSlot(s, d); }""")
    assert p.evaluate(LINES, 0) == [] and p.evaluate(MARKS) == [[]]
    p.evaluate("cbDuplicateSlot(document.querySelector('.cb-slot'))")
    assert p.evaluate("document.querySelectorAll('.cb-slot').length") == 2


@pytest.mark.parametrize("kind", ["daily", "lifetime"])
def test_an_emptied_budget_is_asked_for_by_the_real_publish_check(ui, kind):
    from src.fb_api import preflight_rules as pf

    data = bb.answer()
    data["assets"][0]["builds"][0]["budget"].update(currency="EUR", type=kind)
    p = ready(ui(data=data, form=_gap_form(budget_type=kind)))
    p.evaluate("r => { window.ACL_FB_BACKEND = 'api'; window.CB_PREFLIGHT_RULES = r; }", pf.export_rules())
    assert "budget" in _use(p)
    p.evaluate("cbTree.refreshAudit()")
    p.wait_for_selector(".cbd-gate-fix")
    fixes = p.locator(".cbd-gate-fix").all_inner_texts()
    assert "Enter a budget" in fixes and "Fill in the language of ad set 2" in fixes, fixes
    assert p.evaluate("cbPreflight.blocks(cbTree.auditLines(document.querySelector('.cb-slot')))")


def test_a_card_without_gaps_keeps_the_same_draft_record(ui):
    p = ready(ui())
    _use(p)
    p.evaluate("cbKeep.save()")
    assert "unfilled" not in _cards(p)[0]
    assert "unfilled" not in p.evaluate("Object.values(localStorage).join('')")


def test_an_unknown_language_is_a_line_of_the_publish_check(ui):
    p = ready(ui(form=_gap_form()))
    _use(p)
    p.evaluate(RULES, {})
    assert p.evaluate(LINES, 0) == [["Fill in the language of ad set 2", "error"]]
    assert p.evaluate("cbPreflight.blocks(cbTree.auditLines(document.querySelector('.cb-slot')))")
    posted = p.evaluate("Array.from(new FormData(document.querySelector('.cb-slot').closest('form')).keys()).filter(k => /unfilled/.test(k))")
    assert posted == [], "the note does not go to the server with the campaign"
    p.evaluate("(() => { const e = document.querySelector('[name$=\"_adset_1_language\"]'); e.value = 'Spanish'; e.dispatchEvent(new Event('change', {bubbles: true})); })()")
    assert p.evaluate(LINES, 0) == []


def test_gaps_follow_their_ad_and_their_ad_set(ui):
    p = ready(ui(form=_gap_form()))
    _use(p)
    keys = "Object.keys(JSON.parse(document.querySelector('.cb-slot .cb-unfilled').value || '{}')).sort()"
    p.evaluate("cbDuplicateAd(document.querySelectorAll('.cb-slot .cb-ad-row')[1].firstElementChild)")
    assert p.evaluate(keys) == ["ad_1_creative_file", "ad_2_creative_file", "adset_1_language"]
    p.evaluate("cbRemoveAd(document.querySelectorAll('.cb-slot .cb-ad-row')[0].firstElementChild)")
    assert p.evaluate(keys) == ["ad_0_creative_file", "ad_1_creative_file", "adset_1_language"], "another ad was removed: the marks move with theirs"
    p.wait_for_function("document.querySelectorAll('.cb-slot .cb-creative-search.cb-field-error').length === 2")
    p.evaluate("cbRemoveAd(document.querySelectorAll('.cb-slot .cb-ad-row')[1].firstElementChild)")
    assert p.evaluate(keys) == ["ad_0_creative_file", "adset_1_language"]
    p.evaluate("cbCopyAdset(document.querySelector('.cb-slot'), 1)")
    assert p.evaluate(keys) == ["ad_0_creative_file", "ad_1_creative_file", "adset_1_language", "adset_2_language"]
    p.evaluate("cbRemoveAdset(document.querySelector('.cb-slot'), 1)")
    assert p.evaluate(keys) == ["ad_0_creative_file", "adset_1_language"], "ad set 3 became ad set 2"
    assert p.evaluate("cbUnfilled.lines(document.querySelector('.cb-slot')).map(x => x.label)") == ["Fill in the language of ad set 2"]


@pytest.mark.parametrize("key, value", [("b1", None), ("b1", 11)])
def test_a_list_that_arrives_while_a_link_is_typed_leaves_the_caret(ui, key, value):
    p = ready(ui())
    p.check(f'[data-bb-tick="{key}"]')
    p.evaluate("""() => { const n = Date.now, f = window.fetch; Date.now = () => n() + 11 * 60000;
      window.fetch = (u, o) => String(u).startsWith('/api/best-builds') ? new Promise(go => { window.__go = () => go(f(u, o)); }) : f(u, o); }""")
    p.click(f'.sidebar-link[data-view="country-{bb.CID}-workbench"]')
    p.click(f'.sidebar-link[data-view="country-{bb.CID}-builds"]')
    p.click('[data-bb-link="PeF"]')
    p.keyboard.type("https://ab.example")
    if value is not None:
        p.evaluate("v => document.activeElement.setSelectionRange(v - 1, v)", value)
    asked = len(p.double.asked)
    p.evaluate("window.__old = document.querySelector('.bb-table'); window.__go()")
    p.wait_for_function("document.querySelector('.bb-table') !== window.__old")
    p.keyboard.type("cd")
    assert len(p.double.asked) == asked + 1
    assert p.input_value('[data-bb-link="PeF"]') == ("https://ab.examplecd" if value is None else "https://abcdexample")


def test_another_account_starts_without_the_link(ui):
    p = ready(ui())
    _two(p)                                                # typed before an account is chosen: kept for the first one
    p.select_option('[data-bb-act="account"]', bb.ACCOUNT)
    assert p.input_value('[data-bb-link="PeF"]') == PEMEX
    p.select_option('[data-bb-act="account"]', bb.OTHER)
    assert p.input_value('[data-bb-link="PeF"]') == p.input_value('[data-bb-link="ArF"]') == ""
    p.click(".bb-use")
    p.wait_for_selector(".bb-note.bb-good")
    assert [c.get("tracking_link") for c in _cards(p, bb.OTHER)] == [None, None]


def _template_form(source="template"):
    got = bb.form("b1")
    got["form"]["fields"].update({"destination": "instant_form", "ad_0_form_source": "template", "ad_0_form_template": "mine",
                                  "ad_1_form_source": source, "ad_1_form_template": "theirs"})
    return got


@pytest.mark.parametrize("source, named", [("template", True), ("existing", False)])
def test_a_form_template_of_another_library_is_asked_for(ui, source, named):
    p = ready(ui(form=_template_form(source), templates=[{"id": "mine", "name": "Mine"}]))
    note = _use(p)
    [card] = _cards(p)
    assert (card["ad_0_form_template"], card["ad_1_form_template"]) == ("mine", "")
    assert ("form template (ad 2)" in note) is named and "(ad 1)" not in note
    marked = p.locator(".cb-slot .cb-form-template-select").evaluate_all("els => els.map(e => e.classList.contains('cb-field-error'))")
    assert marked == [False, named]


def test_an_unreadable_template_library_adds_nothing(ui):
    p = ready(ui(form=_template_form(), templates=None))
    assert "Your form templates could not be read. Try again." in _use(p) and _cards(p) == []


def test_a_template_library_that_never_answers_gives_the_button_back(ui):
    p = ready(ui(form=_template_form()))
    p.evaluate("() => { const real = AbortSignal.timeout.bind(AbortSignal); AbortSignal.timeout = () => real(300); }")
    p.route("**/api/form-templates", lambda r: None)
    assert "Your form templates could not be read. Try again." in _use(p) and _cards(p) == []
    assert p.locator(".bb-use").is_enabled()


@pytest.mark.parametrize("broken", ["writeSlot", "cbAddSlot"])
def test_a_card_that_fails_is_named_and_a_retry_adds_only_it(ui, broken):
    p = ready(ui())
    _two(p)
    p.select_option('[data-bb-act="account"]', bb.ACCOUNT)
    p.evaluate("""(what) => { const host = what === 'writeSlot' ? cbKeep : window, real = host[what]; let n = 0;
      host[what] = function () { n += 1; if (what === 'cbAddSlot') real.apply(this, arguments);
        if (n === 2) { host[what] = real; throw new Error('boom'); } if (what !== 'cbAddSlot') return real.apply(this, arguments); }; }""", broken)
    p.click(".bb-use")
    p.wait_for_selector(".bb-note.bb-bad")
    note = p.locator(".bb-panel [role=status]").inner_text()
    assert f"Not added: MX_ArF_All_Image_Investors_40_{TODAY}. Try again." in note and "Added 1 campaign to" in note
    assert [c["ad_0_creative_file"] for c in _cards(p)] == ["calc_01.png"], "no half-filled card stays"
    assert p.evaluate("Array.from(document.querySelectorAll('[data-bb-tick]:checked')).map(e => e.dataset.bbTick)") == ["b4"]
    p.click(".bb-use")
    p.wait_for_function("!document.querySelector('.bb-note.bb-bad') && document.querySelector('.bb-note.bb-good')")
    assert [c["ad_0_creative_file"] for c in _cards(p)] == ["calc_01.png", "inv.png"]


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

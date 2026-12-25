"""ACL-3150: a just-duplicated card is tinted until its first edit; a copy drops " copy N" once a name parameter changes.

Настоящий билдер в офлайн-Chromium (страница целиком). Решения владельца (2026-12-09, план ACL-3150):
- Part A: копия объявления, набора или кампании (⧉ в карточке, ⧉ в рейле, «Copy ad set») подсвечена до
  первой правки самой копии; правка оригинала или соседа подсветку не снимает; снятая не возвращается;
  в черновик и на сервер подсветка не попадает; перенос в другой аккаунт (cbMove) не подсвечивается.
- Part B: копия кампании, у которой поменяли параметр имени (таргетинг, ОС, возраст, ассет, тип
  объявления), теряет « copy N» - если новое имя ни с кем не совпадает и под старым она не уходила в
  Publish (ACL-3131 sent_as). Правка оригинала номер копии не трогает.
"""
from __future__ import annotations

import json
import os
import socket
import sys
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_builder_per_account import _render  # noqa: E402
from test_drawer_review_browser import OFFLINE_FILES, add  # noqa: E402


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """Только loopback: тест не ходит в сеть и не резолвит имена (браузер отвечает из route)."""
    real = socket.create_connection

    def guard(address, *args, **kwargs):
        host = address[0] if isinstance(address, tuple) else address
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise OSError("network blocked in ACL-3150 tests: " + str(host))
        return real(address, *args, **kwargs)

    monkeypatch.setattr(socket, "create_connection", guard)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: (_ for _ in ()).throw(OSError("dns blocked")))


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch(executable_path=os.environ.get("ACL_BROWSER_EXECUTABLE") or None)
        yield b
        b.close()


def _open(browser, html=None):
    ctx = browser.new_context()
    p = ctx.new_page()
    errors: list[str] = []
    warns: list[str] = []
    p.on("pageerror", lambda e: errors.append(str(e)))
    p.on("console", lambda m: warns.append(m.text) if m.type == "warning" else None)
    html = html or _render({"Demo": [], "Other": []})

    def route(r):
        if r.request.resource_type == "document":
            r.fulfill(content_type="text/html", body=html)
            return
        r.fulfill(json={"files": OFFLINE_FILES, "texts": [], "rows": [], "profiles": [], "waiting": False})

    p.route("**/*", route)
    p.goto("http://acl.test/")
    p.evaluate("cbDrawer.open()")
    return ctx, p, errors, warns


@pytest.fixture
def page(browser):
    ctx, p, errors, warns = _open(browser)
    p._acl_warns = warns
    yield p
    assert not errors, errors
    ctx.close()


# ── помощники ─────────────────────────────────────────────────────────────

FORM = "Array.from(document.querySelectorAll('form.open-account-form')).find(x => x.querySelector('[name=\"account_label\"]').value === 'Demo')"
SLOTS = "(" + FORM + ").querySelectorAll('.cb-slot')"


def _seed(p, account=0, count=1, ads=1):
    add(p, account=account, count=count)
    p.evaluate(
        """([account, ads]) => {
          const f = document.querySelectorAll('form.open-account-form')[account];
          f.querySelectorAll('.cb-slot').forEach((s, c) => {
            cbEditors.mount(s);
            for (let i = 1; i < ads; i++) cbAddAd(s.querySelector('.cb-add-btn-sm'));
            s.querySelectorAll('.cb-ad-row').forEach((r, a) => {
              r.querySelector('input[name$="_creative_file"]').value = 'offline-' + (c * 10 + a) + '.png';
            });
          });
          document.querySelectorAll('.cb-slot').forEach(s => cbUpdateName(s));
        }""",
        [account, ads],
    )
    p.evaluate("cbTree.paint()")


def _settle(p):
    p.wait_for_timeout(300)


def _names(p):
    return p.evaluate("Array.from(" + SLOTS + ").map(s => s.querySelector('.cb-name-hidden').value)")


def _fresh(p, sel=".cb-slot"):
    """Подсветка по карточкам формы Demo: [True/False, ...]."""
    return p.evaluate("(sel) => Array.from((" + FORM + ").querySelectorAll(sel)).map(e => e.classList.contains('cb-fresh'))", sel)


def _card_dup(p, n=0):
    p.evaluate("(n) => { const s=" + SLOTS + "[n]; cbEditors.mount(s); cbDuplicateCampaign(s.querySelector('.cb-dup-slot-btn')); }", n)
    _settle(p)


def _ad_dup(p, slot=0, row=0):
    p.evaluate("([s, r]) => { const slot=" + SLOTS + "[s]; cbEditors.mount(slot); cbDuplicateAd(slot.querySelectorAll('.cb-ad-row')[r].querySelector('.cb-dup-ad-btn')); }", [slot, row])
    _settle(p)


def _edit(p, js_target, value, event="input"):
    """Правка поля так, как её видят слушатели страницы: значение + событие (не доверенное)."""
    p.evaluate(
        """([expr, value, event]) => { const slot=eval(expr).closest('.cb-slot'); if(slot) cbEditors.mount(slot); const el = eval(expr);
          if (el.type === 'radio' || el.type === 'checkbox') el.checked = true; else el.value = value;
          el.dispatchEvent(new Event(event, { bubbles: true })); }""",
        [js_target, value, event],
    )


def _set_targeting(p, n, code):
    p.evaluate("([n, code]) => { const s = " + SLOTS + "[n]; s.querySelector('.cb-targeting-search').value = code; cbUpdateName(s); }", [n, code])


def _rail_fresh(p):
    return p.evaluate("Array.from(document.querySelectorAll('#cbd-body .cbd-camp')).map(c => c.classList.contains('cbd-fresh'))")


# ── Part A: подсветка копии ──────────────────────────────────────────────

def test_ad_copy_tinted_original_not(page):
    _seed(page, ads=1)
    _ad_dup(page)
    assert _fresh(page, ".cb-ad-row") == [False, True]
    assert _fresh(page) == [False], "копия объявления не подсвечивает кампанию"


def test_typed_edit_clears(page):
    _seed(page)
    _card_dup(page)
    page.locator("#cbd-body .cbd-camp").nth(1).locator(".cbd-camp-row").click()   # копия открывается в ящике
    _settle(page)
    assert _fresh(page) == [False, True], "открыть карточку - не правка"
    field = page.locator(".cbd-host .cb-slot.cb-fresh:not([hidden]) [name$='_asset']")
    field.click()
    page.keyboard.press("End")
    page.keyboard.type("1")
    assert _fresh(page) == [False, False]
    _settle(page)
    assert _rail_fresh(page) == [False, False]

def test_untrusted_value_change_clears(page):
    _seed(page)
    _ad_dup(page)
    _edit(page, SLOTS + "[0].querySelectorAll('.cb-ad-row')[1].querySelector('input[name$=\"_creative_file\"]')", "other.png")
    assert _fresh(page, ".cb-ad-row") == [False, False]


def test_select_edit_clears(page):
    _seed(page)
    _ad_dup(page)
    sel = SLOTS + "[0].querySelectorAll('.cb-ad-row')[1].querySelector('select[name$=\"_form_source\"]')"
    other = page.evaluate("(() => { const el = " + sel + "; return Array.from(el.options).map(o => o.value).find(v => v !== el.value); })()")
    assert other
    _edit(page, sel, other, "change")
    assert _fresh(page, ".cb-ad-row") == [False, False]


def test_radio_edit_clears(page):
    _seed(page)
    _card_dup(page)
    _edit(page, "Array.from(" + SLOTS + "[1].querySelectorAll('.cb-ad-row')[0].querySelectorAll('input[type=radio][name$=\"_creative_type\"]')).find(r => !r.checked)", "", "change")
    assert _fresh(page) == [False, False]


def test_dropdown_pick_clears(page):
    _seed(page)
    _card_dup(page)
    picked = page.evaluate(
        """() => { const s = """ + SLOTS + """[1];
              cbEditors.mount(s);
              const wrap = s.querySelector('input[name$="_os"]').closest('.cb-sel-wrap');
          const cur = wrap.querySelector('input[type=hidden]').value;
          const opt = Array.from(wrap.querySelectorAll('.cb-sel-opt')).find(o => o.dataset.val && o.dataset.val !== cur);
          opt.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true }));
          return wrap.querySelector('input[type=hidden]').value !== cur; }"""
    )
    assert picked
    assert _fresh(page) == [False, False]


def test_edit_in_original_or_sibling_keeps_tint(page):
    _seed(page, ads=2)
    _ad_dup(page, row=0)
    _edit(page, SLOTS + "[0].querySelectorAll('.cb-ad-row')[0].querySelector('input[name$=\"_creative_file\"]')", "orig.png")
    _edit(page, SLOTS + "[0].querySelectorAll('.cb-ad-row')[2].querySelector('input[name$=\"_creative_file\"]')", "sib.png")
    assert _fresh(page, ".cb-ad-row") == [False, True, False]


def test_tint_survives_rerender(page):
    _seed(page)
    _card_dup(page)
    page.evaluate("() => { " + SLOTS + ".forEach(s => cbUpdateName(s)); cbTree.paint(); }")
    _settle(page)
    assert _fresh(page) == [False, True]
    assert _rail_fresh(page) == [False, True]


def test_cleared_for_good(page):
    _seed(page)
    _ad_dup(page)
    target = SLOTS + "[0].querySelectorAll('.cb-ad-row')[1].querySelector('input[name$=\"_creative_file\"]')"
    old = page.evaluate(target + ".value")
    _edit(page, target, "x.png")
    _edit(page, target, old)
    assert _fresh(page, ".cb-ad-row") == [False, False]


def test_tint_never_saved(page):
    _seed(page)
    _card_dup(page)
    page.evaluate("cbKeep.save && cbKeep.save()")
    _settle(page)
    local = page.evaluate("localStorage.getItem('acl.builder.v2') || ''")
    assert "fresh" not in local
    keys = page.evaluate("Array.from(new FormData(" + FORM + ").keys()).join(' ')")
    assert "fresh" not in keys


def test_campaign_copy_tinted_all_entry_points(page):
    _seed(page)
    _card_dup(page)
    assert _fresh(page) == [False, True]
    page.locator("#cbd-body .cbd-camp").nth(0).locator(".cbd-camp-dup").click()
    _settle(page)
    assert _fresh(page) == [False, True, True]
    assert _rail_fresh(page) == [False, True, True]


def test_campaign_edit_in_ad_clears_campaign_tint(page):
    _seed(page)
    _card_dup(page)
    _edit(page, SLOTS + "[1].querySelector('.cb-ad-row input[name$=\"_creative_file\"]')", "other.png")
    assert _fresh(page) == [False, False]
    _settle(page)
    assert _rail_fresh(page) == [False, False]


def test_adset_copy_tints_section_and_its_ads(page):
    _seed(page, ads=2)
    page.evaluate("cbCopyAdset(" + SLOTS + "[0], 0)")
    _settle(page)
    assert _fresh(page, ".cb-adset-sec") == [False, True]
    assert sorted(_fresh(page, ".cb-ad-row")) == [False, False, True, True]
    _edit(page, SLOTS + "[0].querySelectorAll('.cb-adset-sec')[1].querySelector('[name]:not([type=hidden])') || " + SLOTS + "[0].querySelectorAll('.cb-ad-row.cb-fresh')[0].querySelector('input[name$=\"_creative_file\"]')", "zz")
    assert _fresh(page, ".cb-adset-sec") == [False, False]
    assert _fresh(page, ".cb-ad-row") == [False, False, False, False]


def test_empty_adset_copy_tints_blank_row(page):
    _seed(page)
    page.evaluate("() => { const s = " + SLOTS + "[0]; cbAddAdset(s, { noAd: true }); }")
    page.evaluate("cbCopyAdset(" + SLOTS + "[0], 1)")
    _settle(page)
    assert _fresh(page, ".cb-adset-sec") == [False, False, True]
    rows = page.evaluate("Array.from(" + SLOTS + "[0].querySelectorAll('.cb-ad-row')).filter(r => r.querySelector('input[name$=\"_adset\"]').value === '2').map(r => r.classList.contains('cb-fresh'))")
    assert rows == [True]


def test_ad_copy_inside_tinted_campaign(page):
    _seed(page)
    _card_dup(page)
    _ad_dup(page, slot=1)
    assert _fresh(page) == [False, True], "копия объявления - не правка кампании"
    _edit(page, SLOTS + "[1].querySelectorAll('.cb-ad-row')[1].querySelector('input[name$=\"_creative_file\"]')", "n.png")
    assert _fresh(page) == [False, False], "правка вложенной копии снимает и подсветку кампании"


def test_copy_to_and_drag_copy_not_tinted(page):
    _seed(page)
    page.evaluate("""async () => { const f = document.querySelectorAll('form.open-account-form');
      await cbMove.run({ kind: 'camp', slot: f[0].querySelector('.cb-slot'), destForm: f[1] }); }""")
    _settle(page)
    assert page.evaluate("document.querySelectorAll('.cb-slot.cb-fresh').length") == 0


def test_bookkeeping_events_keep_tint(page):
    _seed(page)
    _card_dup(page)
    # Служебные поля (номера, sent-as, собранное имя) и событие кода без смены значения - не правка.
    page.evaluate("""() => { const s = """ + SLOTS + """[1];
      ['.cb-copy-n', '.cb-twin-n', '.cb-twin-was', '.cb-sent-as', '.cb-name-hidden'].forEach(q => {
        const el = s.querySelector(q); if (el) el.dispatchEvent(new Event('input', { bubbles: true })); });
      ['_language', '_age', '_ad_0_creative_file'].forEach(f => {
        const el = s.querySelector('[name$="' + f + '"]'); el.dispatchEvent(new Event('change', { bubbles: true })); });
      cbCollectFormData(""" + FORM + """); cbUpdateName(s); }""")
    _settle(page)
    assert _fresh(page) == [False, True]


def test_click_without_change_keeps_tint(page):
    _seed(page)
    _card_dup(page)
    page.locator("#cbd-body .cbd-camp").nth(1).locator(".cbd-camp-row").click()
    _settle(page)
    page.mouse.click(5, 5)
    _settle(page)
    assert _fresh(page) == [False, True]


def test_rail_rename_clears_campaign_tint(page):
    _seed(page)
    _card_dup(page)
    page.evaluate("cbCommitCampaignName(" + SLOTS + "[1], 'Mine')")
    page.mouse.click(5, 5)
    _settle(page)
    assert _fresh(page) == [False, False]


def test_tint_visible_in_both_themes(page):
    _seed(page)
    _card_dup(page)
    for theme in ("light", "dark"):
        page.evaluate("(t) => document.documentElement.setAttribute('data-theme', t)", theme)
        bg = page.evaluate("Array.from(" + SLOTS + ").map(s => getComputedStyle(s).backgroundColor)")
        edge = page.evaluate("getComputedStyle(" + SLOTS + "[1]).boxShadow")
        assert bg[0] != bg[1], (theme, bg)
        assert edge and edge != "none", (theme, edge)
        sel = page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--adopy-selected-bg').trim()")
        assert sel not in bg[1] or not sel, "подсветка копии не цвет выбора"


def test_mark_failure_keeps_duplicate(page):
    _seed(page)
    page.evaluate("() => { window.cbFresh.mark = () => { throw new Error('boom'); }; }")
    _card_dup(page)
    _ad_dup(page)
    page.evaluate("cbCopyAdset(" + SLOTS + "[0], 0)")
    assert len(_names(page)) == 2
    assert _names(page)[1].endswith(" copy 1")
    assert any("ACL-3150 fresh copy" in w for w in page._acl_warns), page._acl_warns


def test_rail_paints_without_fresh(page):
    _seed(page)
    _card_dup(page)
    page.evaluate("() => { delete window.cbFresh; cbTree.paint(); }")
    _settle(page)
    assert len(_rail_fresh(page)) == 2


# ── Part B: « copy N» следует за параметрами имени ───────────────────────

def test_targeting_change_on_copy_drops_copy_suffix(page):
    _seed(page)
    base = _names(page)[0]
    _card_dup(page)
    assert _names(page) == [base, base + " copy 1"]
    _set_targeting(page, 1, "Zebra")
    names = _names(page)
    assert names[0] == base
    assert "Zebra" in names[1] and " copy " not in names[1], names
    assert page.evaluate(SLOTS + "[1].querySelector('.cb-copy-n').value") == ""


@pytest.mark.parametrize("field", ["age", "os", "asset", "ctype"])
def test_name_param_change_drops_suffix(page, field):
    _seed(page)
    _card_dup(page)
    before = _names(page)[1]
    changed = page.evaluate(
        """(field) => { const s = """ + SLOTS + """[1], i = s.dataset.idx;
          if (field === 'ctype') {
            const r = Array.from(s.querySelectorAll('input[type=radio][name="camp_' + i + '_ad_0_creative_type"]')).find(r => !r.checked);
            if (!r) return false; r.checked = true;
          } else {
            const el = s.querySelector('[name="camp_' + i + '_' + field + '"]');
            if (!el) return false;
            el.value = { age: '44', os: 'iOS', asset: 'Other asset' }[field];
          }
          cbUpdateName(s); return true; }""",
        field,
    )
    assert changed, field
    after = _names(page)[1]
    assert after != before
    assert " copy " not in after, (field, after)


def test_published_copy_keeps_number_on_targeting_change(page):
    _seed(page)
    _card_dup(page)
    page.evaluate("() => { const s = " + SLOTS + "[1]; s.querySelector('.cb-sent-as').value = s.querySelector('.cb-name-hidden').value; }")
    _set_targeting(page, 1, "Zebra")
    assert _names(page)[1].endswith(" copy 1"), _names(page)


def test_copy_number_survives_build_render_checkplan(page):
    _seed(page)
    base = _names(page)[0]
    _card_dup(page)
    page.evaluate("() => { cbCollectFormData(" + FORM + "); " + SLOTS + ".forEach(s => cbUpdateName(s)); cbTree.paint(); }")
    _settle(page)
    page.evaluate("() => " + SLOTS + ".forEach(s => cbUpdateName(s))")
    assert _names(page) == [base, base + " copy 1"]


def test_change_on_original_keeps_copy_number(page):
    _seed(page)
    base = _names(page)[0]
    _card_dup(page)
    _set_targeting(page, 0, "Zebra")
    assert _names(page)[1] == base + " copy 1"


def test_copy_still_twin_keeps_suffix(page):
    """Снова двойник (имя совпало с другой карточкой) - номер остаётся."""
    _seed(page)
    _card_dup(page)
    _card_dup(page, n=0)            # base, base copy 2?, base copy 1 - две копии
    _set_targeting(page, 0, "Zebra")
    _set_targeting(page, 1, "Zebra")
    names = _names(page)
    # Оригинал без номера; копия 2 с тем же новым именем остаётся двойником и держит свой номер;
    # копия 1 не менялась.
    assert "Zebra" in names[0] and " copy " not in names[0], names
    assert names[1] == names[0] + " copy 2", names
    assert names[2].endswith(" copy 1") and "Zebra" not in names[2], names
    assert page.evaluate(SLOTS + "[1].querySelector('.cb-copy-n').value") == "2"


def test_dropped_copy_colliding_again_is_numbered_at_send(page):
    _seed(page)
    _card_dup(page)
    _set_targeting(page, 1, "Zebra")
    _set_targeting(page, 0, "Zebra")
    page.evaluate("cbCollectFormData(" + FORM + ")")
    names = _names(page)
    assert names[0] != names[1], names
    assert names[1] == names[0] + " copy 1", names


def test_drop_failure_keeps_name_building(page):
    _seed(page)
    _card_dup(page)
    page.evaluate("() => { cbKeep.isRestoring = () => { throw new Error('boom'); }; }")
    _set_targeting(page, 1, "Zebra")
    assert "Zebra" in _names(page)[1]
    assert any("ACL-3150 copy number" in w for w in page._acl_warns), page._acl_warns


def test_restoring_draft_does_not_drop_number(page):
    _seed(page)
    _card_dup(page)
    page.evaluate("() => { const s = " + SLOTS + "[1]; cbKeep.isRestoring = () => true; s.querySelector('.cb-targeting-search').value = 'Zebra'; cbUpdateName(s); }")
    assert _names(page)[1].endswith(" copy 1")


# ── R1209AA F2/F3/F3b: правила, которые раньше не держал ни один тест ──────

def _open_copy(p, n=1, tab=None):
    """Открыть карточку n в ящике (вкладка Campaign / Ad set / Ad)."""
    p.locator("#cbd-body .cbd-camp").nth(n).locator(".cbd-camp-row").click()
    _settle(p)
    if tab:
        p.locator("#cbd-editor [role=tab]", has_text=tab).first.click()
        _settle(p)


def test_trusted_typing_in_unnamed_search_then_escape_clears(page):
    """Plan D4d, rule (a): ввод человека в поле без name (поиск таргетинга) и Esc без выбора - уже правка."""
    _seed(page)
    _card_dup(page)
    _open_copy(page, 1, "Ad set")
    assert _fresh(page) == [False, True]
    search = page.locator(".cbd-host .cb-slot.cb-fresh:not([hidden]) .cb-targeting-search").first
    search.click()
    page.keyboard.type("x")
    page.keyboard.press("Escape")
    _settle(page)
    assert _fresh(page) == [False, False]


def test_lifetime_timer_keeps_tint(page):
    """Таймер Lifetime (раз в минуту) сдвигает start_time и шлёт input - это не правка; дату меняет человек - правка."""
    _seed(page)
    page.evaluate("() => { window.ACL_FB_BACKEND='api'; const s=" + SLOTS + "[0]; cbEditors.mount(s); cbLifetime.sync(s); cbLtType(s.querySelector('[data-budget-type=\"lifetime\"]')); }")
    _card_dup(page)
    assert page.evaluate(SLOTS + "[1].querySelector('[name$=\"_budget_type\"]').value") == "lifetime"
    assert _fresh(page) == [False, True]
    # Как setInterval в cbLifetime: новое значение start_time и fire(input), без человека.
    page.evaluate("""() => { const s = """ + SLOTS + """[1].querySelector('input[name$="_start_time"]');
      s.value = s.value ? s.value.replace(/T.*$/, 'T23:59') : '2026-12-10T00:00:00+02:00';
      s.dispatchEvent(new Event('input', { bubbles: true })); }""")
    page.mouse.click(5, 5)
    _settle(page)
    assert _fresh(page) == [False, True], "сдвиг старта таймером снял подсветку"
    # Пара: человек меняет первый день Lifetime - подсветка снимается.
    _open_copy(page, 1)
    date = page.locator(".cbd-host .cb-slot.cb-fresh:not([hidden]) .cb-lt-date[data-lt-part=start]").first
    assert date.input_value(), "Restored Lifetime start must be a valid date"
    date.focus()
    date.press("ArrowRight")
    date.press("ArrowUp")
    _settle(page)
    assert _fresh(page) == [False, False]


def test_rail_rename_clears_adset_tint(page):
    _seed(page)
    page.evaluate("cbCopyAdset(" + SLOTS + "[0], 0)")
    _settle(page)
    _open_copy(page, 0)
    assert _fresh(page, ".cb-adset-sec") == [False, True]
    page.wait_for_selector("#cbd-body .cbd-set.cbd-fresh")
    page.locator("#cbd-body .cbd-set.cbd-fresh .cbd-set-name").dblclick()
    page.keyboard.press("Control+A")
    page.keyboard.type("Set two")
    page.keyboard.press("Enter")
    _settle(page)
    assert page.evaluate(SLOTS + "[0].querySelectorAll('.cb-adset-sec')[1].querySelector('.cb-adset-name').value") == "Set two"
    assert _fresh(page, ".cb-adset-sec") == [False, False]
    assert page.locator("#cbd-body .cbd-set.cbd-fresh").count() == 0


def test_library_type_toggle_clears(page):
    _seed(page)
    _card_dup(page)
    page.evaluate("() => { window.ACL_FB_BACKEND = 'api'; }")   # Type доступен только с API-бэкендом
    _open_copy(page, 1, "Campaign")
    page.locator(".cbd-seg [data-level='ad']").click()
    _settle(page)
    page.locator(".cbd-host .cb-slot.cb-fresh:not([hidden]) .cb-text-mode button[data-mode=typed]").first.click()
    _settle(page)
    assert page.evaluate(SLOTS + "[1].querySelector('.cb-text-mode-val').value") == "typed"
    assert _fresh(page) == [False, False]


def test_date_rollover_keeps_copy_number(page):
    """R11: смена дня меняет дату в имени, но не параметр - номер копии остаётся."""
    _seed(page)
    _card_dup(page)
    before = _names(page)
    page.evaluate("""() => { const D = Date;
      window.Date = class extends D { constructor(...a) { if (a.length) super(...a); else super(D.now() + 86400000); }
        static now() { return D.now() + 86400000; } };
      """ + SLOTS + """.forEach(s => cbUpdateName(s)); }""")
    after = _names(page)
    assert after[0] != before[0], "день не сменился - проверка ничего бы не доказала"
    assert after[1] == after[0] + " copy 1", after


def test_drawer_borrow_return_and_deleting_an_ad_above_keep_tint(page):
    """R5: ящик берёт карточку и возвращает её; удаление объявления выше копии перенумеровывает поля."""
    _seed(page, ads=2)
    _ad_dup(page, row=1)
    assert _fresh(page, ".cb-ad-row") == [False, False, True]
    _open_copy(page, 0)
    page.locator("#cbd-body .cbd-camp").nth(0).locator(".cbd-camp-row").click()   # закрыть - карточка вернулась
    _settle(page)
    assert _fresh(page, ".cb-ad-row") == [False, False, True]
    page.evaluate("() => { const s=" + SLOTS + "[0]; cbEditors.mount(s); cbRemoveAd(s.querySelectorAll('.cb-ad-row')[0].querySelector('.cb-remove-ad-btn')); }")
    page.mouse.click(5, 5)
    _settle(page)
    assert _fresh(page, ".cb-ad-row") == [False, True]


def test_build_receipt_keeps_number_on_targeting_change(page):
    """R10 через квитанцию сборки (cbBuild.dot), а не через sent_as."""
    _seed(page)
    _card_dup(page)
    copy_name = _names(page)[1]
    page.evaluate("(nm) => { window.cbBuild.dot = (slot, name) => name === nm; }", copy_name)
    _set_targeting(page, 1, "Zebra")
    # A background preview/name refresh may run again before the assertion.
    # Make that second pass deterministic instead of depending on CI timing.
    page.evaluate("cbUpdateName(" + SLOTS + "[1])")
    assert _names(page)[1].endswith(" copy 1"), _names(page)
    assert page.evaluate(SLOTS + "[1].querySelector('.cb-sent-as').value") == ""


def test_build_receipt_latch_survives_multi_adset_editor_remount(page):
    _seed(page)
    _card_dup(page)
    page.evaluate("() => { const s=" + SLOTS + "[1]; cbEditors.mount(s); cbAddAdset(s); }")
    copy_name = _names(page)[1]
    page.evaluate("nm => { cbBuild.dot=(slot,name)=>name===nm; }", copy_name)
    _set_targeting(page, 1, 'Zebra')
    page.evaluate("() => { const s=" + SLOTS + "[1]; cbEditors.park(s); cbEditors.mount(s); }")
    _set_targeting(page, 1, 'Changed again')
    assert _names(page)[1].endswith(' copy 1')

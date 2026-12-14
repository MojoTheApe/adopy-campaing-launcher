"""ACL-3085: ⧉ Duplicate on every campaign row of the builder rail; copies are "<name> copy N".

Настоящий ящик билдера в офлайн-Chromium: страница целиком, все её скрипты (cbTree, cbMove,
cbKeep, Check plan) вместе. Решения владельца (2026-12-06):
- Q1 = (b): у копии скрытый номер `copy_n`, имя = собранное (или своё) + " copy N";
  смена таргетинга пересобирает имя и сохраняет номер, переименование руками снимает его,
  копия копии продолжает счёт; так и у ⧉ в рейле, и у кнопки в карточке.
- Q2 = да: текст об одноимённых говорит правду (Check plan отказывает обеим), а не «combine».
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_builder_per_account import _render  # noqa: E402
from test_drawer_review_browser import OFFLINE_FILES, add  # noqa: E402

REPORT = Path(__file__).resolve().parents[1] / "src/web/templates/report.html"


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch(executable_path=os.environ.get("ACL_BROWSER_EXECUTABLE") or None)
        yield b
        b.close()


@pytest.fixture
def page(browser):
    ctx = browser.new_context()
    p = ctx.new_page()
    errors: list[str] = []
    p.on("pageerror", lambda e: errors.append(str(e)))
    html = _render({"Demo": [], "Other": []})

    def route(r):
        if r.request.resource_type == "document":
            r.fulfill(content_type="text/html", body=html)
            return
        r.fulfill(json={"files": OFFLINE_FILES, "texts": [], "rows": [], "profiles": [], "waiting": False})

    p.route("**/*", route)
    p.goto("http://acl.test/")
    p.evaluate("cbDrawer.open()")
    yield p
    assert not errors, errors
    ctx.close()


# ── помощники ─────────────────────────────────────────────────────────────

FORM_JS = """(account) => Array.from(document.querySelectorAll('form.open-account-form'))
  .find(x => x.querySelector('[name="account_label"]').value === account)"""


def _seed(p, account=0, count=1, ads=1):
    """`count` кампаний в аккаунте `account` (разные офферы), в каждой `ads` объявлений с разными файлами."""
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


def _names(p, account="Demo"):
    """Имена кампаний аккаунта в порядке карточек формы (то, что уйдёт на сервер)."""
    return p.evaluate(
        "(a) => Array.from((" + FORM_JS + ")(a).querySelectorAll('.cb-slot')).map(s => s.querySelector('.cb-name-hidden').value)",
        account,
    )


def _rail(p):
    """Строки рейла: [id, имя] по порядку."""
    return p.evaluate(
        """() => Array.from(document.querySelectorAll('#cbd-body .cbd-camp')).map(c =>
             [c.dataset.camp, (c.querySelector('.cbd-camp-name') || {}).textContent || ''])"""
    )


def _settle(p):
    """Ящик перерисовывается по наблюдателю формы через ~120 мс."""
    p.wait_for_timeout(300)


def _dup_in_rail(p, n=0):
    p.locator("#cbd-body .cbd-camp").nth(n).locator(".cbd-camp-dup").click()
    _settle(p)


def _card_dup(p, n=0, account="Demo"):
    """Кнопка «⧉ Duplicate campaign» в карточке (на странице страны, не в ящике)."""
    p.evaluate(
        "([a, n]) => { const s=(" + FORM_JS + ")(a).querySelectorAll('.cb-slot')[n]; cbEditors.mount(s); cbDuplicateCampaign(s.querySelector('.cb-dup-slot-btn')); }",
        [account, n],
    )
    _settle(p)


def _ok_all(p):
    """Готовность «ok» у всех карточек: иначе readiness() рисует «wait», а не △."""
    p.evaluate("document.querySelectorAll('.cb-slot').forEach(s => { s._drawerResult = {state: 'ok', sign: '✓', why: 'ok'}; }); cbTree.paint()")


# ── Q1: имя копии «… copy N» ─────────────────────────────────────────────

def test_card_duplicate_names_the_copy_copy_1_and_check_plan_sees_distinct_names(page):
    _seed(page)
    base = _names(page)[0]
    _card_dup(page)
    assert _names(page) == [base, base + " copy 1"]
    sent = page.evaluate(
        "() => { const fd = new FormData((" + FORM_JS + ")('Demo')); return [fd.get('camp_0_name'), fd.get('camp_1_name')]; }"
    )
    assert sent == [base, base + " copy 1"], "на сервер уходят одинаковые имена — Check plan откажет обеим"
    assert page.evaluate("() => Array.from(new FormData((" + FORM_JS + ")('Demo')).keys()).filter(k => /copy_n|copy-n/.test(k))") == [], \
        "номер копии ушёл на сервер отдельным полем"
    _ok_all(page)
    assert page.locator("#cbd-body .cbd-ind-warn").count() == 0, "в рейле △ «Same name» у копии"


def test_duplicating_again_and_duplicating_a_copy_continue_the_family(page):
    _seed(page)
    base = _names(page)[0]
    _card_dup(page, 0)                      # base, copy 1
    _card_dup(page, 0)                      # base, copy 2, copy 1
    assert _names(page) == [base, base + " copy 2", base + " copy 1"]
    _card_dup(page, 2)                      # копия «copy 1» → copy 3, сразу под ней
    assert _names(page) == [base, base + " copy 2", base + " copy 1", base + " copy 3"]
    assert not any("copy 1 copy" in n for n in _names(page))


def test_editing_the_copy_targeting_rebuilds_the_name_and_drops_the_counter(page):
    # ACL-3150 (владелец, 2026-12-09): копия с другим таргетингом - уже не копия, номер снимается
    # (раньше, ACL-3085 Q1, номер оставался).
    _seed(page)
    base = _names(page)[0]
    _card_dup(page)
    page.evaluate("""() => { const s = (""" + FORM_JS + """)('Demo').querySelectorAll('.cb-slot')[1];
      const t = s.querySelector('.cb-targeting-search'); t.value = 'Zebra'; cbUpdateName(s); }""")
    names = _names(page)
    assert names[0] == base, "оригинал поменялся"
    assert "Zebra" in names[1] and " copy " not in names[1], names


def test_own_name_gets_the_counter_too(page):
    _seed(page)
    page.evaluate("cbCommitCampaignName((" + FORM_JS + ")('Demo').querySelector('.cb-slot'), 'My launch')")
    _card_dup(page)
    assert _names(page) == ["My launch", "My launch copy 1"]


def test_renaming_the_copy_by_hand_drops_the_counter(page):
    _seed(page)
    _card_dup(page)
    page.evaluate("cbCommitCampaignName((" + FORM_JS + ")('Demo').querySelectorAll('.cb-slot')[1], 'Mine')")
    assert _names(page)[1] == "Mine"
    assert page.evaluate("(" + FORM_JS + ")('Demo').querySelectorAll('.cb-slot')[1].querySelector('.cb-copy-n').value") == ""
    # Своё имя потом снова пересобирается без суффикса: номер снят, а не спрятан.
    page.evaluate("""() => { const s = (""" + FORM_JS + """)('Demo').querySelectorAll('.cb-slot')[1];
      s.querySelector('.cb-targeting-search').value = 'Zebra'; cbUpdateName(s); }""")
    assert _names(page)[1] == "Mine"


def test_copy_to_another_account_keeps_the_name(page):
    _seed(page)
    base = _names(page)[0]
    _card_dup(page)
    page.evaluate("""async () => { const f = (""" + FORM_JS + """)('Demo');
      await cbMove.run({ kind: 'camp', slot: f.querySelectorAll('.cb-slot')[1], destForm: (""" + FORM_JS + """)('Other'), menu: true }); }""")
    _settle(page)
    assert _names(page, "Other") == [base], "в чужом аккаунте у семейства своё начало"
    assert page.evaluate("(" + FORM_JS + ")('Other').querySelector('.cb-copy-n').value") == ""


# ── ⧉ в рейле ────────────────────────────────────────────────────────────

def _check_dups(p):
    info = p.evaluate(
        """() => Array.from(document.querySelectorAll('#cbd-body .cbd-camp')).map(c => {
             const d = c.querySelectorAll('.cbd-camp-dup'); const b = d[0] && d[0].getBoundingClientRect();
             const g = c.querySelector('.cbm-grip'); const gr = g && g.getBoundingClientRect();
             const cs = d[0] && getComputedStyle(d[0]);
             return { n: d.length, label: d[0] && d[0].getAttribute('aria-label'), w: b && b.width, h: b && b.height,
                      shown: !!(b && b.width && b.height && cs.visibility !== 'hidden' && Number(cs.opacity) === 1),
                      gripOverlap: !!(gr && b && !(b.right <= gr.left || b.left >= gr.right || b.bottom <= gr.top || b.top >= gr.bottom)) };
           })"""
    )
    assert len(info) == 4, info
    for row in info:
        assert row["n"] == 1, info
        assert row["shown"], info
        assert (row["label"] or "").startswith("Duplicate "), info
        assert row["w"] >= 24 and row["h"] >= 24, info
        assert not row["gripOverlap"], info


def test_every_campaign_row_shows_a_visible_labelled_duplicate(page):
    _seed(page, account=0, count=2)
    _seed(page, account=1, count=2)
    _settle(page)
    _check_dups(page)
    # «Copy to…» по фокусу (абсолютная кнопка) не накрывает ⧉.
    covered = page.evaluate("""() => { const head = document.querySelector('#cbd-body .cbd-camp-head');
      const mv = head.querySelector('.cbm-moveto'); mv.focus();
      const d = head.querySelector('.cbd-camp-dup').getBoundingClientRect();
      const hit = document.elementFromPoint(d.left + d.width / 2, d.top + d.height / 2);
      return !(hit && hit.closest('.cbd-camp-dup')); }""")
    assert not covered, "«Copy to…» в фокусе закрывает ⧉"
    page.locator(".cbd-names-only").click()
    _settle(page)
    assert page.evaluate("document.getElementById('cbd-body').dataset.namesOnly") == "1"
    _check_dups(page)


def test_rail_duplicate_copies_with_all_ads_right_under_the_original(page):
    _seed(page, count=2, ads=2)
    page.evaluate("cbAddAdset((" + FORM_JS + ")('Demo').querySelector('.cb-slot'))")   # 3 объявления в 2 наборах
    page.evaluate("""() => { const r = (""" + FORM_JS + """)('Demo').querySelector('.cb-slot').querySelectorAll('.cb-ad-row');
      r[r.length - 1].querySelector('input[name$="_creative_file"]').value = 'offline-9.png'; }""")
    page.evaluate("cbTree.paint()")
    base = _names(page)
    before = page.evaluate("""() => Array.from((""" + FORM_JS + """)('Demo').querySelectorAll('.cb-slot')).map(s => ({
      id: s.dataset.cbdId, sets: s.querySelectorAll('.cb-adset-sec').length,
      ads: Array.from(s.querySelectorAll('.cb-ad-row')).map(r => [r.querySelector('input[name$="_creative_file"]').value,
                                                                 r.querySelector('input[name$="_adset"]').value]) }))""")
    _dup_in_rail(page, 0)
    after = page.evaluate("""() => Array.from((""" + FORM_JS + """)('Demo').querySelectorAll('.cb-slot')).map(s => ({
      id: s.dataset.cbdId, sets: s.querySelectorAll('.cb-adset-sec').length,
      ads: Array.from(s.querySelectorAll('.cb-ad-row')).map(r => [r.querySelector('input[name$="_creative_file"]').value,
                                                                 r.querySelector('input[name$="_adset"]').value]) }))""")
    assert len(after) == 3
    assert after[0] == before[0] and after[2] == before[1], "оригинал или соседи изменились"
    assert after[1]["sets"] == before[0]["sets"] == 2
    assert after[1]["ads"] == before[0]["ads"] and len(after[1]["ads"]) == 3
    assert _names(page) == [base[0], base[0] + " copy 1", base[1]]
    rail = _rail(page)
    assert [r[0] for r in rail[:3]] == [after[0]["id"], after[1]["id"], after[2]["id"]], "строка копии не сразу под оригиналом"


def test_rail_duplicate_does_not_open_tick_or_drag_the_row(page):
    _seed(page, count=2)
    page.evaluate("window.__drags = 0; document.addEventListener('dragstart', () => { window.__drags++; }, true)")
    # (1) ничего не раскрыто — и после клика тоже
    _dup_in_rail(page, 0)
    assert page.evaluate("cbTree.active()") is None
    assert page.locator("#cbd-body .cbd-camp[data-open='1']").count() == 0
    # (2) раскрыта другая кампания: остаётся она, копия в гостящей форме скрыта
    rail = _rail(page)                          # A, A copy 1, B
    page.locator("#cbd-body .cbd-camp").nth(2).locator(".cbd-camp-row").click()
    _settle(page)
    open_id = rail[2][0]
    assert page.evaluate("cbTree.active().id") == open_id
    _dup_in_rail(page, 0)
    assert page.evaluate("cbTree.active().id") == open_id
    visible = page.evaluate("Array.from(document.querySelectorAll('.cbd-host .cb-slot')).filter(s => !s.hidden).map(s => s.dataset.cbdId)")
    assert visible == [open_id], visible
    assert page.locator("#cbd-body .cbd-camp[data-open='1']").count() == 1
    # (3) отметки: A отмечена, остальные нет — после клика те же, копия не отмечена
    page.evaluate("cbTree.close()")
    _settle(page)
    page.locator("#cbd-body .cbd-camp").nth(0).locator(".cbd-tick-box").check()
    _settle(page)
    total_before = page.locator("#cbd-body .cbd-camp").count()
    picks_before = page.evaluate("Array.from(document.querySelectorAll('.cb-slot')).map(s => !!s._cbdPick)")
    _dup_in_rail(page, 0)
    picks_after = page.evaluate("Array.from(document.querySelectorAll('.cb-slot')).map(s => !!s._cbdPick)")
    assert picks_after == picks_before[:1] + [False] + picks_before[1:]
    boxes = page.evaluate("Array.from(document.querySelectorAll('#cbd-body .cbd-tick-box')).map(b => b.checked)")
    assert boxes == picks_after
    assert page.locator(".cbd-tick-count").inner_text() == "1 of %d selected" % (total_before + 1)
    # (4) перетаскивание не началось — и настоящая мышь, нажатая на ⧉ и сдвинутая, его не начинает
    assert page.evaluate("window.__drags") == 0
    duplicate = page.locator("#cbd-body .cbd-camp").nth(0).locator(".cbd-camp-dup")
    duplicate.scroll_into_view_if_needed()
    box = duplicate.evaluate('el => el.getBoundingClientRect().toJSON()')
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] / 2 - 40, box["y"] + box["height"] / 2 + 30, steps=8)
    page.mouse.up()
    _settle(page)
    assert page.evaluate("window.__drags") == 0
    assert page.evaluate("!!(window.cbMove && cbMove.dragging())") is False


def test_rail_duplicate_keeps_focus_and_announces(page):
    _seed(page, count=2)
    src = _rail(page)[0][0]
    btn = page.locator("#cbd-body .cbd-camp").nth(0).locator(".cbd-camp-dup")
    btn.click()
    page.wait_for_timeout(400)                  # второй paint() от наблюдателя формы тоже прошёл
    focused = page.evaluate("""() => { const a = document.activeElement;
      return a && a.classList.contains('cbd-camp-dup') ? a.closest('.cbd-camp').dataset.camp : null; }""")
    assert focused == src, "фокус ушёл с ⧉ оригинала"
    assert "Copied" in page.locator("#cbd-panel .cbd-live").inner_text()
    assert page.locator("#cbd-panel .cbd-live").get_attribute("aria-live") == "polite"
    page.keyboard.press("Enter")
    page.wait_for_timeout(400)
    assert len(_names(page)) == 4
    assert page.evaluate("document.activeElement && document.activeElement.closest('.cbd-camp').dataset.camp") == src
    assert "copy 2" in page.locator("#cbd-panel .cbd-live").inner_text()


def test_focus_moved_by_the_person_is_not_taken_back(page):
    _seed(page, count=2)
    page.locator("#cbd-body .cbd-camp").nth(0).locator(".cbd-camp-dup").click()
    # Сразу (до второй перерисовки ~120 мс) человек уходит на ⧉ другой кампании.
    # Сразу (до второй перерисовки ~120 мс) человек переходит в поле поиска страны — оно перерисовку переживает.
    page.evaluate("document.querySelector('input[placeholder=\"Find country\"]').focus()")
    page.wait_for_timeout(400)              # перерисовка от наблюдателя формы прошла
    assert page.evaluate("document.activeElement.getAttribute('placeholder')") == "Find country", \
        "⧉ забрал фокус назад"


def test_a_malformed_copy_number_in_a_draft_is_dropped(page):
    _seed(page)
    out = page.evaluate("""() => { const s = (""" + FORM_JS + """)('Demo').querySelector('.cb-slot');
      const d = JSON.parse(JSON.stringify(cbKeep.readSlot(s))); d.fields.copy_n = 'x1';
      s.querySelector('.cb-copy-n').value = '0'; const had = 'copy_n' in cbKeep.readSlot(s).fields;
      cbKeep.writeSlot(s, d); return [had, s.querySelector('.cb-copy-n').value]; }""")
    assert out == [False, ""]


def test_two_fast_enters_on_rail_duplicate_make_one_copy(page):
    """Охрана по id (400 мс): клавиатура приходит с detail 0, e.detail её не ловит."""
    _seed(page)
    page.locator("#cbd-body .cbd-camp").nth(0).locator(".cbd-camp-dup").focus()
    page.keyboard.press("Enter")
    page.keyboard.press("Enter")                # фокус уже на ⧉ оригинала в новой отрисовке
    assert page.evaluate("document.activeElement && document.activeElement.classList.contains('cbd-camp-dup')")
    _settle(page)
    assert len(_names(page)) == 2, "две быстрые Enter сделали две копии"
    page.wait_for_timeout(200)                  # прошло > 400 мс с первой копии
    page.keyboard.press("Enter")
    _settle(page)
    assert len(_names(page)) == 3, "охрана держит дольше 400 мс"


def test_double_click_on_rail_duplicate_makes_one_copy(page):
    _seed(page)
    page.locator("#cbd-body .cbd-camp").nth(0).locator(".cbd-camp-dup").dblclick()
    _settle(page)
    assert len(_names(page)) == 2
    assert page.locator("#cbd-body .cbd-camp[data-open='1']").count() == 0
    assert not page.locator(".cbd-camp-row .cb-name-edit").count() and not page.locator(".cbd-camp-head .cb-name-edit").count()


def test_rail_duplicate_and_card_button_make_the_same_copy(page):
    _seed(page, ads=2)
    read = """() => { const s = (""" + FORM_JS + """)('Demo').querySelectorAll('.cb-slot')[1];
      const d = JSON.parse(JSON.stringify(cbKeep.readSlot(s))); delete d.id; return d; }"""
    _dup_in_rail(page, 0)
    by_rail = page.evaluate(read)
    page.evaluate("cbRemoveSlot((" + FORM_JS + ")('Demo').querySelectorAll('.cb-slot')[1])")
    _settle(page)
    _card_dup(page, 0)
    by_card = page.evaluate(read)
    assert by_rail == by_card
    assert by_rail["fields"].get("copy_n") == "1"


def _verdict_text(p, n):
    """Полоса «Check with Meta» кампании n рейла, как её видит человек в редакторе (API backend)."""
    p.locator("#cbd-body .cbd-camp").nth(n).locator(".cbd-camp-row").click()
    _settle(p)
    p.wait_for_selector("#cbd-editor .cbd-pf-meta .cbd-pf-when")
    return p.locator("#cbd-editor .cbd-pf-meta .cbd-pf-when").first.inner_text()


STORE_VERDICT = """(name) => { const f = (""" + FORM_JS + """)('Demo');
  const s = Array.from(f.querySelectorAll('.cb-slot')).find(x => x.querySelector('.cb-name-hidden').value === name);
  cbPfStore(f, { results: [{ campaign_name: name, audit: [] }] }, { [name]: cbPfRev(s) }); cbTree.refreshEditor(); }"""


def test_rail_duplicate_copy_has_no_cached_verdict(page):
    _seed(page)
    base = _names(page)[0]
    page.evaluate("window.ACL_FB_BACKEND = 'api'")
    _verdict_text(page, 0)                         # раскрыть оригинал: ревизия берётся у раскрытой карточки
    page.evaluate(STORE_VERDICT, base)
    assert "Checked with Meta" in page.locator("#cbd-editor .cbd-pf-meta .cbd-pf-when").first.inner_text(),         "фикстура не показала вердикт оригинала — проверка ничего бы не доказала"
    _dup_in_rail(page, 0)                          # оригинал раскрыт, копия скрыта в гостящей форме
    # То, что видит человек: у копии своего вердикта нет, у оригинала он на месте.
    assert "Checked with Meta" not in _verdict_text(page, 1), "копия показывает вердикт оригинала"
    assert "Checked with Meta" in _verdict_text(page, 0)


def test_rail_duplicate_in_a_building_account_leaves_the_copy_unticked_and_out_of_the_run(page):
    _seed(page, count=2)
    page.locator("#cbd-body .cbd-camp").nth(0).locator(".cbd-tick-box").check()
    _settle(page)
    page.evaluate("window.cbAccountBusy = () => true; cbTree.paint()")
    _settle(page)
    label_before = page.locator(".cbd-publish-all").inner_text()
    _dup_in_rail(page, 0)
    assert len(_names(page)) == 3, "⧉ в собираемом аккаунте не сделал копию"
    copy = page.locator("#cbd-body .cbd-camp").nth(1).locator(".cbd-tick-box")
    assert copy.is_disabled() and not copy.is_checked()
    assert page.evaluate("Array.from(document.querySelectorAll('.cb-slot')).map(s => !!s._cbdPick)") == [True, False, False]
    assert page.locator(".cbd-publish-all").inner_text() == label_before


def test_a_stale_or_unknown_row_is_a_quiet_no_op(page):
    _seed(page, count=2)
    assert page.evaluate("cbTree.duplicate('missing-id')") is None
    page.wait_for_timeout(100)
    assert "nothing was copied" in page.locator("#cbd-panel .cbd-live").inner_text()
    # Карточку убрали, ящик ещё не перерисован (наблюдатель ждёт ~120 мс): её ⧉ ничего не ломает.
    made = page.evaluate("""() => { const f = (""" + FORM_JS + """)('Demo'); const s = f.querySelector('.cb-slot');
      const btn = document.querySelector('#cbd-body .cbd-camp[data-camp="' + CSS.escape(s.dataset.cbdId) + '"] .cbd-camp-dup');
      cbRemoveSlot(s); btn.click(); return f.querySelectorAll('.cb-slot').length; }""")
    assert made == 1
    _settle(page)
    assert len(_rail(page)) == 1
    # Остальные кнопки ящика живы: «+» аккаунта заводит кампанию.
    page.locator("#cbd-body .cbd-acc-add").first.click()
    _settle(page)
    assert len(_names(page)) == 2


# ── Q2: правдивый текст об одноимённых ───────────────────────────────────

def test_same_name_warning_no_longer_promises_a_merge(page):
    html = REPORT.read_text(encoding="utf-8")
    for gone in ("combines these cards", "will combine them", "become one campaign"):
        assert gone not in html, gone
    _seed(page, count=2)
    page.evaluate("""() => (""" + FORM_JS + """)('Demo').querySelectorAll('.cb-slot').forEach(s => cbCommitCampaignName(s, 'Twin'))""")
    _settle(page)
    # ACL-3131: одноимённые не отказ - при отправке вторая получает номер, и △ «Same name» не остаётся.
    page.evaluate("cbCollectFormData((" + FORM_JS + ")('Demo'))")
    assert _names(page) == ["Twin", "Twin copy 1"]
    _ok_all(page)
    assert page.locator("#cbd-body .cbd-ind-warn").count() == 0


# ── черновики и ленивый билдер ───────────────────────────────────────────

from test_acl2672_lazy_builder_browser import _build, _campaigns_on_server, _until, make, Profile  # noqa: E402,F401
from test_acl2672_lazy_builder_browser import _local_dir  # noqa: E402,F401
from src.web import builder_drafts as bd  # noqa: E402


def _server_fields(key):
    doc = bd.load().get("keep")
    forms = ((doc or {}).get("data") or {}).get("forms") or {}
    return [c.get("fields") or {} for c in (forms.get(key) or {}).get("campaigns") or []]


def test_rail_duplicate_is_saved_to_drafts_and_survives_reload(make):
    prof = make(eager=["mexico"])
    p = prof.open()
    _build(p, "mexico", "Demo", "Gold")
    _until(lambda: len(_campaigns_on_server().get("mexico|Demo") or []) == 1, p)
    p.evaluate("cbDrawer.open()")
    p.wait_for_function("document.querySelectorAll('#cbd-body .cbd-camp-dup').length === 1")
    base = p.evaluate("document.querySelector('.cb-slot .cb-name-hidden').value")
    p.locator("#cbd-body .cbd-camp-dup").first.click()
    _until(lambda: len(_campaigns_on_server().get("mexico|Demo") or []) == 2, p)
    ids = _campaigns_on_server()["mexico|Demo"]
    assert len(set(ids)) == 2, "у копии нет своего id"
    fields = _server_fields("mexico|Demo")
    assert "copy_n" not in fields[0] and fields[1].get("copy_n") == "1", fields
    local = json.loads(p.evaluate("localStorage.getItem('acl.builder.v2')"))
    assert local["forms"]["mexico|Demo"]["campaigns"][1]["fields"]["copy_n"] == "1"
    p.reload()
    p.wait_for_function("window.cbSrv && cbSrv.ready()", polling=100)
    p.wait_for_function("document.querySelectorAll('form.open-account-form .cb-slot').length === 2", timeout=8000)
    p.evaluate("cbDrawer.open()")
    p.wait_for_function("document.querySelectorAll('#cbd-body .cbd-camp').length === 2")
    assert p.evaluate("Array.from(document.querySelectorAll('.cb-slot .cb-name-hidden')).map(h => h.value)") == [base, base + " copy 1"]
    assert [r[1] for r in p.evaluate("""() => Array.from(document.querySelectorAll('#cbd-body .cbd-camp')).map(c =>
             [c.dataset.camp, c.querySelector('.cbd-camp-name').textContent])""")] == [base, base + " copy 1"]
    # Только сервер (новый профиль, пустой localStorage): copy_n пережил /api/builder-state и merge_keep.
    fresh = make(eager=["mexico"])
    fp = fresh.open()
    fp.wait_for_function("document.querySelectorAll('form.open-account-form .cb-slot').length === 2", timeout=8000)
    assert fp.evaluate("Array.from(document.querySelectorAll('.cb-slot .cb-copy-n')).map(i => i.value)") == ["", "1"]
    assert fp.evaluate("Array.from(document.querySelectorAll('.cb-slot .cb-name-hidden')).map(h => h.value)") == [base, base + " copy 1"]
    # Номер вернулся сам, а не только текст имени: имя дальше пересобирается с суффиксом.
    assert p.evaluate("Array.from(document.querySelectorAll('.cb-slot .cb-copy-n')).map(i => i.value)") == ["", "1"]
    renamed = p.evaluate("""() => { const s = document.querySelectorAll('.cb-slot')[1];
      s.querySelector('.cb-targeting-search').value = 'Zebra'; cbUpdateName(s); return s.querySelector('.cb-name-hidden').value; }""")
    # ACL-3150: другой таргетинг у копии снимает номер (имя больше не повторяет оригинал).
    assert "Zebra" in renamed and " copy " not in renamed, renamed


def test_rail_duplicate_works_after_lazy_hydration(make):
    # Черновик Chile на сервере; страна не построена, пока её не откроют.
    seed = make(eager=["chile"])
    sp = seed.open()
    _build(sp, "chile", "Other", "Silver")
    _until(lambda: len(_campaigns_on_server().get("chile|Other") or []) == 1, sp)
    seed.close()

    prof = make(eager=[], panel={"chile": "hang"})       # /builder-panel Chile держим
    p = prof.open()
    p.evaluate("cbDrawer.open()")
    _until(lambda: bool(prof.hung), p)
    p.wait_for_timeout(300)
    # До гидратации у ленивой страны строк в рейле нет (дерево строится из построенных форм).
    assert p.evaluate("document.querySelectorAll('form.open-account-form').length") == 0
    assert p.evaluate("document.querySelectorAll('#cbd-body .cbd-camp, #cbd-body .cbd-camp-dup').length") == 0
    assert not prof.errors, prof.errors
    from test_acl2672_lazy_builder_browser import web as _web
    country = next(c for c in prof.rep["countries"] if _web._anchor_slug(c["country"]) == "chile")
    prof.hung.pop().fulfill(content_type="text/html", body=_web._render_builder_panel(
        country, report=prof.rep, compare=None, account_preflight={}, draft_status={}))
    p.wait_for_function("document.querySelectorAll('form.open-account-form .cb-slot').length === 1", timeout=8000)
    p.wait_for_function("document.querySelectorAll('#cbd-body .cbd-camp-dup').length === 1", timeout=8000)
    assert p.evaluate("document.getElementById('manage-builder-chile').hasAttribute('data-lazy-builder')") is False
    p.locator("#cbd-body .cbd-camp-dup").first.click()
    p.wait_for_timeout(400)
    names = p.evaluate("Array.from(document.querySelectorAll('.cb-slot .cb-name-hidden')).map(h => h.value)")
    assert len(names) == 2 and names[1] == names[0] + " copy 1", names
    assert p.evaluate("document.querySelectorAll('#cbd-body .cbd-camp').length") == 2


def test_duplicating_the_open_campaign_keeps_it_open_and_hides_the_copy(page):
    _seed(page, count=2)
    page.locator("#cbd-body .cbd-camp").nth(1).locator(".cbd-camp-row").click()
    _settle(page)
    open_id = page.evaluate("cbTree.active().id")
    _dup_in_rail(page, 1)
    assert page.evaluate("cbTree.active().id") == open_id
    visible = page.evaluate("Array.from(document.querySelectorAll('.cbd-host .cb-slot')).filter(s => !s.hidden).map(s => s.dataset.cbdId)")
    assert visible == [open_id], visible
    assert len(_names(page)) == 3


def test_copy_number_skips_a_name_given_by_hand(page):
    _seed(page)
    base = _names(page)[0]
    _card_dup(page)                                         # base, base copy 1 (номер 1)
    page.evaluate("cbCommitCampaignName((" + FORM_JS + ")('Demo').querySelectorAll('.cb-slot')[1], 'tmp')")
    page.evaluate("(n) => cbCommitCampaignName((" + FORM_JS + ")('Demo').querySelectorAll('.cb-slot')[1], n)", base + " copy 1")
    assert page.evaluate("(" + FORM_JS + ")('Demo').querySelectorAll('.cb-slot')[1].querySelector('.cb-copy-n').value") == ""
    _dup_in_rail(page, 0)                                   # «… copy 1» занято рукой — копия получает 2
    assert _names(page) == [base, base + " copy 2", base + " copy 1"]


def test_the_copy_does_not_show_the_originals_build_progress(page):
    _seed(page)
    base = _names(page)[0]
    page.evaluate("""(name) => { window.cbBuild.dot = (slot, n) => (n === name ? { state: 'build-run', sign: '▶', why: 'Building' } : null); }""", base)
    _dup_in_rail(page, 0)
    states = page.evaluate("Array.from(document.querySelectorAll('#cbd-body .cbd-camp .cbd-ind')).map(e => e.className)")
    assert "cbd-ind-build-run" in states[0] and "cbd-ind-build-run" not in states[1], states


def test_a_copy_without_own_name_still_reads_auto_name(page):
    _seed(page)
    _card_dup(page)
    hidden = page.evaluate("() => { const s=(" + FORM_JS + ")('Demo').querySelectorAll('.cb-slot')[1]; cbEditors.mount(s); return s.querySelector('[data-auto-label]').hidden; }")
    assert hidden is False, "«Auto name:» пропала у копии без своего имени"


def test_the_copy_suffix_is_not_read_as_a_targeting_preset(browser):
    """ACL-2393 получает имя без « copy N»: слово copy (и цифра) не называют пресет."""
    ctx = browser.new_context()
    p = ctx.new_page()
    errors: list[str] = []
    p.on("pageerror", lambda e: errors.append(str(e)))
    lib = [{"code": "Mix2", "label": "Mix 2", "fb_interest": "Forex"},
           {"code": "copy", "label": "copy", "fb_interest": "Copywriting"},
           {"code": "1", "label": "One", "fb_interest": "One"}]
    html = _render({"Demo": []})
    assert "REF = {};" in html
    html = html.replace("REF = {};", "REF = " + json.dumps({"targetings": lib}) + ";", 1)
    p.route("**/*", lambda r: r.fulfill(content_type="text/html", body=html) if r.request.resource_type == "document"
            else r.fulfill(json={"files": OFFLINE_FILES, "texts": [], "rows": [], "profiles": [], "waiting": False}))
    try:
        p.goto("http://acl.test/")
        p.evaluate("cbDrawer.open()")
        _seed(p)
        p.evaluate("""() => { const s = document.querySelector('.cb-slot');
          cbTargetingPick(s.querySelector('.cb-targeting-wrap'), 'Mix2', ''); cbCommitCampaignName(s, 'KW_Mix2_35'); }""")
        _card_dup(p)
        checks = p.evaluate("Array.from(document.querySelectorAll('.cb-slot')).map(s => [s.querySelector('.cb-name-hidden').value, s._cbNameCheck.state, s._cbNameCheck.said])")
        assert checks[1][0] == "KW_Mix2_35 copy 1", checks
        assert checks[1][1:] == checks[0][1:], checks
        assert "copy" not in checks[1][2] and "1" not in checks[1][2], checks
        assert not errors, errors
    finally:
        ctx.close()

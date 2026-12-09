"""ACL-3131: одинаковые кампании одной формы - «X» и «X copy N» в билдере, а не отказ Check plan.

Настоящий ящик билдера в офлайн-Chromium (тот же стенд, что ACL-3085): страница целиком,
все её скрипты вместе, сеть - только перехваченные маршруты страницы, тестовые данные.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_acl3085_rail_duplicate_browser import (  # noqa: E402,F401
    FORM_JS, REPORT, _card_dup, _names, _ok_all, _seed, _settle, browser, page,
)


def _own(p, n, name, account="Demo"):
    """Своё имя карточки `n` - как двойной щелчок по имени."""
    p.evaluate("([a, n, v]) => cbCommitCampaignName((" + FORM_JS + ")(a).querySelectorAll('.cb-slot')[n], v)",
               [account, n, name])
    _settle(p)


def _copy_n(p, account="Demo"):
    return p.evaluate("(a) => Array.from((" + FORM_JS + ")(a).querySelectorAll('.cb-slot')).map(s => s.querySelector('.cb-copy-n').value)",
                      account)


def test_the_later_twin_is_numbered_and_the_form_sends_distinct_names(page):
    _seed(page, count=2)
    _own(page, 0, "Twin")
    _own(page, 1, "Twin")
    assert _names(page) == ["Twin", "Twin copy 1"]
    assert _copy_n(page) == ["", "1"], "номер хранится как у ⧉ (.cb-copy-n) и уходит в черновик"
    sent = page.evaluate("() => { const fd = new FormData((" + FORM_JS + ")('Demo')); return [fd.get('camp_0_name'), fd.get('camp_1_name')]; }")
    assert sent == ["Twin", "Twin copy 1"]
    _ok_all(page)
    assert page.locator("#cbd-body .cbd-ind-warn").count() == 0, "после номера △ «Same name» не остаётся"


def test_identical_auto_names_are_numbered_too(page):
    _seed(page, count=2)
    page.evaluate("""() => { const f = (""" + FORM_JS + """)('Demo'); const [a, b] = f.querySelectorAll('.cb-slot');
      b.querySelector('[name$="_asset"]').value = a.querySelector('[name$="_asset"]').value; cbUpdateName(b); }""")
    _settle(page)
    a, b = _names(page)
    assert a and b == a + " copy 1"


def test_the_number_is_saved_with_the_card(page):
    _seed(page, count=2)
    _own(page, 0, "Twin")
    _own(page, 1, "Twin")
    saved = page.evaluate("""() => { const f = (""" + FORM_JS + """)('Demo');
      return Array.from(f.querySelectorAll('.cb-slot')).map(s => (cbKeep.readSlot(s).fields || {}).copy_n || ''); }""")
    assert saved == ["", "1"]


def test_a_hand_typed_copy_number_is_skipped(page):
    _seed(page, count=3)
    _own(page, 0, "Twin")
    _own(page, 1, "Twin copy 2")
    _own(page, 2, "Twin")
    assert _names(page) == ["Twin", "Twin copy 2", "Twin copy 3"]


def test_a_twin_number_stays_when_the_names_part(page):
    # Номер не снимается сам: по имени ищется квитанция кампании (name_receipt), снятый номер
    # отдал бы карточке чужую кампанию.
    _seed(page, count=2)
    _own(page, 0, "Twin")
    _own(page, 1, "Twin")
    _own(page, 0, "Other")
    assert _names(page) == ["Other", "Twin copy 1"]


def test_deleting_the_first_twin_keeps_the_later_name(page):
    _seed(page, count=2)
    _own(page, 0, "Twin")
    _own(page, 1, "Twin")
    page.evaluate("cbRemoveSlot((" + FORM_JS + ")('Demo').querySelector('.cb-slot'))")
    _settle(page)
    page.evaluate("(" + FORM_JS + ")('Demo').querySelectorAll('.cb-slot').forEach(s => cbUpdateName(s))")
    _settle(page)
    assert _names(page) == ["Twin copy 1"]


def test_an_old_draft_with_unnumbered_twins_is_numbered_before_any_send(page):
    # Старый черновик: две «Twin» без номера (таймер ещё не прошёл). Снимок для Check plan /
    # Publish (cbCollectFormData) нумерует сам, и часть карточек уходит уже «Twin copy 1».
    _seed(page, count=2)
    sent = page.evaluate("""() => { const f = (""" + FORM_JS + """)('Demo');
      f.querySelectorAll('.cb-slot').forEach(s => { s.querySelector('.cb-name-override').value = 'Twin';
        s.querySelector('.cb-copy-n').value = ''; s.querySelector('.cb-name-hidden').value = 'Twin'; });
      const fd = cbFormDataSkipping(f, {0: true}, cbCollectFormData(f)).body;
      return [fd.get('camp_count'), fd.get('camp_0_name')]; }""")
    assert sent == ["1", "Twin copy 1"]
    assert _copy_n(page) == ["", "1"]


def test_no_renumbering_while_the_account_is_building(page):
    _seed(page, count=2)
    page.evaluate("window.cbAccountBusy = () => true")
    page.evaluate("""() => { const f = (""" + FORM_JS + """)('Demo');
      f.querySelectorAll('.cb-slot').forEach(s => { s.querySelector('.cb-name-override').value = 'Twin';
        s.querySelector('.cb-copy-n').value = ''; cbUpdateName(s); });
      return cbNumberTwins(f).length; }""")
    _settle(page)
    assert _names(page) == ["Twin", "Twin"]


def test_a_duplicate_number_is_kept_when_the_original_is_renamed(page):
    _seed(page)
    base = _names(page)[0]
    _card_dup(page)
    _own(page, 0, "Other")
    assert _names(page) == ["Other", base + " copy 1"], "номер ⧉ - решение ACL-3085, его не снимаем"


def test_twins_in_different_accounts_keep_their_names(page):
    _seed(page, account=0, count=1)
    _seed(page, account=1, count=1)
    _own(page, 0, "Twin", account="Demo")
    _own(page, 0, "Twin", account="Other")
    assert _names(page, "Demo") == ["Twin"] and _names(page, "Other") == ["Twin"]


def test_texts_no_longer_say_check_plan_refuses_both():
    html = REPORT.read_text(encoding="utf-8")
    for gone in ("Check plan refuses both", "Check plan refuses campaigns with the same name"):
        assert gone not in html, gone

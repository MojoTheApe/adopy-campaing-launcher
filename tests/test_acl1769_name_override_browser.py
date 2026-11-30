"""ACL-1769: своё имя кампании доходит до `camp_N_name` (DOM, настоящий cbUpdateName).

Мутация, на которой тест обязан падать: в `cbUpdateName` обнулить чтение поля
override. Чистая `effectiveName` проверена отдельно (builder_layout_harness.cjs), но
только этот тест доказывает проводку «поле → скрытое имя, которое уходит на сервер».
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_builder_duplicate_buttons import browser, page  # noqa: E402,F401
from test_drawer_review_browser import add  # noqa: E402

HIDDEN = ".cbd-host .cb-slot:not([hidden]) .cb-name-hidden"
OVERRIDE = ".cbd-host .cb-slot:not([hidden]) .cb-name-override"
SLOT = ".cbd-host .cb-slot:not([hidden])"
EDITOR_NAME = SLOT + " [data-rename=campaign]"
EDIT = ".cb-name-edit"


def _open(p):
    add(p)
    p.locator(".cbd-camp-row").first.click()
    p.locator(".cbd-host .cb-slot:not([hidden]) [name$='_asset']").fill("Alpha")


def _rename(p, text, how="Enter"):
    p.locator(EDITOR_NAME).dblclick()
    p.fill(EDIT, text)
    if how == "Enter":
        p.keyboard.press("Enter")
    elif how == "blur":
        p.locator(SLOT + " [name$='_asset']").click()   # щелчок мимо поля
    else:
        p.keyboard.press("Escape")


def test_the_separate_own_name_input_is_gone(page):
    _open(page)
    assert page.locator(".cbd-host input.cb-name-override[type=text], .cbd-host [placeholder='Optional: your own name']").count() == 0
    assert page.locator(OVERRIDE).get_attribute("type") == "hidden"


def test_double_click_on_the_editor_name_renames_in_place(page):
    _open(page)
    auto = page.input_value(HIDDEN)
    assert auto
    assert page.locator(SLOT + " [data-auto-label]").is_visible()

    _rename(page, "My own name")                      # Enter saves
    assert page.input_value(HIDDEN) == "My own name", "своё имя не попало в camp_N_name"
    assert page.input_value(OVERRIDE) == "My own name"
    assert page.locator(SLOT + " [data-name-display]").text_content() == "My own name"
    page.wait_for_function("document.querySelector('.cbd-camp-name').textContent === 'My own name'")
    assert page.locator(SLOT + " [data-auto-label]").is_hidden(), "своё имя не отмечено"
    assert page.locator(EDIT).count() == 0

    _rename(page, "  Trimmed  ", "blur")               # уход из поля сохраняет
    assert page.input_value(HIDDEN) == "Trimmed"

    _rename(page, "Never saved", "esc")               # Escape отменяет
    assert page.input_value(HIDDEN) == "Trimmed"
    assert page.locator(EDIT).count() == 0

    _rename(page, "")                                  # пусто = собранное имя
    assert page.input_value(HIDDEN) == auto
    assert page.input_value(OVERRIDE) == ""
    assert page.locator(SLOT + " [data-auto-label]").is_visible()

    # Серверу уходит тот же набор полей: у своего имени нет `name`.
    keys = page.evaluate("() => Array.from(new FormData(document.querySelector('.cbd-host form.open-account-form')).keys())")
    assert not [k for k in keys if "override" in k], keys
    assert "camp_0_name" in keys

    _rename(page, "Kept")
    sent = page.evaluate("() => new FormData(document.querySelector('.cbd-host form.open-account-form')).get('camp_0_name')")
    assert sent == "Kept", "публикация получила не своё имя"
    page.evaluate("() => cbKeep.save()")
    saved = page.evaluate("() => localStorage.getItem('acl.builder.v2')")
    assert "name_override" in saved and "Kept" in saved


def _val(p, sel):
    """Значение поля первой карточки; первый щелчок пары может свернуть кампанию (карточка hidden)."""
    return p.evaluate("(s) => document.querySelector('.cb-slot ' + s).value", sel)


def test_double_click_on_the_tree_names_renames(page):
    _open(page)
    auto = _val(page, ".cb-name-hidden")
    row = page.locator(".cbd-camp-name").first
    row.dblclick()
    page.fill(EDIT, "Tree name")
    page.keyboard.press("Enter")
    assert _val(page, ".cb-name-hidden") == "Tree name"
    assert _val(page, ".cb-name-override") == "Tree name"
    page.wait_for_function("document.querySelector('.cbd-camp-name').textContent === 'Tree name'")

    page.locator(".cbd-camp-name").first.dblclick()
    page.fill(EDIT, "Dropped")
    page.keyboard.press("Escape")
    assert _val(page, ".cb-name-hidden") == "Tree name"

    page.locator(".cbd-camp-name").first.dblclick()
    page.fill(EDIT, "")
    page.keyboard.press("Enter")
    assert _val(page, ".cb-name-hidden") == auto

    # Набор: имя в дереве - в то же поле, что и «Ad set name».
    if page.locator(".cbd-set-name").count() == 0:
        page.locator(".cbd-camp-row").first.click()
    page.wait_for_selector(".cbd-set-name")
    page.locator(".cbd-set-name").first.dblclick()
    page.fill(EDIT, "Set own")
    page.keyboard.press("Enter")
    assert _val(page, ".cb-adset-name") == "Set own"
    page.wait_for_function("document.querySelector('.cbd-set-name').textContent === 'Set own'")
    page.locator(".cbd-set-name").first.dblclick()
    page.fill(EDIT, "")
    page.keyboard.press("Enter")
    assert _val(page, ".cb-adset-name") == ""


def test_a_draft_with_name_override_shows_it(page):
    _open(page)
    page.evaluate("""() => { const s = document.querySelector('.cbd-host .cb-slot:not([hidden])');
      s.querySelector('.cb-name-override').value = 'From an old draft'; cbUpdateName(s); }""")
    assert page.input_value(HIDDEN) == "From an old draft"
    assert page.locator(SLOT + " [data-auto-name]").text_content() == "From an old draft"
    assert page.locator(SLOT + " [data-auto-label]").is_hidden()


def test_a_repaint_mid_edit_keeps_what_was_typed(page):
    """ACL-3007: дерево перерисовывается (опрос сборки, добавление карточки) — набранное сохраняется."""
    _open(page)
    page.locator(".cbd-camp-name").first.dblclick()
    page.fill(EDIT, "Typed before repaint")
    page.evaluate("() => cbTree.paint()")
    # поле пережило перерисовку со всем набранным; Enter сохраняет как обычно
    assert page.locator(EDIT).count() == 1
    assert page.input_value(EDIT) == "Typed before repaint"
    page.evaluate("() => cbTree.paint()")                  # и вторая перерисовка подряд
    assert page.input_value(EDIT) == "Typed before repaint"
    page.keyboard.press("Enter")
    assert page.locator(EDIT).count() == 0
    assert _val(page, ".cb-name-override") == "Typed before repaint"
    page.wait_for_function("document.querySelector('.cbd-camp-name').textContent === 'Typed before repaint'")


def test_an_own_name_saved_in_the_draft_is_shown_after_a_reload(page):
    _open(page)
    _rename(page, "Reloaded own name")
    page.evaluate("() => cbKeep.save()")
    saved = page.evaluate("() => localStorage.getItem('acl.builder.v2')")
    assert "Reloaded own name" in saved
    page.reload()
    page.evaluate("cbDrawer.open()")
    page.wait_for_function("document.querySelectorAll('.cbd-camp').length > 0")
    assert page.locator(".cbd-camp-name").first.text_content() == "Reloaded own name"
    page.locator(".cbd-camp-row").first.click()
    assert page.locator(EDITOR_NAME).text_content() == "Reloaded own name"
    assert page.locator(SLOT + " [data-auto-label]").is_hidden()
    assert _val(page, ".cb-name-hidden") == "Reloaded own name"


def test_the_publish_plan_uses_the_own_name_like_the_old_override(page, tmp_path):
    """Критерий 4: форма -> серверный разбор -> план создателя; имя кампании — своё."""
    from src.fb_ads_rpa.build_draft import slots_to_campaign_drafts
    from src.fb_api import creator as cr
    from src.web import app as web

    _open(page)
    _rename(page, "Own plan name")
    entries = page.evaluate("() => Array.from(new FormData(document.querySelector('.cbd-host form.open-account-form')).entries())")
    fields = {k: v for k, v in entries if isinstance(v, str)}
    fields.setdefault("camp_0_budget", "20")
    fields["camp_0_budget"] = fields["camp_0_budget"] or "20"
    assert not [k for k in fields if "override" in k]
    country, label, slots = web._parse_build_upload_form(fields)
    assert slots and slots[0]["name"] == "Own plan name"
    [draft] = slots_to_campaign_drafts(slots, account_label=label, country=country)
    # то, что в плане подставляет аккаунт и файлы, а не имя
    draft.ad_account_id = "act_" + "1" * 9
    draft.link = "https://example.invalid/l"
    draft.page_id = "1" * 5
    for st in draft.ad_sets:
        st.daily_budget = 20.0
        for ad in st.ads:
            f = tmp_path / "1000_img.png"
            f.write_bytes(b"x")
            ad.creative_path, ad.creative_filename = str(f), f.name
    plan = cr.plan_from_draft(draft)
    assert plan.name == "Own plan name"
    assert plan.ad_sets[0].name == "Own plan name"

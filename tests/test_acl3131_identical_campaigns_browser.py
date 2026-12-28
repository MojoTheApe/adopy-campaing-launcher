"""ACL-3131: одинаковые кампании одной формы - «X» и «X copy N» в билдере, а не отказ Check plan.

Настоящий ящик билдера в офлайн-Chromium (тот же стенд, что ACL-3085): страница целиком,
все её скрипты вместе, сеть - только перехваченные маршруты страницы, тестовые данные.

Правила (ревью R1209I):
- номер ставится, когда карточки уходят (снимок Check plan / Publish) или переносятся, а не пока
  человек правит поля: у двух пустых карточек одно собранное имя;
- номер двойника снимается, когда имя снова одно, пока под этим именем карточка не публиковалась;
- карточка, уже опубликованная под «X» (по имени найдётся её квитанция), остаётся «X»: номер получает
  другая, даже верхняя; пришедшая переносом - тоже она.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_acl3085_rail_duplicate_browser import (  # noqa: E402,F401
    FORM_JS, REPORT, _card_dup, _names, _ok_all, _seed, _settle, browser, page,
)


def _form(account="Demo"):
    return "(" + FORM_JS + ")('" + account + "')"


def _own(p, n, name, account="Demo"):
    """Своё имя карточки `n` - как двойной щелчок по имени."""
    p.evaluate("([n, v]) => cbCommitCampaignName(" + _form(account) + ".querySelectorAll('.cb-slot')[n], v)", [n, name])
    _settle(p)


def _send(p, account="Demo"):
    """Снимок Check plan / Publish; возвращает имена, которые ушли бы на сервер."""
    return p.evaluate("""() => { const fd = cbCollectFormData(""" + _form(account) + """);
      const n = +fd.get('camp_count'); return Array.from({length: n}, (_, i) => fd.get('camp_' + i + '_name')); }""")


def _hidden(p, cls, account="Demo"):
    return p.evaluate("(c) => Array.from(" + _form(account) + ".querySelectorAll('.cb-slot')).map(s => s.querySelector(c).value)",
                      "." + cls)


def _published(p, n, account="Demo"):
    """Карточка `n` ушла в Publish под своим нынешним именем (как cbPostPublish -> cbMarkSent)."""
    p.evaluate("""(n) => { const f = """ + _form(account) + """; const fd = cbCollectFormData(f);
      const keep = new FormData(); ['account_label', 'country'].forEach(k => keep.set(k, fd.get(k)));
      keep.set('camp_count', '1'); keep.set('camp_0_name', f.querySelectorAll('.cb-slot')[n].querySelector('.cb-name-hidden').value);
      cbMarkSent(keep); }""", n)
    _settle(p)


def _edit(p, n, field, value, account="Demo"):
    p.evaluate("""([n, field, value]) => { const s = """ + _form(account) + """.querySelectorAll('.cb-slot')[n];
      const el = s.querySelector('[name$="_' + field + '"]'); el.value = value; cbUpdateName(s); }""", [n, field, value])
    _settle(p)


def _stop_background_check(p, account="Demo"):
    """ACL-3294: the name edits scheduled a background check (cbDrawerScheduleCheck, 350 ms); the fake server
    answers it without a plan. Cancel the timer and bump the version so an in-flight answer is ignored, as the
    page does for a superseded check, before a test applies its own plan."""
    p.evaluate("() => { const f = " + _form(account) + "; clearTimeout(f._drawerTimer); f._drawerCheck = (f._drawerCheck || 0) + 1; }")


# ── F1: правка полей не нумерует, номер двойника снимается ─────────────────

def test_two_blank_cards_get_no_number_while_they_are_filled_in(page):
    page.evaluate("() => { const f = " + _form() + "; cbAddSlot(f); cbAddSlot(f); }")
    _settle(page)
    a, b = _names(page)
    assert a == b and " copy" not in b, "одинаковые собранные имена пустых карточек - не повод для номера"
    _edit(page, 1, "asset", "Zebra")
    _edit(page, 1, "age", "25")
    names = _names(page)
    assert names[0] != names[1] and not any(" copy" in n for n in names), names
    assert not any(" copy" in n for n in _send(page))
    assert _hidden(page, "cb-copy-n") == ["", ""]


def test_the_background_drawer_check_numbers_nothing_while_cards_are_edited(page):
    # Ящик проверяет форму через ~350 мс после каждого ввода (cbDrawerScheduleCheck) - без номеров.
    page.evaluate("() => { const f = " + _form() + "; cbAddSlot(f); cbAddSlot(f); }")
    page.evaluate("""() => { const s = """ + _form() + """.querySelectorAll('.cb-slot')[1];
      const el = s.querySelector('[name$="_budget"]'); el.value = '20'; el.dispatchEvent(new Event('input', {bubbles: true})); }""")
    page.wait_for_timeout(900)
    assert not any(" copy" in n for n in _names(page)), _names(page)
    assert _hidden(page, "cb-copy-n") == ["", ""]


def test_twins_are_numbered_when_they_are_sent_and_the_number_is_saved(page):
    _seed(page, count=2)
    _own(page, 0, "Twin")
    _own(page, 1, "Twin")
    assert _send(page) == ["Twin", "Twin copy 1"]
    assert _names(page) == ["Twin", "Twin copy 1"]
    assert _hidden(page, "cb-copy-n") == ["", "1"] and _hidden(page, "cb-twin-n") == ["", "1"]
    saved = page.evaluate("Array.from(" + _form() + ".querySelectorAll('.cb-slot')).map(s => cbKeep.readSlot(s).fields)")
    assert [f.get("copy_n") for f in saved] == [None, "1"] and [f.get("twin_n") for f in saved] == [None, "1"]
    _ok_all(page)
    assert page.locator("#cbd-body .cbd-ind-warn").count() == 0


def test_a_twin_number_goes_away_when_the_unpublished_card_is_edited_apart(page):
    _seed(page, count=2)
    _own(page, 0, "Twin")
    _own(page, 1, "Twin")
    _send(page)
    _own(page, 0, "Other")
    assert _names(page) == ["Other", "Twin"], "двойника нет, публикации не было - номер снят"
    assert _hidden(page, "cb-twin-n") == ["", ""]


def test_a_published_twin_keeps_its_number(page):
    _seed(page, count=2)
    _own(page, 0, "Twin")
    _own(page, 1, "Twin")
    _send(page)
    _published(page, 1)                                   # «Twin copy 1» ушла в Publish: у имени квитанция
    _own(page, 0, "Other")
    assert _names(page) == ["Other", "Twin copy 1"]
    assert _hidden(page, "cb-sent-as") == ["", "Twin copy 1"]


def test_a_twin_number_stays_when_the_published_original_is_deleted_or_renamed(page):
    # «Twin» ушла в Publish: у имени квитанция. Её карточку удалили / переименовали - вторая не
    # возвращается к «Twin», иначе она продолжила бы чужую кампанию.
    for action in ("cbRemoveSlot(s)", "cbCommitCampaignName(s, 'Other')"):
        page.evaluate("() => { const f = " + _form() + "; f.querySelectorAll('.cb-slot').forEach(s => cbRemoveSlot(s)); }")
        _seed(page, count=2)
        _own(page, 0, "Twin")
        _own(page, 1, "Twin")
        _send(page)
        _published(page, 0)
        page.evaluate("() => { const s = " + _form() + ".querySelector('.cb-slot'); " + action + "; }")
        _settle(page)
        page.evaluate(_form() + ".querySelectorAll('.cb-slot').forEach(s => cbUpdateName(s))")
        _settle(page)
        assert _names(page)[-1] == "Twin copy 1", (action, _names(page))


def test_a_name_of_a_build_job_stays_taken_after_its_card_is_gone(page):
    _seed(page, count=2)
    _own(page, 0, "Twin")
    _own(page, 1, "Twin")
    _send(page)
    page.evaluate("window.cbBuild.dot = (slot, n) => (n === 'Twin' ? { state: 'build-ok', sign: '✓', why: 'Built' } : null)")
    page.evaluate("cbRemoveSlot(" + _form() + ".querySelector('.cb-slot'))")
    _settle(page)
    page.evaluate(_form() + ".querySelectorAll('.cb-slot').forEach(s => cbUpdateName(s))")
    _settle(page)
    assert _names(page) == ["Twin copy 1"]


def test_publish_marks_the_cards_of_the_snapshot_not_the_current_holder_of_the_name(page):
    _seed(page, count=2)
    _own(page, 0, "X")
    _own(page, 1, "Y")
    # Снимок отправляет только первую («X»); до запроса её переименовали, а вторая стала «X».
    page.evaluate("""() => { const f = """ + _form() + """;
      window.__fd = cbFormDataSkipping(f, {1: true}, cbCollectFormData(f)).body; }""")
    _own(page, 0, "Z")
    _own(page, 1, "X")
    page.evaluate("cbMarkSent(window.__fd)")
    _settle(page)
    assert _hidden(page, "cb-sent-as") == ["X", ""]


def test_a_duplicate_number_is_never_released(page):
    _seed(page)
    base = _names(page)[0]
    _card_dup(page)
    _own(page, 0, "Other")
    assert _names(page) == ["Other", base + " copy 1"], "номер ⧉ - решение ACL-3085, его не снимаем"


# ── F2: опубликованная остаётся «X», номер у той, что стала двойником ──────

def test_renaming_an_upper_card_onto_a_published_lower_name_numbers_the_upper(page):
    _seed(page, count=2)
    _own(page, 1, "Live")
    _published(page, 1)
    _own(page, 0, "Live")
    assert _send(page) == ["Live copy 1", "Live"], "нижняя опубликована под «Live»: имя за ней"
    assert _hidden(page, "cb-sent-as")[1] == "Live"


def test_editing_an_upper_card_into_a_published_lower_auto_name_numbers_the_upper(page):
    _seed(page, count=2)
    lower = _names(page)[1]
    _published(page, 1)
    asset = page.evaluate(_form() + ".querySelectorAll('.cb-slot')[1].querySelector('[name$=\"_asset\"]').value")
    _edit(page, 0, "asset", asset)
    _send(page)                       # (фоновая проверка ящика могла пронумеровать и раньше - тем же правилом)
    assert _names(page) == [lower + " copy 1", lower]


def test_a_card_dragged_next_to_a_published_one_takes_the_number(page):
    _seed(page, account=0, count=1)
    page.evaluate("""() => { const f = document.querySelectorAll('form.open-account-form');
      cbAddSlot(f[1]); const s = f[1].querySelector('.cb-slot');
      s.querySelector('[name$="_asset"]').value = f[0].querySelector('[name$="_asset"]').value; cbUpdateName(s); }""")
    _settle(page)
    _published(page, 0, account="Other")
    name = _names(page, "Other")[0]
    page.evaluate("""async () => { const f = document.querySelectorAll('form.open-account-form');
      await cbMove.run({ kind: 'camp', slot: f[0].querySelector('.cb-slot'), destForm: f[1] }); }""")
    _settle(page)
    assert _names(page, "Other") == [name, name + " copy 1"]
    # Перенесённую ставим наверх: номер остаётся за ней, а не переходит к опубликованной.
    page.evaluate("() => { const f = " + _form("Other") + "; const ss = f.querySelectorAll('.cb-slot'); ss[0].before(ss[1]); }")
    _send(page, "Other")
    assert _names(page, "Other") == [name + " copy 1", name]


def test_a_dragged_card_above_an_unpublished_twin_is_the_one_numbered(page):
    _seed(page, count=2)
    _own(page, 0, "Twin")
    _own(page, 1, "Twin")
    page.evaluate("() => { const f = " + _form() + "; cbNumberTwins(f, f.querySelector('.cb-slot')); }")
    assert _names(page) == ["Twin copy 1", "Twin"]


# ── отправка, подмножество, сборка ─────────────────────────────────────────

def test_check_plan_of_one_card_numbers_first_and_sends_only_it(page):
    _seed(page, count=2)
    _own(page, 0, "Twin")
    _own(page, 1, "Twin")
    sent = page.evaluate("""() => { const f = """ + _form() + """; const s = f.querySelectorAll('.cb-slot')[1];
      const fd = cbPlanFormData(f, [s]); return [fd.get('camp_count'), fd.get('camp_0_name')]; }""")
    assert sent == ["1", "Twin copy 1"]


def test_an_old_draft_with_unnumbered_twins_is_numbered_before_a_subset_send(page):
    _seed(page, count=2)
    sent = page.evaluate("""() => { const f = """ + _form() + """;
      f.querySelectorAll('.cb-slot').forEach(s => { s.querySelector('.cb-name-override').value = 'Twin';
        s.querySelector('.cb-copy-n').value = ''; s.querySelector('.cb-name-hidden').value = 'Twin'; });
      const fd = cbFormDataSkipping(f, {0: true}, cbCollectFormData(f)).body;
      return [fd.get('camp_count'), fd.get('camp_0_name')]; }""")
    assert sent == ["1", "Twin copy 1"]


def test_a_hand_typed_copy_number_is_skipped(page):
    _seed(page, count=3)
    _own(page, 0, "Twin")
    _own(page, 1, "Twin copy 2")
    _own(page, 2, "Twin")
    assert _send(page) == ["Twin", "Twin copy 2", "Twin copy 3"]


def test_three_twins_and_the_middle_one_deleted(page):
    _seed(page, count=3)
    for i in range(3):
        _own(page, i, "Twin")
    assert _send(page) == ["Twin", "Twin copy 1", "Twin copy 2"]
    page.evaluate("cbRemoveSlot(" + _form() + ".querySelectorAll('.cb-slot')[1])")
    _settle(page)
    page.evaluate(_form() + ".querySelectorAll('.cb-slot').forEach(s => cbUpdateName(s))")
    _settle(page)
    assert _names(page) == ["Twin", "Twin copy 2"], "«Twin» ещё занята первой: номер третьей не снят и не сдвинут"


def test_no_renumbering_while_the_account_is_building(page):
    _seed(page, count=2)
    page.evaluate("window.cbAccountBusy = () => true")
    page.evaluate("""() => { const f = """ + _form() + """;
      f.querySelectorAll('.cb-slot').forEach(s => { s.querySelector('.cb-name-override').value = 'Twin';
        s.querySelector('.cb-copy-n').value = ''; cbUpdateName(s); });
      return cbNumberTwins(f).length; }""")
    _settle(page)
    assert _names(page) == ["Twin", "Twin"]


def test_twins_in_different_accounts_keep_their_names(page):
    _seed(page, account=0, count=1)
    _seed(page, account=1, count=1)
    _own(page, 0, "Twin", account="Demo")
    _own(page, 0, "Twin", account="Other")
    assert _send(page, "Demo") == ["Twin"] and _send(page, "Other") == ["Twin"]


def test_texts_no_longer_say_check_plan_refuses_both():
    html = REPORT.read_text(encoding="utf-8")
    for gone in ("Check plan refuses both", "Check plan refuses campaigns with the same name"):
        assert gone not in html, gone
    assert "on Check with Meta or Publish one of them gets “" in html


def test_an_unnumbered_twin_shows_the_warning_with_the_outcome(page):
    _seed(page, count=2)
    page.evaluate("window.cbAccountBusy = () => true")      # номер не ставится - видно предупреждение
    _own(page, 0, "Twin")
    _own(page, 1, "Twin")
    page.evaluate("window.cbAccountBusy = () => false")
    _ok_all(page)
    why = page.evaluate("Array.from(document.querySelectorAll('#cbd-body .cbd-ind-warn')).map(e => e.title)")
    assert len(why) == 2 and all("one of them gets “Twin copy N”" in w for w in why), why


# ── Раунд 2 (ревью R1209I): R2-F1…R2-F4 ─────────────────────────────────────

def test_a_published_twin_keeps_its_number_when_a_field_changes_and_is_set_back(page):
    # R2-F1: «X copy 1» ушла в Publish; поле поменяли и вернули - снова «X copy 1», а не «X copy 2»
    # (под «X copy 1» её квитанция: новый номер дал бы вторую кампанию вместо продолжения).
    page.evaluate("() => { const f = " + _form() + "; cbAddSlot(f); cbAddSlot(f); }")
    _settle(page)
    base = _names(page)[0]
    assert _send(page) == [base, base + " copy 1"]
    _published(page, 1)
    age = page.evaluate("() => " + _form() + ".querySelectorAll('.cb-slot')[1].querySelector('[name$=\"_age\"]').value")
    _edit(page, 1, "age", "25" if age != "25" else "35")
    assert _names(page)[1] != base + " copy 1" and _names(page)[1].endswith(" copy 1"), _names(page)
    _edit(page, 1, "age", age)
    assert _names(page) == [base, base + " copy 1"]
    assert _send(page) == [base, base + " copy 1"]


@pytest.mark.parametrize("late", [False, True], ids=["read-at-once", "read-after-background-check"])
def test_the_drawer_check_gives_each_twin_its_own_verdict(page, late):
    # R2-F2: фоновая проверка идёт без номеров, сервер публикует повтор как «Twin copy 1» - строка плана
    # «Twin copy 1» принадлежит нижней карточке: её ошибка - у неё, верхняя чистая.
    _seed(page, count=2)
    _own(page, 0, "Twin")
    _own(page, 1, "Twin")
    if late:
        # Make the race certain instead of timing-dependent: a background check is pending right now
        # (as after any edit), so without _stop_background_check its plan-less answer lands below.
        page.evaluate("() => cbDrawerScheduleCheck(" + _form() + ")")
        assert page.evaluate("Array.from(" + _form() + ".querySelectorAll('.cb-slot')).every(s => s._drawerResult.state === 'wait')")
    _stop_background_check(page)
    page.evaluate("""() => cbDrawerApplyPlan(""" + _form() + """, [
      {'Campaign Name': 'Twin', errors: [], warnings: []},
      {'Campaign Name': 'Twin copy 1', errors: ['Ad 1: creative file is missing'],
       warnings: ["Campaign 'Twin' appears twice in this form; the second is published as 'Twin copy 1'."]}], '')""")
    if late:
        # ACL-3294: the background check scheduled by the name edits (350 ms after the last one) answers
        # here; the fake server has no plan, so it used to overwrite the verdicts with "Invalid check response".
        page.wait_for_timeout(1000)
    got = page.evaluate("Array.from(" + _form() + ".querySelectorAll('.cb-slot')).map(s => [s._drawerResult.state, s._drawerResult.why])")
    assert got[0][0] == "ok", got
    assert got[1][0] == "bad" and "creative file is missing" in got[1][1], got


def test_a_twin_made_while_the_account_is_busy_is_marked_with_the_name_the_server_gives_it(page):
    # R2-F3: двойник появился между batch.add и снимком pump() (аккаунт уже занят, номера не ставятся):
    # в снимке два «Twin», сервер опубликует второй как «Twin copy 1» - так его карточка и помечается.
    _seed(page, count=2)
    _own(page, 0, "Twin")
    _own(page, 1, "Other")
    page.evaluate("window.cbAccountBusy = () => true")
    _own(page, 1, "Twin")
    page.evaluate("() => { window.__fd = cbCollectFormData(" + _form() + "); }")
    assert page.evaluate("[window.__fd.get('camp_0_name'), window.__fd.get('camp_1_name')]") == ["Twin", "Twin"]
    page.evaluate("cbMarkSent(window.__fd)")
    _settle(page)
    assert _hidden(page, "cb-sent-as") == ["Twin", "Twin copy 1"]
    page.evaluate("window.cbAccountBusy = () => false")
    assert _send(page) == ["Twin", "Twin copy 1"], "номер берётся из имени, под которым карточка ушла"
    page.evaluate("cbRemoveSlot(" + _form() + ".querySelectorAll('.cb-slot')[0])")
    _settle(page)
    assert _names(page) == ["Twin copy 1"], "«Twin» - квитанция удалённой карточки: номер не снимается"


def test_the_published_mark_of_a_snapshot_without_slots_follows_the_server_names(page):
    _seed(page, count=2)
    _own(page, 0, "Twin")
    _own(page, 1, "Twin")
    page.evaluate("""() => { const f = """ + _form() + """; const fd = new FormData();
      fd.set('account_label', 'Demo'); fd.set('camp_count', '2');
      fd.set('camp_0_name', 'Twin'); fd.set('camp_1_name', 'Twin'); cbMarkSent(fd); }""")
    _settle(page)
    assert _hidden(page, "cb-sent-as") == ["Twin", "Twin copy 1"]


def test_a_released_twin_number_gives_back_the_duplicate_number(page):
    # R2-F4: ⧉-копия «X copy 1» столкнулась с другой «X copy 1» и стала «X copy 2»; когда столкновения
    # нет, она снова «X copy 1» (номер ⧉ - решение ACL-3085), а не голое «X».
    _seed(page)
    base = _names(page)[0]
    _card_dup(page)
    _own(page, 0, base + " copy 1")
    assert _send(page) == [base + " copy 1", base + " copy 2"]
    assert _hidden(page, "cb-twin-was") == ["", "1"]
    saved = page.evaluate("cbKeep.readSlot(" + _form() + ".querySelectorAll('.cb-slot')[1]).fields")
    assert saved.get("twin_was") == "1" and saved.get("twin_n") == "2"
    _own(page, 0, "Other")
    assert _names(page) == ["Other", base + " copy 1"]
    assert _hidden(page, "cb-twin-n") == ["", ""] and _hidden(page, "cb-twin-was") == ["", ""]


def test_the_page_twin_rule_matches_the_server_rule(page):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from src.fb_ads_rpa.build_draft import number_twin_names
    cases = [
        ["X", "X"], ["X", "X", "X"], ["X", "X copy 2", "X"], ["X", "Y", "X", "Y"],
        ["X copy 1", "X copy 1"], ["", "", "X"], ["X", "X copy 1", "X", "X copy 1"],
    ]
    for names in cases:
        assert page.evaluate("(n) => cbServerTwinNames(n)", names) == number_twin_names(names), names


# ── Раунд 3 (R3-F2): сбой учёта двойников не останавливает Publish ─────────

def test_publish_still_posts_when_the_sent_name_bookkeeping_throws(page):
    _seed(page, count=2)
    _own(page, 0, "Twin")
    _own(page, 1, "Twin")
    got = page.evaluate("""async () => {
      const posted = [], warned = [];
      const realWarn = console.warn; console.warn = (m) => { warned.push(String(m)); };
      window.cbMarkSent = () => { throw new Error('boom'); };
      window.fetch = (url, init) => { posted.push(String(url));
        return Promise.resolve(new Response(JSON.stringify({job_id: 'j1'}), {status: 200})); };
      try {
        const fd = cbCollectFormData(""" + _form() + """);
        const res = await cbPostPublish(fd);
        return {posted, warned, res};
      } finally { console.warn = realWarn; }
    }""")
    assert got["posted"] == ["/publish-jobs"], got
    assert got["res"] == {"job_id": "j1"}
    assert any("ACL-3131 twin names: boom" in w for w in got["warned"]), got["warned"]


def test_a_snapshot_is_still_taken_when_twin_numbering_throws(page):
    _seed(page, count=2)
    _own(page, 0, "Twin")
    _own(page, 1, "Twin")
    page.evaluate("() => { window.cbNumberTwins = () => { throw new Error('boom'); }; }")
    assert _send(page) == ["Twin", "Twin"], "без номеров, но снимок есть: сервер сам пронумерует повтор"


# ── черновик: перезагрузка и ленивая гидратация ────────────────────────────

from test_acl2672_lazy_builder_browser import _build, _campaigns_on_server, _until, make, Profile  # noqa: E402,F401
from test_acl2672_lazy_builder_browser import _local_dir  # noqa: E402,F401
from test_acl3085_rail_duplicate_browser import _server_fields  # noqa: E402


def _twin_draft(p):
    """Две «Twin» в Mexico/Demo, пронумерованы снимком, вторая ушла в Publish."""
    _build(p, "mexico", "Demo", "Gold")
    _build(p, "mexico", "Demo", "Gold")
    _until(lambda: len(_campaigns_on_server().get("mexico|Demo") or []) == 2, p)
    p.evaluate("""() => { const f = document.querySelector('form.open-account-form');
      f.querySelectorAll('.cb-slot').forEach(s => cbCommitCampaignName(s, 'Twin')); cbCollectFormData(f);
      const fd = new FormData(); fd.set('account_label', 'Demo'); fd.set('country', f.querySelector('[name="country"]').value);
      fd.set('camp_count', '1'); fd.set('camp_0_name', 'Twin copy 1'); cbMarkSent(fd); }""")
    _until(lambda: (_server_fields("mexico|Demo")[1:2] or [{}])[0].get("sent_as") == "Twin copy 1", p)


def test_twin_numbers_and_the_published_mark_survive_reload(make):
    prof = make(eager=["mexico"])
    p = prof.open()
    _twin_draft(p)
    fields = _server_fields("mexico|Demo")
    assert [f.get("copy_n") for f in fields] == [None, "1"] and [f.get("twin_n") for f in fields] == [None, "1"], fields
    local = json.loads(p.evaluate("localStorage.getItem('acl.builder.v2')"))
    assert local["forms"]["mexico|Demo"]["campaigns"][1]["fields"]["sent_as"] == "Twin copy 1"
    p.reload()
    p.wait_for_function("window.cbSrv && cbSrv.ready()", polling=100)
    p.wait_for_function("document.querySelectorAll('form.open-account-form .cb-slot').length === 2", timeout=8000)
    p.wait_for_timeout(300)
    assert p.evaluate("Array.from(document.querySelectorAll('.cb-slot .cb-name-hidden')).map(h => h.value)") == ["Twin", "Twin copy 1"]
    # После перезагрузки опубликованная не теряет номер, даже когда первая переименована.
    p.evaluate("cbCommitCampaignName(document.querySelector('.cb-slot'), 'Other')")
    p.wait_for_timeout(300)
    assert p.evaluate("Array.from(document.querySelectorAll('.cb-slot .cb-name-hidden')).map(h => h.value)") == ["Other", "Twin copy 1"]


def test_twin_numbers_survive_lazy_hydration_from_the_server_only(make):
    seed = make(eager=["mexico"])
    sp = seed.open()
    _twin_draft(sp)
    seed.close()
    fresh = make(eager=["mexico"])                         # новый профиль: пустой localStorage, только сервер
    fp = fresh.open()
    fp.wait_for_function("document.querySelectorAll('form.open-account-form .cb-slot').length === 2", timeout=8000)
    fp.wait_for_timeout(300)
    assert fp.evaluate("Array.from(document.querySelectorAll('.cb-slot .cb-name-hidden')).map(h => h.value)") == ["Twin", "Twin copy 1"]
    assert fp.evaluate("Array.from(document.querySelectorAll('.cb-slot .cb-twin-n')).map(i => i.value)") == ["", "1"]
    assert fp.evaluate("Array.from(document.querySelectorAll('.cb-slot .cb-sent-as')).map(i => i.value)") == ["", "Twin copy 1"]

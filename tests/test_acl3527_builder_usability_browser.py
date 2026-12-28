"""ACL-3527: билдером удобнее пользоваться (офлайн-Chromium, настоящий шаблон, выдуманные данные).

Проверяется то, что видит человек: подвал, причины отказа, «Published …», вкладки, список файлов, клавиатура.
"""
from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_acl2353_review_browser as review  # noqa: E402
from test_acl2353_review_browser import _checked, _names, _open, _publish, _ready, _real, _settle  # noqa: E402
from test_builder_duplicate_buttons import browser  # noqa: E402,F401
from test_drawer_review_browser import add  # noqa: E402

LONG = ("Meta refused the video file: it is longer than this placement allows (code 100). "
        "Nothing was published, the campaign was removed again. Choose a shorter file and publish again.")


TARGETS = [{"code": "FX_Broad", "label": "FX_Broad", "fb_interest": "Investment"},
           {"code": "FX_Wide", "label": "FX_Wide", "fb_interest": "Trading"}]


@pytest.fixture
def ui(browser, monkeypatch):  # noqa: F811
    plain = review._page_html
    monkeypatch.setattr(review, "_page_html", lambda backend: plain(backend).replace(
        "REF = {};", "REF = " + json.dumps({"targetings": TARGETS}) + ";", 1))
    p, fake, errors, ctx = _open(browser, size=(1280, 720))
    yield p, fake
    ctx.close()
    assert not _real(errors), errors


def _job(p, fake, results):
    """Ответы задания: `results` - callable(имена) -> список итогов, как у /publish-jobs/<id>."""
    def reply(route):
        names = _names(fake.jobs[-1]) if fake.jobs else []
        rows = results(names)
        ok = all(r["publishable"] for r in rows)
        if route.request.url.endswith("/progress"):
            route.fulfill(json={"status": "done", "errors": [], "campaigns": [
                {"name": r["campaign_name"], "result": r, "step": "x", "ts": fake.finished} for r in rows]})
        else:
            route.fulfill(json={"job_id": "job-1", "status": "done", "fb_backend": "api", "errors": [], "total": len(rows),
                                "done_count": len(rows), "results": rows, "publishable": ok})
    fake.finished = datetime.now(timezone.utc).isoformat()
    p.route(re.compile(r"/publish-jobs/job-"), reply)


def _row(name, ok=True, error=None):
    return {"campaign_name": name, "publishable": ok, "success": ok, "error": error}


def _open_card(p, n=0, level=None):
    p.evaluate("(n) => cbTree.open(document.querySelectorAll('.cbd-camp')[n].dataset.camp)", n)
    if level:
        p.locator(f".cbd-seg [data-level='{level}']").click()


def _level(p):
    return p.evaluate("cbTree.level()")


# ── подвал ──────────────────────────────────────────────────────────────

def test_footer_is_short_and_add_opens_everything_that_starts_something(ui):
    p, _ = ui
    for sel in (".cbd-pick-country", ".cbd-pick-account", "[data-act='add-picked']", "[data-act='add-country']",
                "[data-act='connect-picked']", "[data-act='remove-picked-empty']"):
        assert p.locator(f"#cbd-foot {sel}").is_hidden(), sel
    assert "+ Add" in p.locator(".cbd-empty").inner_text(), "пустой билдер не говорит, с чего начать"
    more = p.locator("[data-act='foot-add']")
    assert more.get_attribute("aria-expanded") == "false"
    more.click()
    assert more.get_attribute("aria-expanded") == "true"
    p.evaluate("cbTree.paint()")
    for sel in (".cbd-pick-country", ".cbd-pick-account", "[data-act='add-picked']", "[data-act='add-country']",
                "[data-act='connect-picked']", "[data-act='remove-picked-empty']"):
        assert p.locator(f"#cbd-foot {sel}").is_visible(), sel
    p.locator("[data-act='add-picked']").click()
    p.wait_for_selector(".cbd-camp")
    assert p.locator(".cbd-pick-country").is_hidden(), "кампания заведена - выбор закрывается"


def test_form_gets_the_height_back(browser):  # noqa: F811
    for size in ((1280, 720), (1536, 826), (390, 844)):
        p, _, errors, ctx = _open(browser, size=size)
        try:
            _ready(p)
            foot, page = p.evaluate("[document.querySelector('#cbd-foot').offsetHeight, innerHeight]")
            assert foot <= 130, (size, foot)          # раньше 324 из 720
            assert p.locator(".cbd-publish-all").is_visible() and p.locator(".cbd-plan").is_visible()
            assert not _real(errors), errors
        finally:
            ctx.close()


def test_archive_and_remove_appear_only_for_a_selection(ui):
    p, _ = ui
    _ready(p, count=2)
    both = p.locator("[data-act='archive-selected'], [data-act='remove-selected']")
    assert [both.nth(i).is_visible() for i in range(2)] == [False, False]
    p.locator(".cbd-tick-box").first.check()
    assert [both.nth(i).inner_text() for i in range(2)] == ["Archive selected (1)", "Remove selected (1)"]
    p.locator(".cbd-tick-box").first.uncheck()
    assert [both.nth(i).is_visible() for i in range(2)] == [False, False]


# ── что мешает Publish ──────────────────────────────────────────────────

def test_publish_is_off_names_actions_and_leads_to_the_field(ui):
    p, _ = ui
    add(p, valid=False)
    _checked(p)
    note = p.locator(".cbd-gate-reason")
    text = note.inner_text()
    assert "Publish is off" in text and "Choose a file" in text and "Enter a budget" in text
    assert "Media chosen" not in text and "Daily budget" not in text
    assert "Offer 0" not in text, "кампания одна - имя лишнее"
    note.get_by_role("button", name="Enter a budget").click()
    assert _level(p) == "campaign"
    assert p.evaluate("document.activeElement.name").endswith("_budget")
    note.get_by_role("button", name="Choose a file").click()
    assert _level(p) == "ad" and "cb-creative-search" in p.evaluate("document.activeElement.className")
    assert p.locator(".cbd-host .cb-creative-sel-wrap .cb-sel-dropdown").first.is_visible(), "список файлов сразу открыт"


def _bad_tabs(p):
    return p.evaluate("[...document.querySelectorAll('.cbd-seg .cbd-lv-bad')].map(b => b.dataset.level)")


def test_tabs_mark_every_level_that_switches_publish_off(ui):
    p, _ = ui
    add(p, valid=False)
    _checked(p)
    _open_card(p)
    assert _bad_tabs(p) == ["campaign", "ad"], "файла, бюджета и ссылки нет - отмечены оба раздела"
    p.evaluate("""() => { const slot = document.querySelector('.cb-slot');
      [[slot.querySelector('[name$="_budget"]'), '50'],
       [slot.closest('form').querySelector('input[name="tracking_link"]'), 'https://track.example.com/c?x={{ad.id}}']].forEach(([el, v]) => {
        el.value = v; el.dispatchEvent(new Event('input', {bubbles: true})); }); }""")
    p.wait_for_function("document.querySelectorAll('.cbd-seg .cbd-lv-bad').length === 1")
    assert _bad_tabs(p) == ["ad"]


def test_tabs_are_silent_for_a_campaign_the_footer_does_not_talk_about(ui):
    p, _ = ui
    _ready(p, count=2)
    p.evaluate("""() => { const b = document.querySelectorAll('.cb-slot')[1].querySelector('[name$="_budget"]');
      b.value = ''; b.dispatchEvent(new Event('input', {bubbles: true})); }""")
    p.wait_for_selector(".cbd-gate-reason")
    _open_card(p, 1)
    assert _bad_tabs(p) == ["campaign"]
    p.locator(".cbd-camp .cbd-tick-box, .cbd-camp input[type=checkbox]").first.check()   # уйдёт только первая
    p.wait_for_selector(".cbd-gate-reason", state="detached")
    assert _bad_tabs(p) == []


def test_publish_is_off_says_which_campaign(ui):
    p, _ = ui
    _ready(p, count=2)
    p.evaluate("""() => { const b = document.querySelectorAll('.cb-slot')[1].querySelector('[name$="_budget"]');
      b.value = ''; b.dispatchEvent(new Event('input', {bubbles: true})); }""")
    p.wait_for_selector(".cbd-gate-reason")
    names = p.locator(".cbd-camp-name").all_inner_texts()
    assert names[1] in p.locator(".cbd-gate-reason").inner_text()
    assert p.locator(".cbd-gate-fix").all_inner_texts() == ["Enter a budget"]
    p.locator(".cbd-gate-fix").click()
    assert p.evaluate("cbTree.active().name") == names[1]


# ── отказ публикации ────────────────────────────────────────────────────

def test_failed_publish_shows_the_whole_reason_and_opens_the_campaign(ui):
    p, fake = ui
    _ready(p, count=2)
    names = p.locator(".cbd-camp-name").all_inner_texts()
    _job(p, fake, lambda ns: [_row(ns[0]), _row(ns[1], False, LONG)])
    _publish(p)
    _settle(p)
    p.locator("#sfc-ok").click()
    p.wait_for_selector(".cbd-q-fix")
    queue = p.locator(".cbd-queue")
    assert LONG in queue.inner_text() and "account panel" not in queue.inner_text()
    line = p.locator(".cbd-q-fix")
    assert line.count() == 1 and names[1] in line.inner_text()
    p.wait_for_timeout(500)                    # итог задания перерисовывает очередь ещё раз
    size = line.evaluate("e => [e.scrollWidth, e.clientWidth, getComputedStyle(e).whiteSpace]")
    assert size[0] <= size[1] and size[2] == "normal", size
    assert p.evaluate("""() => document.querySelector('.cbd-queue').getBoundingClientRect().top
      >= document.querySelector('.cbd-publish-all').getBoundingClientRect().bottom""")
    line.click()
    assert p.evaluate("cbTree.active().name") == names[1]
    assert _level(p) == "ad" and "cb-creative-search" in p.evaluate("document.activeElement.className")


def test_no_facebook_page_is_the_reason_and_opens_the_page_field(ui):
    from src.fb_api.creator import MANUAL_PAGE_NOTICE

    p, fake = ui
    _ready(p)
    _job(p, fake, lambda ns: [{**_row(ns[0], False), "success": True, "manual_required": [MANUAL_PAGE_NOTICE]}])
    _publish(p)
    _settle(p)
    p.locator("#sfc-ok").click()
    line = p.locator(".cbd-q-fix")
    line.wait_for()
    assert MANUAL_PAGE_NOTICE in line.inner_text() and "Finished with errors" not in line.inner_text()
    p.wait_for_timeout(500)
    line.click()
    page = p.locator(".cbd-host .cb-page-select.cb-field-warn")      # фокус снимает сама загрузка Страниц
    assert _level(p) == "campaign" and page.is_visible()


@pytest.mark.parametrize("payload", [{"error": LONG}, {"error": LONG, "code": "forbidden"}])
def test_refused_request_shows_its_reason(ui, payload):
    p, fake = ui
    fake.job_reply = lambda body: (409, payload)
    _ready(p)
    _publish(p)
    _settle(p)
    p.locator("#sfc-ok").click()
    p.wait_for_selector(".cbd-q-fix")
    assert LONG in p.locator(".cbd-q-fix").inner_text()


def test_reasons_come_from_the_problem_list_and_the_job(ui):
    p, _ = ui
    got = p.evaluate("""() => [
      cbPublishFails({results: [{campaign_name: 'A', publishable: false, error: 'DO NOT PUBLISH AS IS',
        problems: [{severity: 'warning', title: 'W'}, {severity: 'blocking', title: 'Pixel is missing', action: 'choose a pixel'}]},
        {campaign_name: 'B', publishable: true}]}, ['A', 'B']),
      cbPublishFails({results: [], errors: ['Profile is logged out']}, ['A']),
      cbPublishFails({results: []}, ['A'])]""")
    assert got[0] == [{"name": "A", "why": "Pixel is missing → choose a pixel"}]
    assert got[1] == [{"name": "A", "why": "Profile is logged out"}]
    assert "without a result" in got[2][0]["why"]


# ── «Published 14:05» ───────────────────────────────────────────────────

def test_published_label_survives_reload_follows_edits_and_warns_again(ui):
    p, fake = ui
    _ready(p)
    _job(p, fake, lambda ns: [_row(n) for n in ns])
    _publish(p)
    _settle(p)
    assert p.locator(".rv-already").count() == 0
    p.locator("#sfc-ok").click()
    label = p.locator(".cbd-camp-pub")
    p.wait_for_function("document.querySelector('.cbd-camp-pub').textContent")
    want = "Published " + p.evaluate("(t) => new Date(t).toTimeString().slice(0, 5)", fake.finished)
    assert label.inner_text() == want
    p.reload()
    p.evaluate("cbDrawer.open()")
    p.wait_for_selector(".cbd-camp")
    assert label.inner_text() == want
    _open_card(p)
    p.wait_for_timeout(400)
    assert label.inner_text() == want, "открыть карточку - не правка"
    _checked(p)
    _publish(p)
    _settle(p)
    assert f"Already published at {want[10:]}, this will create a copy" in p.locator(".rv-already").inner_text()
    assert p.locator("#sfc-ok").is_enabled(), "повторная публикация не запрещена"
    p.locator("#sfc-cancel").click()
    p.locator(".cbd-seg [data-level='campaign']").click()
    budget = p.locator(".cbd-host [name$='_budget']")
    budget.fill("70")
    p.wait_for_function("document.querySelector('.cbd-camp-pub').textContent.includes('edited since')")
    budget.fill("20")
    p.wait_for_function("!document.querySelector('.cbd-camp-pub').textContent.includes('edited since')")
    # Копия - другая кампания: она не опубликована.
    p.locator(".cbd-camp-dup").first.click()
    p.wait_for_function("document.querySelectorAll('.cbd-camp').length === 2")
    assert p.locator(".cbd-camp-pub:visible").count() == 1
    assert not any("cb-pub" in b or "sent_d" in b for b in fake.jobs), "служебные поля на сервер не едут"


@pytest.mark.parametrize("backend, label", [("api", True), ("rpa", False)])
def test_manual_rpa_draft_is_not_called_published(ui, backend, label):
    """RPA answers `publishable` for a draft that nobody has published yet."""
    p, fake = ui
    _ready(p)
    _job(p, fake, lambda ns: [_row(n) for n in ns])
    _publish(p)
    _settle(p)
    p.evaluate("(b) => { window.ACL_FB_BACKEND = b; }", backend)
    with p.expect_response(re.compile(r"/publish-jobs/job-[^/]+/progress")):
        p.locator("#sfc-ok").click()
    p.wait_for_timeout(500)
    assert bool(p.locator(".cbd-camp-pub").text_content()) is label


def test_published_label_carries_the_date_when_not_today(ui):
    p, fake = ui
    _ready(p)
    day = datetime.now(timezone.utc) - timedelta(days=3)
    p.evaluate("""(at) => { const s = document.querySelector('.cb-slot');
      s.querySelector('.cb-pub').value = JSON.stringify({at: at, d: ''}); cbTree.paint(); }""", day.timestamp() * 1000)
    assert re.fullmatch(r"Published [0-9]{1,2} [A-Z][a-z]{2}( [0-9]{4})?, [0-9]{2}:[0-9]{2}", p.locator(".cbd-camp-pub").inner_text())


def test_published_time_reaches_a_card_that_is_not_built_yet(ui):
    p, _ = ui
    _ready(p)
    got = p.evaluate("""() => { cbKeep.save();
      const s = document.querySelector('.cb-slot'), ref = cbKeep.reference(s);
      cbKeep.rememberSent(ref, 'Sent X', 'abc');
      cbKeep.save();
      s.closest('form').remove();
      cbKeep.rememberPublished('Demo', '', 'Sent X', 1000);
      cbKeep.rememberPublished('Demo', '', 'Sent X', 500);
      return cbKeep.all()[ref.key].campaigns[0].fields.pub; }""")
    assert got == '{"at":1000,"d":"abc"}'


# ── поля ────────────────────────────────────────────────────────────────

def test_typed_but_not_picked_targeting_is_said_under_the_field(ui):
    p, _ = ui
    _ready(p)
    _open_card(p, level="adset")
    field, note = p.locator(".cbd-host .cb-targeting-search").first, p.locator(".cbd-host .cb-targeting-note").first
    field.click()
    field.press("Tab")
    p.wait_for_timeout(250)
    assert note.is_hidden(), "пустое поле молчит"
    field.click()
    field.press_sequentially("FX")
    assert note.is_hidden(), "ещё набирают"
    p.locator(".cbd-ed-crumb").click()
    note.wait_for(state="visible")
    assert note.inner_text() == "Not selected — pick from the list"
    assert p.locator(".cbd-publish-all").is_enabled(), "Publish не держим"
    p.evaluate("cbTree.close()")
    _open_card(p, level="adset")
    assert p.locator(".cbd-host .cb-targeting-note").first.is_visible(), "после перерисовки надпись на месте"
    field.click()
    field.fill("FX_W")
    p.locator(".cbd-host .cb-targeting-opt").first.click()
    p.locator(".cbd-ed-crumb").click()
    p.wait_for_timeout(250)
    assert note.is_hidden()


@pytest.mark.parametrize("hold", [0, 300])
def test_first_click_on_a_tab_after_picking_targeting_is_not_lost(ui, hold):
    p, _ = ui
    _ready(p)
    # Ошибка в поле объявления: на вкладке Ad «!», и правка его снимает - раньше кнопку вкладки в этот миг меняли.
    _open_card(p, level="adset")
    p.evaluate("cbMarkFields(document.querySelector('.cb-slot'), ['Ad 1: choose a creative file'])")
    assert p.locator(".cbd-seg [data-level='ad'].cbd-lv-bad").count() == 1
    field = p.locator(".cbd-host .cb-targeting-search").first
    field.click()
    field.press_sequentially("FX_B")
    p.locator(".cbd-host .cb-targeting-opt").first.click()
    _checked(p)
    p.evaluate("cbMarkFields(document.querySelector('.cb-slot'), ['Ad 1: choose a creative file'])")
    p.locator(".cbd-seg [data-level='ad']").click(delay=hold)
    assert _level(p) == "ad"


def test_file_list_opens_empty_and_works_from_the_keyboard(ui):
    p, _ = ui
    add(p, valid=False)
    _open_card(p, level="ad")
    field = p.locator(".cbd-host .cb-creative-search").first
    lst = p.locator(".cbd-host .cb-creative-sel-wrap .cb-sel-dropdown").first
    field.click()
    lst.wait_for(state="visible")
    assert lst.locator(".cb-sel-opt").count() == 6
    for _ in range(3):
        field.press("ArrowDown")
    field.press("ArrowUp")
    field.press("Enter")
    assert lst.is_hidden() and field.input_value() == "offline-1.png"
    assert p.locator(".cbd-host input[type=hidden][name$='_ad_0_creative_file']").input_value() == "offline-1.png"
    field.press("ArrowDown")
    assert lst.is_visible()
    field.press("Escape")
    assert lst.is_hidden() and p.evaluate("cbDrawer.isOpen ? cbDrawer.isOpen() : true")
    field.press("ArrowDown")
    field.press("Tab")
    assert lst.is_hidden(), "фокус ушёл - список закрыт"


def test_empty_budget_does_not_look_filled_in(ui):
    p, _ = ui
    add(p, valid=False)
    assert p.locator("[name$='_budget']").first.get_attribute("placeholder") == "e.g. 50"


def test_use_mark_shows_only_with_an_open_library(ui):
    p, _ = ui
    _ready(p)
    _open_card(p, level="ad")
    p.locator(".cbd-host .cb-creative-search").first.click()
    assert p.evaluate("cbTree.active().field") == "file" and p.locator(".cb-use-tag").count() == 0
    p.evaluate("""() => { const w = document.createElement('div'); w.className = 'cw-panel active'; w.id = 'lib';
      document.body.appendChild(w); document.dispatchEvent(new CustomEvent('acl:viewchange')); }""")
    assert p.locator(".cb-use-tag").count() == 1
    p.evaluate("document.getElementById('lib').remove(); document.dispatchEvent(new CustomEvent('acl:viewchange'))")
    assert p.locator(".cb-use-tag").count() == 0


@pytest.mark.parametrize("size", [(1280, 720), (390, 844)])
def test_library_button_is_not_clipped(browser, size):  # noqa: F811
    p, _, errors, ctx = _open(browser, size=size)
    try:
        _ready(p)
        _open_card(p, level="ad")
        assert p.evaluate("""() => { const m = document.querySelector('.cbd-host .cb-text-mode'), h = m.parentElement.getBoundingClientRect();
          return m.scrollWidth <= m.clientWidth && [...m.parentElement.children].every(x => x.getBoundingClientRect().right <= h.right + 1); }""")
        assert not _real(errors), errors
    finally:
        ctx.close()


# ── окна ────────────────────────────────────────────────────────────────

def test_focus_stays_in_the_confirmation(ui):
    p, _ = ui
    _ready(p)
    _publish(p)
    _settle(p)
    seen = []
    for key in ["Tab"] * 9 + ["Shift+Tab"] * 9:
        p.keyboard.press(key)
        seen.append(p.evaluate("!!document.activeElement.closest('.sfc-box')"))
    assert all(seen)
    p.keyboard.press("Escape")
    assert p.locator("#safe-confirm-modal").count() == 0


def test_check_answer_comes_before_the_notification_controls(ui):
    p, fake = ui
    _ready(p)
    p.route(re.compile(r"/publish-plan$"), lambda r: r.fulfill(json={"account": "Demo", "results": [], "error": "Profile is logged out"}))
    p.locator(".cbd-plan").click()
    out = p.locator(".cbd-plan-out")
    p.wait_for_function("document.querySelector('.cbd-plan-out').innerText.includes('logged out')")
    text = out.inner_text()
    assert out.locator(".acl-done-notify").count() == 1
    assert text.index("logged out") < text.index("Sound")


def test_copy_to_accounts_is_grouped_by_country(ui):
    p, _ = ui
    _ready(p)
    p.evaluate("""() => { document.querySelectorAll('form.open-account-form').forEach((f, i) => {
      if (!i) return; f.querySelector('[name="country"]').value = 'Chile'; }); }""")
    p.route(re.compile("/api/copy-to-accounts/targets"), lambda r: r.fulfill(json={"ok": True, "targets": [
        {"label": label, "ok": True, "blockers": [], "notes": [], "budget": {"mode": "carry", "target_currency": "USD"}}
        for label in r.request.post_data_json["targets"]]}))
    _open_card(p, level="campaign")
    p.locator("[data-copy-to]:visible").first.click()
    box = p.locator(".cbcp")
    box.wait_for()
    assert box.locator(".cbcp-country").all_inner_texts() == ["Chile (1)"]
    box.get_by_label("Select all accounts of Chile").check()
    assert box.locator(".cbcp-row input[type=checkbox]").first.is_checked()
    go = box.locator(".cbcp-go")
    assert go.inner_text() == "Copy to 1 account" and go.is_enabled()
    box.locator(".cbcp-row input[type=checkbox]").first.uncheck()
    assert not box.get_by_label("Select all accounts of Chile").is_checked() and go.is_disabled()
    p.keyboard.press("Escape")


def test_messages_name_real_buttons():
    root = Path(__file__).resolve().parents[1] / "src"
    page = (root / "web/templates/report.html").read_text(encoding="utf-8")
    page = re.sub(r"/\*.*?\*/|\{#.*?#\}|<!--.*?-->", "", page, flags=re.S)
    lines = [re.sub(r"(^|\s)//.*", "", x) for x in page.splitlines()]
    assert not [x for x in lines if "Check plan" in x]
    assert not [x for x in lines if re.search(r"(run|when) Preview", x)]


# ── второй разбор ───────────────────────────────────────────────────────

def test_confirmation_counts_only_campaigns_meta_really_checked(ui):
    p, fake = ui
    _ready(p, count=3)
    fake.check_fail = True
    _publish(p)
    _settle(p)
    line = p.locator(".sfc-lead .pc-checked")
    assert line.inner_text() == "Not checked with Meta."
    fake.check_fail = False
    first = p.locator(".cbd-camp-name").first.inner_text()
    p.route(re.compile(r"/publish-plan$"), lambda r: r.fallback())
    fake.check_extra = lambda n: {"plan": None, "error": "Meta did not answer", "error_kind": "not_checked"} if n == first else {}
    p.locator("[data-rv-recheck]").click()
    _settle(p)
    assert line.inner_text() == "2 of 3 campaigns checked with Meta just now."


FILES = [{"filename": n, "rel_path": d + "/" + n, "folder": d, "type": t, "size_bytes": 2_000_000, "story_label": ""}
         for d, n, t in [("MX", "2691_square.png", "Image"), ("MX", "2691_reel.mp4", "Video"), ("SA", "2700.png", "Image"),
                         ("SA", "2700_story.png", "Image"), ("SA", "2701_story.mp4", "Video"),
                         ("SA", "2800_a_very_long_name_of_a_testimonial_video_v3_final_cut.mp4", "Video")]]
HOST = ".cbd-host .cb-slot:not([hidden]) .cb-ad-row "
TYPE = HOST + "input[name$='_creative_type']"
MAIN = HOST + "input[type=hidden][name$='_creative_file']"
VERT = HOST + "input[type=hidden][name$='_creative_file_vertical']"


@pytest.fixture
def files_ui(ui):
    p, fake = ui
    listed = {"files": list(FILES)}
    p.route(re.compile("/api/creatives"), lambda r: r.fulfill(json=listed))
    p.reload()
    p.evaluate("cbDrawer.open()")
    add(p, valid=False)
    _open_card(p, level="ad")
    return p, listed


def _pick(p, sel, query, name):
    p.locator(HOST + sel).first.fill(query)
    p.locator(".cbd-host .cb-sel-dropdown:not([hidden]) .cb-sel-opt", has_text=name).first.click()


def _shown(p):
    return p.locator(".cbd-host .cb-sel-dropdown:not([hidden]) .cb-sel-opt").all_inner_texts()


def _name(p):
    return p.evaluate("document.querySelector('.cb-slot .cb-name-hidden').value")


def test_one_file_search_finds_images_and_videos_and_sets_the_type(files_ui):
    p, _ = files_ui
    assert p.locator(".cbd-host input[type=radio]").count() == 0
    assert p.locator(TYPE).first.input_value() == "Image" and "_Image_" in _name(p)
    p.locator(HOST + ".cb-creative-search").first.fill("2691")
    rows = _shown(p)
    assert len(rows) == 2 and rows[0].endswith("Image") and rows[1].endswith("Video")
    assert "(MX)" in rows[1] and "2 MB" in rows[1]
    _pick(p, ".cb-creative-search", "2691", "2691_reel.mp4")
    assert p.locator(TYPE).first.input_value() == "Video" and "_Video_" in _name(p)
    assert p.locator(MAIN).first.input_value() == "2691_reel.mp4"
    _pick(p, ".cb-creative-search", "2700", "2700.png")
    assert p.locator(TYPE).first.input_value() == "Image" and "_Image_" in _name(p)
    p.locator(HOST + ".cb-creative-search").first.fill("2800")
    assert p.locator(".cbd-host .cb-sel-dropdown:not([hidden]) .cb-sel-opt").first.evaluate(
        "e => e.scrollWidth <= e.clientWidth && e.querySelector('.cb-file-type').getBoundingClientRect().right <= e.getBoundingClientRect().right")
    p.locator(HOST + ".cb-creative-search").first.fill("nothing-like-this")
    assert _shown(p) == ["No files found"]


def test_stories_file_follows_the_main_type_and_is_never_dropped_silently(files_ui):
    p, _ = files_ui
    _pick(p, ".cb-creative-search", "2700", "2700.png")
    p.locator(HOST + ".cb-vertical-search").first.fill("270")
    assert [r.split(" ")[0] for r in _shown(p)] == ["2700.png", "2700_story.png"]
    _pick(p, ".cb-vertical-search", "270", "2700_story.png")
    note = p.locator(HOST + "[data-vertical-note]").first
    assert "Pick the Stories" not in note.inner_text()
    _pick(p, ".cb-creative-search", "2691", "2691_reel.mp4")
    assert p.locator(VERT).first.input_value() == "2700_story.png", "файл не исчез молча"
    assert note.is_visible() and "Pick the Stories / Reels file again: a video." in note.inner_text()
    p.locator(HOST + ".cb-vertical-search").first.fill("270")
    assert [r.split(" ")[0] for r in _shown(p)] == ["2701_story.mp4"]
    _pick(p, ".cb-vertical-search", "2701", "2701_story.mp4")
    p.wait_for_function("!document.querySelector('.cbd-host [data-vertical-note]').textContent.includes('again')")


def test_mixed_pair_refusal_opens_the_stories_field_of_that_ad(files_ui):
    p, _ = files_ui
    _pick(p, ".cb-creative-search", "2700", "2700.png")
    p.evaluate("cbAddAd(document.querySelector('.cb-slot .cb-add-btn-sm'))")
    why = "Ad 2: the main file is image and the Stories / Reels file is video; use two images or two videos"
    key = p.evaluate("cbFormKey(document.querySelector('.cb-slot').closest('form'))")
    p.evaluate("""([key, why]) => { const b = document.createElement('button');
      b.dataset.act = 'open-failed'; b.dataset.key = key; b.dataset.name = ''; b.dataset.why = why;
      document.querySelector('#cbd-foot').appendChild(b); b.click(); }""", [key, why])
    assert _level(p) == "ad"
    assert p.evaluate("""() => { const e = document.activeElement;
      return [e.classList.contains('cb-vertical-search'),
              [...e.closest('.cb-slot').querySelectorAll('.cb-ad-row')].indexOf(e.closest('.cb-ad-row'))]; }""") == [True, 1]


def test_the_type_survives_reload_duplicate_and_a_missing_file(files_ui):
    p, listed = files_ui
    _pick(p, ".cb-creative-search", "2691", "2691_reel.mp4")
    types = "[...document.querySelectorAll('form.open-account-form .cb-slot')].map(s => cbKeep.readSlot(s).fields.ad_0_creative_type)"
    names = "[...document.querySelectorAll('.cbd-camp-name')].map(x => x.textContent)"
    p.locator(".cbd-camp-dup").first.click()
    p.wait_for_function("document.querySelectorAll('.cbd-camp').length === 2")
    assert p.evaluate(types) == ["Video", "Video"]
    p.locator(HOST + ".cb-dup-ad-btn").first.click()
    assert p.locator(TYPE).evaluate_all("els => els.map(e => e.value)") == ["Video", "Video"]
    listed["files"] = [f for f in FILES if f["filename"] != "2691_reel.mp4"]
    p.wait_for_timeout(600)
    p.reload()
    p.evaluate("cbDrawer.open()")
    p.wait_for_function("document.querySelectorAll('.cbd-camp').length === 2")
    assert p.evaluate(types) == ["Video", "Video"], "файл пропал из папки - тип сохранён"
    assert all("_Video_" in n for n in p.evaluate(names))
    _open_card(p, level="ad")
    p.wait_for_selector(HOST + ".cb-file-missing-note")
    assert p.locator(TYPE).first.input_value() == "Video" and p.locator(MAIN).first.input_value() == "2691_reel.mp4"


def test_copy_to_another_account_and_use_creative_keep_the_right_type(files_ui):
    p, _ = files_ui
    _pick(p, ".cb-creative-search", "2691", "2691_reel.mp4")
    got = p.evaluate("""() => { const s = document.querySelectorAll('form.open-account-form')[1]; cbAddSlot(s);
      const to = s.querySelector('.cb-slot'); cbKeep.writeSlot(to, cbKeep.readSlot(document.querySelector('.cb-slot')));
      return [to.querySelector('input[name$="_creative_type"]').value,
              [...to.querySelectorAll('.cb-creative-sel-wrap')].map(w => w.dataset.ctype)]; }""")
    assert got == ["Video", ["Video", "Video"]]
    # «Use» Workbench кладёт номер и нажимает найденную строку тем же обработчиком.
    p.evaluate("""() => { const i = document.querySelector('.cbd-host .cb-creative-search'); i.value = '2700.png'; cbCreativeTyped(i);
      i.closest('.cb-sel-wrap').querySelector('.cb-sel-opt[data-val]').dispatchEvent(new MouseEvent('mousedown', {bubbles: true, cancelable: true})); }""")
    assert p.locator(TYPE).first.input_value() == "Image"
    assert p.evaluate("cbCreativeNames().length") == 6


def test_the_builder_has_two_width_buttons_and_no_names_only(ui):
    p, _ = ui
    p.evaluate("localStorage.setItem('acl.builder.names-only', '1')")
    _ready(p)
    p.wait_for_timeout(500)
    p.reload()
    p.evaluate("cbDrawer.open()")
    p.wait_for_selector(".cbd-camp")
    _open_card(p, level="campaign")
    assert p.locator(".cbd-host [name$='_budget']").is_visible(), "старая настройка не прячет редактор"
    assert p.get_by_text("Names only").count() == 0
    assert p.locator(".cbd-preset").evaluate_all("els => els.map(e => e.title)") == ["Normal width", "Wide"]


def test_widest_builder_covers_the_menu_and_a_closed_one_casts_no_shadow(ui):
    p, _ = ui
    shadow = "getComputedStyle(document.querySelector('.cbd-panel')).boxShadow"
    p.locator("#cbd-preset-wide").click()
    p.wait_for_timeout(300)
    assert p.evaluate(shadow) != "none"
    hit = p.evaluate("""() => [2, 20, 45].map(x => !!document.elementFromPoint(x, 400).closest('.cbd-root'))""")
    assert hit == [True, True, True], "под ящиком не видно и не нажать обрезков меню"
    p.locator("#cbd-preset-normal").click()
    p.wait_for_timeout(300)
    assert p.evaluate("!document.elementFromPoint(20, 400).closest('.cbd-root')")
    p.locator("#cbd-close").click()
    assert p.evaluate(shadow) == "none"


def test_performance_button_in_the_builder_is_desktop_only():
    from test_builder_per_account import _render
    assert 'data-dashboard-performance' in _render({"Demo": []}).split('class="cbd-title"')[1][:600]
    src = (Path(__file__).resolve().parents[1] / "src/web/templates/report.html").read_text(encoding="utf-8")
    head = src.split('class="cbd-title"')[1][:600]
    assert "{% if not (web_storage_ns is defined and web_storage_ns()) %}" in head

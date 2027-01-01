"""ACL-3654: перерисовка билдера не сбивает клавиатурный фокус с кнопки рейла и не забирает его из поля."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_acl3085_rail_duplicate_browser import _seed, browser, page  # noqa: E402,F401

FOCUSED = """(sel) => document.activeElement === document.querySelector(sel)"""


@pytest.mark.parametrize("selector", [
    "#cbd-body .cbd-camp:nth-child(2) .cbd-camp-row",
    "#cbd-body .cbd-camp:nth-child(2) .cbd-tick-box",
    "#cbd-body .cbd-camp:nth-child(2) .cbd-camp-drop",
    "#cbd-body .cbd-acc-toggle",
    "#cbd-body .cbd-acc-add",
    "#cbd-body .cbd-country-add",
    "#cbd-body .cbd-tick-all",
])
def test_focused_rail_button_keeps_focus_after_redraw(page, selector):
    _seed(page, count=2)
    page.focus(selector)
    assert page.evaluate(FOCUSED, selector)
    page.evaluate("cbTree.paint()")
    assert page.evaluate(FOCUSED, selector)


def test_redraw_leaves_focus_and_text_in_a_field(page):
    _seed(page)
    page.evaluate("""() => {
      const el = document.createElement('input');
      el.id = 'probe';
      document.body.prepend(el);
    }""")
    page.locator("#cbd-body .cbd-camp-row").first.focus()
    page.focus("#probe")
    page.keyboard.type("typed")
    page.evaluate("cbTree.paint()")
    assert page.evaluate("[document.activeElement.id, document.activeElement.value]") == ["probe", "typed"]


def test_redraws_do_not_move_a_scrolled_rail(page):
    _seed(page, count=12)
    page.set_viewport_size({"width": 1280, "height": 600})
    top = """(value) => { const b = document.getElementById('cbd-body');
      if (value !== null) b.scrollTop = value;
      return b.scrollTop; }"""
    assert page.evaluate(top, 150) == 150
    # Кнопка, которая уже на виду: сам фокус список не двигает.
    selector = page.evaluate("""() => {
      const box = document.getElementById('cbd-body').getBoundingClientRect();
      const row = [...document.querySelectorAll('#cbd-body .cbd-camp')].find(c => c.getBoundingClientRect().top > box.top + 40);
      return '#cbd-body .cbd-camp[data-camp="' + row.dataset.camp + '"] .cbd-camp-row';
    }""")
    page.locator(selector).evaluate("el => el.focus({preventScroll: true})")
    for _ in range(6):
        page.evaluate("cbTree.paint()")
        page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
    assert [page.evaluate(top, None), page.evaluate(FOCUSED, selector)] == [150, True]


def test_a_label_above_the_visible_rows_does_not_move_them_after_a_redraw(page):
    _seed(page, count=12)
    page.set_viewport_size({"width": 1280, "height": 600})
    page.locator("#cbd-body .cbd-camp-row").nth(5).focus()
    page.evaluate("document.getElementById('cbd-body').scrollTop = 300")
    # Две перерисовки подряд, всё в одном вызове (между вызовами кадры идут сами): первая не снимает запрет
    # раньше времени, вторая его не оставляет.
    # Отложенные перерисовки после заполнения (наблюдатель формы) должны пройти: они тоже держат прокрутку.
    page.wait_for_timeout(1000)
    seen = page.evaluate("""async () => {
      const frame = () => new Promise(done => requestAnimationFrame(done));
      const value = () => document.getElementById('cbd-body').style.overflowAnchor;
      cbTree.paint();
      await frame();
      cbTree.paint();
      await frame();
      const held = value();
      await frame(); await frame();
      return [held, value()];
    }""")
    assert seen == ["none", ""]
    page.wait_for_timeout(500)
    moved = page.evaluate("""async () => {
      const frame = () => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
      const box = document.getElementById('cbd-body').getBoundingClientRect();
      const rows = [...document.querySelectorAll('#cbd-body .cbd-camp')];
      const above = rows.filter(r => r.getBoundingClientRect().bottom < box.top).pop();
      const seen = rows.find(r => r.getBoundingClientRect().top > box.top + 40);
      const before = seen.getBoundingClientRect().top, height = above.getBoundingClientRect().height;
      const label = above.querySelector('.cbd-camp-pub');
      label.textContent = 'Published 14:05';
      label.hidden = false;
      await frame();
      return {grew: above.getBoundingClientRect().height - height, moved: seen.getBoundingClientRect().top - before};
    }""")
    assert moved["grew"] > 10 and abs(moved["moved"]) < 1, moved


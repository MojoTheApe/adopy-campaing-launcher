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

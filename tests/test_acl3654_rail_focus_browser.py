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

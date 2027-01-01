"""ACL-3724: a redraw of the Builder rail between press and release does not lose the click or the keyboard focus.

The order is forced by the test: press, redraw, release. No fixed waits. Offline browser, invented data."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_acl3085_rail_duplicate_browser import _seed, browser, page  # noqa: E402,F401

ROW = "#cbd-body .cbd-camp:nth-child(2)"
# Метка на узле рейла: перерисовка была, когда он снят со страницы.
MARK = "() => { window.mark = document.querySelector('#cbd-body .cbd-camp'); }"
PAINTED = "!window.mark.isConnected"
CAMPAIGNS = "document.querySelectorAll('form.open-account-form .cb-slot').length"
OPEN = "document.querySelectorAll('#cbd-body .cbd-camp[data-open=\"1\"]').length"


def _ready(page, count=3):
    _seed(page, count=count)
    page.evaluate("""() => { window.clicks = 0;
      // на window: «Copy to…» останавливает свой клик уже на document
      window.addEventListener('click', e => { if (e.target.closest('#cbd-body button, #cbd-body .cbd-tick-box')) clicks++; }, true); }""")


def _redraw_while_pressed(page):
    page.evaluate(MARK)
    page.evaluate("cbTree.paint()")
    assert not page.evaluate(PAINTED), "the redraw must wait for the release"


def _press(page, selector):
    """Mouse down on the button; the page is redrawn before the release."""
    page.hover(selector)
    page.mouse.down()
    _redraw_while_pressed(page)


def _release(page):
    page.mouse.up()
    page.wait_for_function(PAINTED, timeout=1000)


@pytest.mark.parametrize("button, done", [
    (".cbd-camp-row", OPEN + " === 1"),
    (".cbd-camp-dup", CAMPAIGNS + " === 4"),
    (".cbd-tick-box", "document.querySelector('" + ROW + " .cbd-tick-box').checked"),
])
def test_a_mouse_click_across_a_redraw_works_once(page, button, done):
    _ready(page)
    _press(page, f"{ROW} {button}")
    _release(page)
    assert page.evaluate(done)
    assert page.evaluate("clicks") == 1


@pytest.mark.parametrize("button, done", [
    (".cbd-camp-row", OPEN + " === 1"),
    (".cbd-camp-dup", CAMPAIGNS + " === 4"),
    (".cbd-tick-box", "document.querySelector('" + ROW + " .cbd-tick-box').checked"),
    (".cbm-moveto", "cbMove.menuOpen()"),       # мышью эта кнопка не нажимается: она только для клавиатуры
])
def test_a_space_press_across_a_redraw_works_once(page, button, done):
    _ready(page)
    page.focus(f"{ROW} {button}")
    page.keyboard.down(" ")
    _redraw_while_pressed(page)
    page.keyboard.up(" ")
    page.wait_for_function(PAINTED, timeout=1000)
    assert page.evaluate(done)
    assert page.evaluate("clicks") == 1


def test_nothing_runs_when_released_outside_the_button(page):
    _ready(page)
    _press(page, f"{ROW} .cbd-camp-dup")
    page.mouse.move(2, 2)
    _release(page)
    assert page.evaluate("[clicks, " + CAMPAIGNS + "]") == [0, 3]


@pytest.mark.parametrize("button", [".cbd-camp-row", ".cbd-camp-dup", ".cbd-camp-drop"])
def test_nothing_runs_for_a_campaign_that_is_gone_by_the_release(page, button):
    _ready(page)
    page.click("#cbd-body .cbd-camp:nth-child(1) .cbd-camp-row")        # другая кампания раскрыта и такой остаётся
    opened = page.evaluate("document.querySelector('#cbd-body .cbd-camp[data-open=\"1\"]').dataset.camp")
    gone = page.evaluate("document.querySelector('" + ROW + "').dataset.camp")
    page.hover(f"{ROW} {button}")
    page.mouse.down()
    page.evaluate(MARK)
    page.evaluate("""id => { cbRemoveSlot([...document.querySelectorAll('.cb-slot')].find(s => s.dataset.cbdId === id));
                             cbTree.paint(); }""", gone)
    _release(page)
    assert page.evaluate(CAMPAIGNS) == 2
    assert page.evaluate("[...document.querySelectorAll('#cbd-body .cbd-camp')].map(c => c.dataset.camp)").count(gone) == 0
    assert page.evaluate("document.querySelector('#cbd-body .cbd-camp[data-open=\"1\"]').dataset.camp") == opened
    assert page.locator("dialog[open]").count() == 0


@pytest.mark.parametrize("end", [
    "window.dispatchEvent(new PointerEvent('pointercancel'))",
    "window.dispatchEvent(new Event('blur'))",
    "document.dispatchEvent(new Event('visibilitychange'))",
    "",                                                               # ничего не пришло - предел по времени
], ids=["pointercancel", "window blur", "hidden tab", "time limit"])
def test_the_hold_always_ends(page, end):
    _ready(page)
    _press(page, f"{ROW} .cbd-camp-row")
    if end:
        page.evaluate(end)
        page.wait_for_function(PAINTED, timeout=1000)
    else:
        page.wait_for_function(PAINTED, timeout=8000)


def test_a_drag_handle_does_not_hold_the_redraw(page):
    _ready(page)
    page.hover(f"{ROW} .cbm-grip")
    page.mouse.down()
    page.evaluate(MARK)
    page.evaluate("cbTree.paint()")
    assert page.evaluate(PAINTED)
    page.mouse.up()


def test_move_to_keeps_the_keyboard_focus_through_a_redraw(page):
    _ready(page)
    selector = f"{ROW} .cbm-moveto"
    got = page.evaluate("""sel => { const q = () => document.querySelector(sel); q().focus();
      const before = document.activeElement === q(); cbTree.paint();
      return [before, document.activeElement === q()]; }""", selector)
    assert got == [True, True]

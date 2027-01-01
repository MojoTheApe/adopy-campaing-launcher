"""ACL-3634: the note editor when answers are late, refused or the note was changed by another person."""
from __future__ import annotations

import pytest
from playwright.sync_api import expect

from tests.test_acl3630_account_actions_browser import acts, browser, feed, note_box  # noqa: F401

NAME, URL = "Demo_AM01", "/api/account-notes"
CHANGED = "This note was changed. Enter saves yours, Esc keeps this: theirs"


class Notes:
    """The saved notes with the rule of the server: an outdated `was` is refused. `held`: answers wait for `answer()`."""

    def __init__(self, page):
        self.page, self.saved, self.posts, self.codes = page, page.served.notes, [], []
        self.fail, self.held, self.waiting = None, False, []
        base = page.served.route

        def route(r):
            if not (r.request.url.endswith(URL) and r.request.method == "POST"):
                return base(r)
            self.posts.append(r.request.post_data_json)
            return self.waiting.append(r) if self.held else self.reply(r)
        page.unroute("**/*")
        page.route("**/*", route)

    def reply(self, r):
        body = r.request.post_data_json
        name, now = body["account"], self.saved.get(body["account"], "")
        code = self.fail or (409 if body.get("was", now) != now else 200)
        self.codes.append(code)
        if code != 200:
            return r.fulfill(status=code, json={"ok": False, "error": "Demo reason", **({"text": now} if code == 409 else {})})
        self.saved[name] = body["text"]
        r.fulfill(json={"ok": True, "kind": "account", "account": name, "key": name, "text": body["text"]})

    def answer(self):
        self.held, waiting, self.waiting = False, self.waiting, []
        for r in waiting:
            self.reply(r)


@pytest.fixture
def editor(feed):  # noqa: F811
    def make(text="mine", held=False):
        page = feed()
        page.server = Notes(page)
        page.server.held = held
        field(page).click()
        note_box(page).fill(text)
        return page
    return make


def field(page, name=NAME, country="Peru"):
    return acts(page, name, country).locator(".ct-notef")


def error(page):
    return acts(page, NAME, "Peru").locator(".ct-nerr")


def state(page):
    return page.locator(".amap-note-state")


def sent(page):
    return [(p["text"], p.get("was")) for p in page.server.posts]


@pytest.mark.parametrize("first", ("enter", "click"))
def test_a_note_on_its_way_is_not_sent_again(editor, first):
    page = editor(held=True)
    note_box(page).press("Enter") if first == "enter" else page.mouse.click(5, 5)
    page.mouse.click(6, 6)
    page.server.answer()
    expect(note_box(page)).to_be_hidden()
    expect(field(page)).to_have_text("mine")
    expect(error(page)).to_be_hidden()
    assert sent(page) == [("mine", "")] and page.server.saved == {NAME: "mine"} and not page.errors, page.errors


@pytest.mark.parametrize("leave", (True, False))
def test_what_is_typed_while_the_note_is_on_its_way_is_not_lost(editor, leave):
    page = editor(held=True)
    note_box(page).press("Enter")
    note_box(page).press_sequentially(" more")
    if leave:
        page.mouse.click(5, 5)
    page.server.answer()
    if not leave:                                       # the person is still typing: nothing closes under them
        expect(state(page)).to_have_text("Saved")
        expect(note_box(page)).to_have_value("mine more")
        note_box(page).press("Enter")
    expect(note_box(page)).to_be_hidden()
    expect(field(page)).to_have_text("mine more")
    expect(error(page)).to_be_hidden()
    assert sent(page) == [("mine", ""), ("mine more", "mine")] and page.server.codes == [200, 200]
    assert not page.errors, page.errors


def test_a_note_saved_although_the_answer_was_lost_is_no_conflict(editor):
    page = editor()
    page.server.fail = 500
    note_box(page).press("Enter")
    expect(error(page)).to_be_visible()
    page.server.fail, page.server.saved[NAME] = None, "mine"
    page.mouse.click(5, 5)
    expect(note_box(page)).to_be_hidden()
    expect(error(page)).to_be_hidden()
    assert page.server.codes == [500, 409] and page.server.saved == {NAME: "mine"} and not page.errors, page.errors


def test_delete_pressed_twice_deletes_once(editor):
    page = editor()
    note_box(page).press("Enter")
    expect(note_box(page)).to_be_hidden()
    field(page).click()
    page.server.held = True
    page.locator(".amap-note-del").dblclick()
    page.server.answer()
    expect(note_box(page)).to_be_hidden()
    assert sent(page)[1:] == [("", "mine")] and page.server.saved[NAME] == "" and not page.errors, page.errors


def delete_button(page):
    return page.locator(".amap-note-del")


@pytest.mark.parametrize("leave", (True, False))
@pytest.mark.parametrize("gone", (False, True))         # somebody else deleted it first: a refusal that changes nothing
def test_what_is_typed_after_delete_is_a_new_note(editor, leave, gone):
    page = editor()
    note_box(page).press("Enter")
    expect(note_box(page)).to_be_hidden()
    field(page).click()
    page.server.held = True
    if gone:
        page.server.saved[NAME] = ""
    delete_button(page).click()
    note_box(page).fill("brand new")
    if leave:
        page.mouse.click(5, 5)
    page.server.answer()
    if not leave:
        expect(state(page)).to_have_text("Saved")
        expect(note_box(page)).to_have_value("brand new")
        note_box(page).press("Enter")
    expect(note_box(page)).to_be_hidden()
    expect(field(page)).to_have_text("brand new")
    assert sent(page)[1:] == [("", "mine"), ("brand new", "")] and page.server.saved[NAME] == "brand new"
    assert not page.errors, page.errors


def test_delete_is_off_while_the_note_is_on_its_way(editor):
    page = editor(held=True)
    note_box(page).press("Enter")
    expect(delete_button(page)).to_be_disabled()
    page.server.answer()
    expect(note_box(page)).to_be_hidden()
    field(page).click()
    expect(delete_button(page)).to_be_enabled()
    delete_button(page).click()
    expect(field(page)).to_have_text("")
    assert sent(page) == [("mine", ""), ("", "mine")] and not page.errors, page.errors


def test_a_save_without_an_answer_is_given_up_and_keeps_the_text(editor):
    page = editor(held=True)
    page.clock.install()
    note_box(page).press("Enter")
    expect(state(page)).to_have_text("Saving")
    page.clock.fast_forward(31_000)
    expect(state(page)).to_have_text("Save failed")
    expect(error(page)).to_have_text("Note not saved: Could not reach the dashboard.")
    expect(note_box(page)).to_have_value("mine")
    page.server.held, page.server.waiting = False, []
    note_box(page).press("Enter")
    expect(error(page)).to_be_hidden()
    assert page.server.saved == {NAME: "mine"} and not page.errors, page.errors


@pytest.fixture
def reopened(editor):
    """A save failed, the person went to another note, the repeated save was refused: theirs is saved meanwhile."""
    page = editor("")
    other = field(page, "Demo_AM02", "Colombia")        # opens its country: a click, so before the save
    field(page).click()
    note_box(page).fill("mine")
    page.server.fail = 500
    note_box(page).press("Enter")
    expect(error(page)).to_have_text("Note not saved: Demo reason")
    page.server.fail, page.server.held, page.server.saved[NAME] = None, True, "theirs"
    other.focus()
    page.keyboard.press("Enter")
    expect(page.get_by_role("textbox", name="Note for Demo_AM02")).to_be_visible()
    page.server.answer()
    expect(error(page)).to_have_text("Note not saved: This note was changed meanwhile.")
    expect(field(page)).to_have_text("mine")
    page.keyboard.press("Escape")
    expect(note_box(page)).to_be_hidden()
    field(page).click()
    return page


def test_a_note_refused_after_its_window_closed_opens_with_both_texts(reopened):
    page = reopened
    expect(state(page)).to_have_text(CHANGED)
    expect(note_box(page)).to_have_value("mine")
    page.mouse.click(5, 5)                              # a click beside the window decides nothing
    expect(note_box(page)).to_be_visible()
    assert page.server.saved[NAME] == "theirs" and page.server.codes == [500, 409]
    note_box(page).press("Enter")
    expect(note_box(page)).to_be_hidden()
    expect(field(page)).to_have_text("mine")
    expect(error(page)).to_be_hidden()
    assert sent(page)[-1] == ("mine", "theirs") and page.server.saved[NAME] == "mine" and not page.errors, page.errors


def test_esc_in_a_reopened_conflict_keeps_theirs_and_clears_the_row(reopened):
    page = reopened
    note_box(page).press("Escape")
    expect(note_box(page)).to_be_hidden()
    expect(field(page)).to_have_text("theirs")
    expect(field(page)).to_be_focused()
    expect(error(page)).to_be_hidden()
    field(page).click()
    expect(note_box(page)).to_have_value("theirs")
    expect(state(page)).to_have_text("")
    assert page.server.saved[NAME] == "theirs" and page.server.codes == [500, 409] and not page.errors, page.errors


def test_a_failed_save_in_a_conflict_still_says_what_the_keys_do(reopened):
    page = reopened
    page.server.fail = 500
    note_box(page).press("Enter")
    expect(state(page)).to_have_text("Save failed. Enter saves yours, Esc keeps this: theirs")
    note_box(page).press("Escape")
    expect(field(page)).to_have_text("theirs")
    expect(error(page)).to_be_hidden()
    assert page.server.saved[NAME] == "theirs" and not page.errors, page.errors

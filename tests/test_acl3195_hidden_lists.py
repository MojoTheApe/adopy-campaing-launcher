"""ACL-3195: ACL-3178 follow-ups under ACL-3601 - read errors, unhide warning, late answers."""
from __future__ import annotations

import asyncio
import builtins
import json

import pytest

from src.web import app as web
from src.web import builder_hidden as bh
from tests.test_acl3178_bulk_delete_browser import (  # noqa: F401  (fixtures)
    A1, A2, _answer, _cards, _local_dir, _no_network, _remove_account, _rows, _seed, _undo, _until, browser,
    make,
)


def _unreadable(monkeypatch, module, path, *, after=0, once=False):
    """Reads of `path` by `module` fail with OSError once `after` reads went through;
    with `once` only the next one fails, so a tolerant first read would be caught."""
    reads = []

    def flaky(file, mode="r", *a, **k):
        if str(file) == str(path) and "w" not in mode:
            reads.append(file)
            if len(reads) > after and (not once or len(reads) == after + 1):
                raise PermissionError(13, "in use", str(file))
        return builtins.open(file, mode, *a, **k)

    monkeypatch.setattr(module, "open", flaky, raising=False)


class _Req:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


# after=1: the second read, the check for a broken file just before the write.
@pytest.mark.parametrize("action, after, once", [("hide", 0, False), ("unhide", 0, False), ("hide", 1, False),
                                                 ("hide", 0, True), ("unhide", 0, True)])
def test_builder_store_read_error_keeps_the_file(monkeypatch, action, after, once):
    bh.hide("Someone", "Mexico", [A2])
    bh.hide(None, "Mexico", [A1])
    path = web.Path(bh.get_builder_hidden_path())
    before = path.read_bytes()
    _unreadable(monkeypatch, bh, path, after=after, once=once)

    response = asyncio.run(web.api_builder_hidden_edit(_Req(
        {"action": action, "country": "Mexico", "accounts": [A1 if action == "unhide" else A2]})))

    assert response.status_code == 500
    assert json.loads(response.body)["error"] == "Could not save the country of these accounts. Try again."
    assert path.read_bytes() == before
    assert list(path.parent.glob("*.bad-*")) == []


def test_a_read_error_hides_nothing(monkeypatch):
    bh.hide(None, "Mexico", [A2])
    _unreadable(monkeypatch, bh, web.Path(bh.get_builder_hidden_path()))

    assert bh.load(None) == set()


def test_a_failed_unhide_after_a_link_is_shown(make):
    p = make().open()
    warning = "Linked, but the Builder could not bring it back: lock busy. Put it into the country again."
    p.route("**/account-links", lambda r: r.fulfill(json={"ok": True, "changed": True, "warning": warning}))
    p.evaluate("""() => { window.__done = false;
      amapSend({action: 'link', kind: 'country', value: 'Mexico', account: 'A'}, null, null,
               () => { window.__done = true; }); }""")

    body = p.locator("dialog.acl-dlg[open] .acl-dlg-body")
    body.wait_for()
    assert warning in body.inner_text()
    assert p.evaluate("window.__done") is False, "the page moved on before the warning was read"
    _answer(p, True)
    _until(lambda: p.evaluate("window.__done"), p, what="refresh after the warning")


def test_a_hide_answered_after_the_client_limit_is_applied(make):
    site = make(hide_mode=("delay", 0))
    p = site.open()
    _seed(p, "mexico", {A1: ["Alpha"], A2: ["Gamma"]})
    p.clock.install()
    _remove_account(p, A2)
    _until(lambda: site.held, p, what="hide request held")
    p.clock.run_for(15500)
    msg = p.locator("#cbd-foot .cbd-remove-msg")
    _until(lambda: "No answer" in msg.inner_text(), p, what="timeout message")
    assert A2 in _rows(p)

    site.release_held()

    _until(lambda: A2 not in _rows(p), p, what="the screen follows the server")
    assert bh.labels_in(None, "Mexico") == [A2]
    assert not msg.is_visible()


def test_undo_wins_over_a_hide_that_lands_after_the_unhide(make):
    site = make(hide_mode=("delay", 0))
    p = site.open()
    _seed(p, "mexico", {A1: ["Alpha"], A2: ["Gamma"]})
    p.clock.install()
    _remove_account(p, A2)
    _until(lambda: site.held, p, what="hide request held")
    _undo(p)
    p.clock.run_for(15500)          # Undo stops waiting and sends the unhide first
    _until(lambda: "Restored" in p.locator(".cbd-remove-toast").inner_text()
           and "Bringing" not in p.locator(".cbd-remove-toast").inner_text(), p, what="undo finished")

    site.release_held()             # only now does the hide reach the store

    _until(lambda: bh.labels_in(None, "Mexico") == [], p, what="the server follows Undo")
    assert A2 in _rows(p) and len(_cards(p, A2)) == 1


def _pending_hide(make):
    """Account A2 is removed whole and the hide request has not reached the server yet."""
    site = make(hide_mode=("delay", 0))
    p = site.open()
    _seed(p, "mexico", {A1: ["Alpha"], A2: ["Gamma"]})
    p.clock.install()
    _remove_account(p, A2)
    _until(lambda: site.held, p, what="hide request held")
    return site, p


def _past_the_limit(p):
    p.clock.run_for(15500)
    msg = p.locator("#cbd-foot .cbd-remove-msg")
    _until(lambda: "No answer" in msg.inner_text(), p, what="timeout message")


def _start_building(p, account):
    p.evaluate("""(a) => { const f = Array.from(document.querySelectorAll('form.open-account-form'))
        .find(x => x.querySelector('[name="account_label"]').value === a);
      const key = cbFormKey(f), real = window.cbAccountBusy; window.cbAccountBusy = k => k === key || real(k); }""",
               account)


# quick: the answer comes before the 400 ms autosave; otherwise after it, and later redraws follow.
@pytest.mark.parametrize("quick", [False, True])
@pytest.mark.parametrize("late", [False, True])
def test_a_removal_that_lands_over_a_new_draft_keeps_it_and_says_so(make, late, quick):
    # ACL-3670: a campaign added while the removal is pending goes away with the row, never from storage.
    site, p = _pending_hide(make)
    if late:
        _past_the_limit(p)
    p.evaluate("""(a) => { const f = Array.from(document.querySelectorAll('form.open-account-form'))
          .find(x => x.querySelector('[name="account_label"]').value === a);
        cbAddSlot(f); const s = f.querySelector('.cb-slot:last-child');
        s.querySelector('[name$="_asset"]').value = 'NewDraft'; cbUpdateName(s);
        f.dispatchEvent(new Event('input', {bubbles: true})); }""", A2)
    if not quick:
        p.clock.run_for(5000)

    site.release_held()

    _until(lambda: A2 not in _rows(p), p, what="the row goes")
    p.clock.run_for(8000)          # autosave and repaints
    p.wait_for_timeout(300)
    msg = p.locator("#cbd-foot .cbd-remove-msg")
    assert "The new draft is kept" in msg.inner_text() and A2 in msg.inner_text()
    bh.unhide(None, "Mexico", [A2])
    site.hide_mode = "ok"
    p = site.reload()
    p.evaluate("aclBuilderLazy.ensure('mexico')")
    p.clock.run_for(3000)
    _until(lambda: A2 in _rows(p), p, what="the account is back")
    typed = """(a) => { const f = Array.from(document.querySelectorAll('form.open-account-form'))
        .find(x => x.querySelector('[name="account_label"]').value === a);
      return Array.from(f.querySelectorAll('.cb-slot [name$="_asset"]')).map(i => i.value); }"""
    _until(lambda: "NewDraft" in p.evaluate(typed, A2), p, what="the draft is back")


def test_an_undo_before_the_answer_says_it_is_not_final(make):
    # ACL-3670: a reload now would leave the account removed, so «Restored» alone is not true.
    site, p = _pending_hide(make)
    _undo(p)
    toast = p.locator(".cbd-remove-toast")
    _until(lambda: "Keep this page open" in toast.inner_text(), p, what="said while waiting for the hide")
    p.clock.run_for(15500)
    msg = p.locator("#cbd-foot .cbd-remove-msg")
    _until(lambda: "Not final yet" in msg.inner_text() and "Not final yet" in toast.inner_text(), p,
           what="said after the limit")

    site.release_held()             # the hide lands and is undone again: now it is final

    _until(lambda: not msg.is_visible() and bh.labels_in(None, "Mexico") == [], p, what="the warning goes")


def _refuse_unhide(p):
    def refuse(route):
        if route.request.method == "POST" and json.loads(route.request.post_data)["action"] == "unhide":
            route.fulfill(status=500, json={"ok": False, "error": "lock busy"})
        else:
            route.fallback()

    p.route("**/api/builder-hidden", refuse)


def test_a_hide_refused_after_the_client_limit_is_reported(make):
    site, p = _pending_hide(make)
    _past_the_limit(p)

    route, _body = site.held.pop()
    route.fulfill(status=500, json={"ok": False, "error": "disk is full"})

    msg = p.locator("#cbd-foot .cbd-remove-msg")
    _until(lambda: "Could not remove the account from the country: disk is full" in msg.inner_text(), p,
           what="late refusal")
    assert A2 in _rows(p)
    assert bh.labels_in(None, "Mexico") == []


def test_a_failed_second_unhide_after_undo_is_reported(make):
    site, p = _pending_hide(make)
    _undo(p)
    p.clock.run_for(15500)          # Undo stops waiting and sends the unhide first
    toast = p.locator(".cbd-remove-toast")
    _until(lambda: "Restored" in toast.inner_text() and "Bringing" not in toast.inner_text(), p,
           what="undo finished")

    _refuse_unhide(p)
    site.release_held()             # the hide lands after the first unhide; the second one fails

    msg = p.locator("#cbd-foot .cbd-remove-msg")
    _until(lambda: "Could not bring " + A2 + " back in the builder: lock busy" in msg.inner_text(), p,
           what="second unhide failure")
    assert bh.labels_in(None, "Mexico") == [A2]
    assert A2 in _rows(p)


@pytest.mark.parametrize("late", [False, True])
def test_an_account_that_starts_building_while_the_hide_is_pending_stays(make, late):
    site, p = _pending_hide(make)
    if late:
        _past_the_limit(p)
    _start_building(p, A2)

    site.release_held()

    msg = p.locator("#cbd-foot .cbd-remove-msg")
    _until(lambda: A2 + " is being built now, so it stays in the country." in msg.inner_text(), p,
           what="the account stays")
    assert A2 in _rows(p)
    assert bh.labels_in(None, "Mexico") == [], "an account on screen is stored as removed"


@pytest.mark.parametrize("late", [False, True])
def test_a_failed_unhide_of_a_building_account_is_reported(make, late):
    site, p = _pending_hide(make)
    if late:
        _past_the_limit(p)
    _start_building(p, A2)
    _refuse_unhide(p)

    site.release_held()

    msg = p.locator("#cbd-foot .cbd-remove-msg")
    _until(lambda: "Could not bring " + A2 + " back in the builder: lock busy — put it into the country again on Home."
           in msg.inner_text(), p, what="the failed unhide")
    assert msg.is_visible() and A2 in _rows(p)
    assert bh.labels_in(None, "Mexico") == [A2]


def _hold_unhide(p, held):
    def hold(route):
        if json.loads(route.request.post_data)["action"] == "unhide":
            held.append(route)
        else:
            route.fallback()

    p.route("**/api/builder-hidden", hold)


@pytest.mark.parametrize("ok", [True, False])
def test_an_undo_answered_after_the_client_limit_is_not_called_a_failure(make, ok):
    p = make().open()
    _seed(p, "mexico", {A1: ["Alpha"], A2: ["Gamma"]})
    p.clock.install()
    held = []
    _remove_account(p, A2)
    _until(lambda: A2 not in _rows(p), p, what="account removed")
    _hold_unhide(p, held)
    _undo(p)
    _until(lambda: held, p, what="unhide request held")
    p.clock.run_for(15500)

    toast = p.locator(".cbd-remove-toast")
    _until(lambda: "No answer yet about bringing " + A2 in toast.inner_text(), p, what="pending note")
    assert "Could not" not in toast.inner_text()

    held[0].fulfill(status=200 if ok else 500, json={"ok": ok, "error": "disk is full"})

    msg = p.locator("#cbd-foot .cbd-remove-msg")
    if ok:
        p.wait_for_timeout(300)
        assert not msg.is_visible()
    else:
        _until(lambda: "Could not bring " + A2 + " back in the builder: disk is full" in msg.inner_text(), p,
               what="late refusal of the unhide")

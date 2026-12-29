"""ACL-3195: ACL-3178 follow-ups - read errors, unhide warning, late hide answer, country in the prompt."""
from __future__ import annotations

import asyncio
import builtins
import json

import pytest

from src.web import app as web
from src.web import builder_hidden as bh
from src.web import hidden_accounts as ha
from tests.test_acl3178_bulk_delete_browser import (  # noqa: F401  (fixtures)
    A1, A2, _answer, _cards, _dialog, _local_dir, _no_network, _remove_account, _remove_btn, _rows, _seed,
    _undo, _until, browser, make,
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
    assert json.loads(response.body)["error"] == "Could not save the builder's hidden accounts. Try again."
    assert path.read_bytes() == before
    assert list(path.parent.glob("*.bad-*")) == []


@pytest.mark.parametrize("hidden, once", [(True, False), (False, False), (True, True), (False, True)])
def test_hidden_accounts_read_error_keeps_the_file(monkeypatch, hidden, once):
    ha.set_hidden("Old", True)
    path = web.Path(ha.get_hidden_accounts_path())
    before = path.read_bytes()
    _unreadable(monkeypatch, ha, path, once=once)

    response = asyncio.run(web.api_accounts_hidden(_Req({"label": "Old" if not hidden else "New", "hidden": hidden})))

    assert response.status_code == 500
    assert "Could not save this machine's hidden accounts" in json.loads(response.body)["error"]
    assert path.read_bytes() == before


def test_a_read_error_shows_both_lists_as_empty(monkeypatch):
    bh.hide(None, "Mexico", [A2])
    ha.set_hidden("Old", True)
    _unreadable(monkeypatch, bh, web.Path(bh.get_builder_hidden_path()))
    _unreadable(monkeypatch, ha, web.Path(ha.get_hidden_accounts_path()))

    assert bh.load(None) == set()
    assert ha.load() == set()
    response = asyncio.run(web.api_builder_hidden_list(country="Mexico"))
    assert response.status_code == 200
    assert json.loads(response.body)["accounts"] == []


def test_a_failed_unhide_after_a_link_is_shown(make):
    p = make().open()
    warning = "Linked, but it is still hidden in the builder: lock busy. Use «show» under the builder."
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


def test_the_account_prompt_names_each_country(make):
    p = make().open()
    _seed(p, "mexico", {A1: ["Alpha"], A2: ["Gamma"]})
    p.locator('#cbd-body .cbd-acc[data-acc="mexico|%s"] .cbd-acc-tick-box' % A2).click()
    _remove_btn(p).click()
    _dialog(p)
    _answer(p, True)

    assert A2 + " — Mexico" in _dialog(p)["body"]
    _answer(p, False)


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


def _counter(p):
    """The «Hidden in builder» note; it sits in the rail's collapsed «add» panel."""
    p.evaluate("() => { const b = document.querySelector(\"[data-act='foot-add']\");"
               " if (b.getAttribute('aria-expanded') !== 'true') b.click(); }")
    return p.locator("#cbd-foot .cbd-hidden-note")


def _past_the_limit(p):
    p.clock.run_for(15500)
    msg = p.locator("#cbd-foot .cbd-remove-msg")
    _until(lambda: "No answer" in msg.inner_text(), p, what="timeout message")


def _start_building(p, account):
    p.evaluate("""(a) => { const f = Array.from(document.querySelectorAll('form.open-account-form'))
        .find(x => x.querySelector('[name="account_label"]').value === a);
      const key = cbFormKey(f), real = window.cbAccountBusy; window.cbAccountBusy = k => k === key || real(k); }""",
               account)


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
    _until(lambda: "Could not hide the account in the builder: disk is full" in msg.inner_text(), p,
           what="late refusal")
    assert A2 in _rows(p)
    assert bh.labels_in(None, "Mexico") == []


def test_a_late_hide_updates_the_hidden_counter(make):
    site, p = _pending_hide(make)
    _past_the_limit(p)
    note = _counter(p)
    assert not note.is_visible()

    site.release_held()

    _until(lambda: note.is_visible() and "Hidden in builder: 1" in note.inner_text(), p, what="counter")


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
    note = _counter(p)
    _until(lambda: note.is_visible() and "Hidden in builder: 1" in note.inner_text(), p, what="counter")
    assert A2 in _rows(p)


@pytest.mark.parametrize("late", [False, True])
def test_an_account_that_starts_building_while_the_hide_is_pending_stays(make, late):
    site, p = _pending_hide(make)
    if late:
        _past_the_limit(p)
    _start_building(p, A2)

    site.release_held()

    msg = p.locator("#cbd-foot .cbd-remove-msg")
    _until(lambda: A2 + " is being built now, so it stays in the builder." in msg.inner_text(), p,
           what="the account stays")
    assert A2 in _rows(p)
    assert bh.labels_in(None, "Mexico") == [], "an account on screen is stored as hidden"
    _counter(p)
    p.wait_for_timeout(300)
    assert not p.locator("#cbd-foot .cbd-hidden-note").is_visible()


@pytest.mark.parametrize("late", [False, True])
def test_a_failed_unhide_of_a_building_account_is_reported(make, late):
    site, p = _pending_hide(make)
    if late:
        _past_the_limit(p)
    _start_building(p, A2)
    _refuse_unhide(p)

    site.release_held()

    msg = p.locator("#cbd-foot .cbd-remove-msg")
    _until(lambda: "Could not bring " + A2 + " back in the builder: lock busy — use «show» under the builder."
           in msg.inner_text(), p, what="the failed unhide")
    assert msg.is_visible() and A2 in _rows(p)
    assert bh.labels_in(None, "Mexico") == [A2]
    note = _counter(p)          # the «show» the message points to
    _until(lambda: note.is_visible() and "Hidden in builder: 1" in note.inner_text(), p, what="counter")
    assert note.locator("button").inner_text() == "show"

"""ACL-3195: ACL-3178 follow-ups - read errors, unhide warning, late hide answer, country in the prompt."""
from __future__ import annotations

import asyncio
import builtins
import json

import pytest

from src.web import app as web
from src.web import builder_hidden as bh
from src.web import hidden_accounts as ha
from test_acl3178_bulk_delete_browser import (  # noqa: F401  (fixtures)
    A1, A2, _answer, _cards, _dialog, _local_dir, _no_network, _remove_account, _remove_btn, _rows, _seed,
    _undo, _until, browser, make,
)


def _unreadable(monkeypatch, module, path, *, after=0):
    """Reads of `path` by `module` fail with OSError once `after` reads went through."""
    reads = []

    def flaky(file, mode="r", *a, **k):
        if str(file) == str(path) and "w" not in mode:
            reads.append(file)
            if len(reads) > after:
                raise PermissionError(13, "in use", str(file))
        return builtins.open(file, mode, *a, **k)

    monkeypatch.setattr(module, "open", flaky, raising=False)


class _Req:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


# after=1: the second read, the check for a broken file just before the write.
@pytest.mark.parametrize("action, after", [("hide", 0), ("unhide", 0), ("hide", 1)])
def test_builder_store_read_error_keeps_the_file(monkeypatch, action, after):
    bh.hide("Someone", "Mexico", [A2])
    bh.hide(None, "Mexico", [A1])
    path = web.Path(bh.get_builder_hidden_path())
    before = path.read_bytes()
    _unreadable(monkeypatch, bh, path, after=after)

    response = asyncio.run(web.api_builder_hidden_edit(_Req(
        {"action": action, "country": "Mexico", "accounts": [A1 if action == "unhide" else A2]})))

    assert response.status_code == 500
    assert json.loads(response.body)["error"] == "Could not save the builder's hidden accounts. Try again."
    assert path.read_bytes() == before
    assert list(path.parent.glob("*.bad-*")) == []


@pytest.mark.parametrize("hidden", [True, False])
def test_hidden_accounts_read_error_keeps_the_file(monkeypatch, hidden):
    ha.set_hidden("Old", True)
    path = web.Path(ha.get_hidden_accounts_path())
    before = path.read_bytes()
    _unreadable(monkeypatch, ha, path)

    response = asyncio.run(web.api_accounts_hidden(_Req({"label": "Old" if not hidden else "New", "hidden": hidden})))

    assert response.status_code == 500
    assert "Could not save this machine's hidden accounts" in json.loads(response.body)["error"]
    assert path.read_bytes() == before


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
